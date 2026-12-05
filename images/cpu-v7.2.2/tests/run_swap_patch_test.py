"""Rebuilds the v7.2.1 /app from the repo's original contexts, applies the v7.2.2
swap patch, then checks the start guard, watchdog and cgroup check against fake
/proc and cgroup files (numbers taken from the real AI Board)."""
from pathlib import Path
import importlib, os, re, shutil, subprocess, sys, tempfile

HERE = Path(__file__).resolve().parents[1]
IMAGES = HERE.parent
KIB = 1024


def build_app(root):
    for name in ('supervisor.py', 'authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7' / name, root / name)
    shutil.copytree(IMAGES / 'cpu-v7' / 'static', root / 'static')
    for name in ('authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7.1' / name, root / name)
    shutil.copy(IMAGES / 'cpu-v7.1' / 'static' / 'index.html', root / 'static' / 'index.html')
    for script in (IMAGES / 'cpu-v7.2.1' / 'apply_prism_v721.py', HERE / 'apply_swap_v722.py'):
        subprocess.run([sys.executable, str(script), str(root)], check=True)


def write_proc(proc, avail_mib, swaps):
    proc.mkdir(exist_ok=True)
    (proc / 'meminfo').write_text(f'MemTotal: {3406*KIB} kB\nMemAvailable: {avail_mib*KIB} kB\n'
                                  f'SwapTotal: {sum(s[2] for s in swaps)} kB\n')
    lines = ['Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority']
    lines += [f'{n}\t{t}\t{size}\t{used}\t-2' for n, t, size, used in swaps]
    (proc / 'swaps').write_text('\n'.join(lines) + '\n')


BOARD_SWAPS = [('/dev/zram0', 'partition', 2097148, 6144), ('/swap/aiboard.swap', 'file', 3145724, 0)]

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    app = tmp / 'app'; app.mkdir()
    build_app(app)
    sup_src = (app / 'supervisor.py').read_text(); auth_src = (app / 'authchat.py').read_text()
    assert "APP_VERSION = '7.2.2-swap-aware-guard'" in auth_src
    assert "mem['available_mib'] < START_MIN" not in sup_src, 'a RAM-only start check is left'
    assert "host_mem()['available_mib'] < START_MIN" not in sup_src, 'a RAM-only chat check is left'
    # Applying twice must refuse rather than double-patch.
    again = subprocess.run([sys.executable, str(HERE / 'apply_swap_v722.py'), str(app)], capture_output=True, text=True)
    assert again.returncode != 0 and 'already applied' in again.stderr

    os.environ.update({'BONSAI_API_KEY': 'x' * 32, 'BONSAI_STATE_DIR': str(tmp / 'state')})
    sys.path.insert(0, str(app))

    def load(**env):
        for k in ('BONSAI_COUNT_SWAP', 'BONSAI_ZRAM_CREDIT'):
            os.environ.pop(k, None)
        os.environ.update(env)
        sys.modules.pop('supervisor', None)
        mod = importlib.import_module('supervisor')
        mod.PROC_ROOT = tmp / 'proc'
        return mod

    # 1. The real board right now: 869 MiB free RAM, 2 GB zram + 3 GB swap file.
    write_proc(tmp / 'proc', 869, BOARD_SWAPS)
    s = load()
    m = s.host_mem()
    assert m['available_mib'] == 869 and m['swap_usable_mib'] == 1021 + 3072, m
    assert m['usable_mib'] == 869 + 1021 + 3072, m
    ok, reason = s.spawn_model()
    assert 'host RAM' not in reason, 'start guard still refused: ' + reason
    print('board now:', m['usable_mib'], 'MiB usable -> start guard passes (then:', reason[:50] + ')')

    # 2. Swap counting off = the original RAM-only behaviour and message.
    s = load(BONSAI_COUNT_SWAP='false')
    m = s.host_mem()
    assert m['usable_mib'] == 869 and m['usable_used_pct'] == m['used_pct']
    ok, reason = s.spawn_model()
    assert not ok and reason.startswith('Only 869 MiB host RAM available (869 MiB RAM, 0 MiB swap)'), reason

    # 3. Not enough even with swap: refuses and explains the split.
    write_proc(tmp / 'proc', 500, [('/dev/zram0', 'partition', 2097148, 2000000)])
    s = load()
    ok, reason = s.spawn_model()
    assert not ok and 'MiB host RAM + swap available (500 MiB RAM, 47 MiB swap)' in reason, reason

    # 4. zram credit is configurable and clamped to 0..1.
    write_proc(tmp / 'proc', 869, BOARD_SWAPS)
    s = load(BONSAI_ZRAM_CREDIT='1'); assert s.host_mem()['swap_usable_mib'] == 2042 + 3072
    s = load(BONSAI_ZRAM_CREDIT='7'); assert s.ZRAM_CREDIT == 1.0
    s = load(BONSAI_ZRAM_CREDIT='-1'); assert s.ZRAM_CREDIT == 0.0

    # 5. Watchdog: low free RAM alone no longer kills Bonsai; RAM + swap exhaustion still does.
    def watchdog_reason(mod):
        class Running:
            pid = 1
            def poll(self): return None
        stops = []
        mod.stop_model = lambda r: stops.append(r)
        mod.container_mem = lambda: None
        mod.is_ready = lambda: False
        mod.snapshot = lambda force=False: None
        mod.STATE['proc'] = Running()
        def stop_loop(_): raise KeyboardInterrupt
        mod.time.sleep = stop_loop
        try:
            mod.watchdog()
        except KeyboardInterrupt:
            pass
        finally:
            import time as real_time; mod.time.sleep = real_time.sleep
        return stops[0] if stops else None

    write_proc(tmp / 'proc', 300, BOARD_SWAPS)          # RAM nearly full, swap free
    assert watchdog_reason(load()) is None
    assert 'available host RAM 300 MiB < 350 MiB' in watchdog_reason(load(BONSAI_COUNT_SWAP='false'))
    write_proc(tmp / 'proc', 200, [('/dev/zram0', 'partition', 2097148, 2097148),
                                   ('/swap/aiboard.swap', 'file', 3145724, 3100000)])
    r = watchdog_reason(load())
    assert r and r.startswith('host RAM + swap usage') or 'available host RAM + swap' in r, r
    print('watchdog: swap free -> keeps running; RAM + swap full ->', r)

    # 6. cgroup check: v2 (swap-only counters), v1 (memsw = RAM + swap), uncapped swap.
    write_proc(tmp / 'proc', 869, BOARD_SWAPS)
    s = load()
    real_path = s.Path
    cg = tmp / 'cg'

    def use_cgroup(files):
        shutil.rmtree(cg, ignore_errors=True)
        for rel, val in files.items():
            p = cg / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(val + '\n')
        s.Path = lambda p: real_path(str(p).replace('/sys/fs/cgroup', str(cg)))

    MB = 1048576
    use_cgroup({'memory.current': str(2300*MB), 'memory.max': str(2400*MB),
                'memory.swap.current': str(1000*MB), 'memory.swap.max': str(2400*MB)})
    c = s.container_mem(); assert c['ram_used_pct'] > 94 and c['used_pct'] == round(3300*100/4800, 2), c
    use_cgroup({'memory/memory.usage_in_bytes': str(2300*MB), 'memory/memory.limit_in_bytes': str(2400*MB),
                'memory/memory.memsw.usage_in_bytes': str(3300*MB), 'memory/memory.memsw.limit_in_bytes': str(4800*MB)})
    c = s.container_mem(); assert c['used_pct'] == round(3300*100/4800, 2) and c['swap_limit_mib'] == 2400, c
    use_cgroup({'memory/memory.usage_in_bytes': str(2300*MB), 'memory/memory.limit_in_bytes': str(2400*MB)})
    c = s.container_mem(); assert c['used_pct'] is None and c['ram_used_pct'] > 94, c
    use_cgroup({'memory.current': str(2300*MB), 'memory.max': str(2400*MB),
                'memory.swap.current': '0', 'memory.swap.max': '0'})
    c = s.container_mem(); assert c['used_pct'] == c['ram_used_pct'], c
    s.Path = real_path
    s2 = load(BONSAI_COUNT_SWAP='false'); s2.Path = lambda p: real_path(str(p).replace('/sys/fs/cgroup', str(cg)))
    use_cgroup({'memory/memory.usage_in_bytes': str(2300*MB), 'memory/memory.limit_in_bytes': str(2400*MB)})
    s2.Path = lambda p: real_path(str(p).replace('/sys/fs/cgroup', str(cg)))
    assert s2.container_mem()['used_pct'] > 94

    # 7. Startup log line in authchat renders.
    m = re.search(r"    _m=core\.host_mem\(\)\n(    core\.log\(.*?start needs \{core\.START_MIN\} MiB\"\)\n)", auth_src, re.S)
    assert m, 'startup log missing'
    logged = []
    class Core: pass
    core = Core(); core.host_mem = load().host_mem; core.ZRAM_CREDIT = 0.5; core.COUNT_SWAP = True
    core.START_MIN = 2100; core.log = logged.append
    exec('_m=core.host_mem()\n' + m.group(1).strip(), {'core': core})
    assert logged[0] == 'Memory guard counts RAM + swap (zram at 50%): 4962 MiB usable now (869 MiB RAM, 4093 MiB swap); start needs 2100 MiB', logged

print('PASS: v7.2.2 swap-aware start guard, chat pre-check, watchdog, cgroup check and startup log')
