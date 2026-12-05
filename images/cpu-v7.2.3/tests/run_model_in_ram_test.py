"""Rebuilds the app from the original sources (v7 -> v7.1 -> v7.2.1 -> v7.2.2), applies
v7.2.3 and checks --mlock, model memory reporting, and the optional-NPU timeout/skip."""
from pathlib import Path
import importlib, os, re, shutil, subprocess, sys, tempfile

HERE = Path(__file__).resolve().parents[1]
IMAGES = HERE.parent


def build_app(root):
    for name in ('supervisor.py', 'authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7' / name, root / name)
    shutil.copytree(IMAGES / 'cpu-v7' / 'static', root / 'static')
    for name in ('authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7.1' / name, root / name)
    shutil.copy(IMAGES / 'cpu-v7.1' / 'static' / 'index.html', root / 'static' / 'index.html')
    for script in (IMAGES / 'cpu-v7.2.1' / 'apply_prism_v721.py', IMAGES / 'cpu-v7.2.2' / 'apply_swap_v722.py',
                   HERE / 'apply_model_in_ram_v723.py'):
        subprocess.run([sys.executable, str(script), str(root)], check=True)


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    app = tmp / 'app'; app.mkdir()
    build_app(app)
    sup_src = (app / 'supervisor.py').read_text(); auth_src = (app / 'authchat.py').read_text()
    assert "APP_VERSION = '7.2.3-model-in-ram'" in auth_src
    assert 'timeout=60)' not in sup_src.split("def npu_request")[1].split("'/retrieve'")[1].split('\n')[0]
    again = subprocess.run([sys.executable, str(HERE / 'apply_model_in_ram_v723.py'), str(app)], capture_output=True, text=True)
    assert again.returncode != 0 and 'already applied' in again.stderr

    os.environ.update({'BONSAI_API_KEY': 'x' * 32, 'BONSAI_STATE_DIR': str(tmp / 'state')})
    sys.path.insert(0, str(app))

    def load(**env):
        for k in ('BONSAI_MLOCK', 'BONSAI_REQUIRE_NPU', 'BONSAI_NPU_TIMEOUT', 'BONSAI_NPU_RETRY_SECONDS'):
            os.environ.pop(k, None)
        os.environ.update(env)
        sys.modules.pop('supervisor', None)
        return importlib.import_module('supervisor')

    # 1. weights locked by default with the option the binary's --help offers; off with BONSAI_MLOCK=false
    s = load()
    assert s.model_args('/bin/llama-server')[-2:] == ['--load-mode', 'mmap+mlock']
    s.STATE['mlock_args'] = ['--mlock']; assert s.model_args('/bin/llama-server')[-1] == '--mlock'
    s.STATE['mlock_args'] = []; assert s.model_args('/bin/llama-server')[-1] != '--mlock'
    args = load(BONSAI_MLOCK='false').model_args('/bin/llama-server')
    assert '--mlock' not in args and 'mmap+mlock' not in args
    # the choice is made from the real --help text before launch
    src = (app / 'supervisor.py').read_text()
    assert "STATE['mlock_args'] = (['--load-mode', 'mmap+mlock'] if '--load-mode' in output" in src
    assert src.index("STATE['mlock_args'] = (") < src.index('proc = subprocess.Popen(model_args(binary)')
    prism_help = '-lm, --load-mode MODE  model loading mode (default: auto)'
    picked = (['--load-mode', 'mmap+mlock'] if '--load-mode' in prism_help else ['--mlock'] if '--mlock' in prism_help else [])
    assert picked == ['--load-mode', 'mmap+mlock']

    # 2. NPU timeout / skip defaults follow BONSAI_REQUIRE_NPU
    s = load(BONSAI_REQUIRE_NPU='false'); assert (s.NPU_TIMEOUT, s.NPU_RETRY_SECONDS) == (8, 300)
    s = load(BONSAI_REQUIRE_NPU='true'); assert (s.NPU_TIMEOUT, s.NPU_RETRY_SECONDS) == (60, 0)
    s = load(BONSAI_REQUIRE_NPU='false', BONSAI_NPU_TIMEOUT='3', BONSAI_NPU_RETRY_SECONDS='60')
    assert (s.NPU_TIMEOUT, s.NPU_RETRY_SECONDS) == (3, 60)

    # 3. skip after failure (optional mode only)
    s = load(BONSAI_REQUIRE_NPU='false')
    assert not s.npu_skipping(); s.npu_failed(); assert s.npu_skipping()
    s.STATE['npu_skip_until'] = 0.0; assert not s.npu_skipping()
    s = load(BONSAI_REQUIRE_NPU='true'); s.npu_failed(); assert not s.npu_skipping()

    # 4. model memory from /proc/<pid>/status, and the log line
    s = load()
    class Proc:
        pid = 4242
        def poll(self): return None
    s.STATE['proc'] = Proc()
    status = tmp / 'proc' / '4242' / 'status'; status.parent.mkdir(parents=True)
    real_path = s.Path
    s.Path = lambda p: real_path(str(p).replace('/proc', str(tmp / 'proc'), 1) if str(p).startswith('/proc/') else p)
    status.write_text('Name:\tllama-server\nVmLck:\t 1244768 kB\nVmRSS:\t 1702400 kB\n'
                      'RssAnon:\t  458752 kB\nRssFile:\t 1243648 kB\nVmSwap:\t  819200 kB\n')
    mm = s.model_mem()
    assert mm == {'ram_mib': 1662, 'locked_mib': 1216, 'swap_mib': 800, 'weights_in_ram_mib': 1214,
                  'kv_and_buffers_in_ram_mib': 448, 'mlock': True}, mm
    logged = []; s.log = logged.append
    s.log_model_mem(); s.log_model_mem()            # second call: swap unchanged -> no new line
    assert logged == ['MODEL MEMORY: 1662 MiB in RAM (1216 MiB locked weights), 800 MiB in swap'], logged
    status.write_text('VmLck:\t 0 kB\nVmRSS:\t 900000 kB\nVmSwap:\t 0 kB\n')
    s.log_model_mem()
    assert 'mlock FAILED' in logged[-1], logged[-1]
    s.STATE['proc'] = None; assert s.model_mem() is None

    # 5. startup log renders
    m = re.search(r"(    core\.log\('Model weights '.*?after a failure'\)\)\n)", auth_src, re.S)
    assert m, 'startup log missing'
    out = []
    class Core: pass
    core = Core(); core.MLOCK = True; core.NPU_REQUIRED = False; core.NPU_TIMEOUT = 8; core.NPU_RETRY_SECONDS = 300
    core.log = out.append
    exec(m.group(1).strip(), {'core': core})
    assert out == ['Model weights locked in RAM (mlock); NPU optional: 8 s timeout, skipped 300 s after a failure'], out

print('PASS: v7.2.3 weights locked (load-mode mmap+mlock), model memory reporting/logging, optional NPU timeout + skip')
