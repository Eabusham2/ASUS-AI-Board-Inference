"""Applies the v4.1 patch to the original v4 worker and checks the load and
emergency memory checks against fake /proc files (real AI Board numbers)."""
from pathlib import Path
import importlib, os, shutil, subprocess, sys, tempfile

HERE = Path(__file__).resolve().parents[1]
KIB = 1024
SWAPS = 'Filename Type Size Used Priority\n/dev/zram0 partition 2097148 6144 100\n/swap/aiboard.swap file 3145724 0 10\n'

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    shutil.copy(HERE.parent / 'npu-v4' / 'npu_worker.py', tmp / 'npu_worker.py')
    subprocess.run([sys.executable, str(HERE / 'apply_swap_npu_v41.py'), str(tmp / 'npu_worker.py')], check=True)
    again = subprocess.run([sys.executable, str(HERE / 'apply_swap_npu_v41.py'), str(tmp / 'npu_worker.py')],
                           capture_output=True, text=True)
    assert again.returncode != 0 and 'already applied' in again.stderr
    proc = tmp / 'proc'; proc.mkdir()
    sys.path.insert(0, str(tmp))

    def load(avail_mib, swaps=SWAPS, **env):
        (proc / 'meminfo').write_text(f'MemTotal: {3406*KIB} kB\nMemAvailable: {avail_mib*KIB} kB\n')
        (proc / 'swaps').write_text(swaps)
        os.environ.pop('NPU_COUNT_SWAP', None); os.environ.update(env)
        sys.modules.pop('npu_worker', None)
        mod = importlib.import_module('npu_worker')
        real = mod.Path
        mod.Path = lambda p: real(str(p).replace('/proc', str(proc), 1) if str(p).startswith('/proc') else p)
        return mod

    w = load(250)
    expected = (250*KIB + int((2097148 - 6144) * 0.5) + 3145724) // KIB    # 4342 MiB
    assert w.mem_avail_mb() == expected, w.mem_avail_mb()                  # passes the 300 MiB load check
    assert load(250, NPU_COUNT_SWAP='false').mem_avail_mb() == 250     # original behaviour

    def emergency(mod):
        mod.STATE['net'] = object()
        mod.unload_if_idle = lambda: None
        def stop(_): raise KeyboardInterrupt
        mod.time.sleep = stop
        try:
            mod.watcher()
        except KeyboardInterrupt:
            pass
        finally:
            import time as real_time; mod.time.sleep = real_time.sleep
        return mod.STATE['net'] is None

    assert not emergency(load(250)), 'unloaded although swap is free'
    assert emergency(load(250, NPU_COUNT_SWAP='false')), 'RAM-only mode should unload at 250 MiB'
    full = 'Filename Type Size Used Priority\n/dev/zram0 partition 2097148 2097148 100\n/swap/aiboard.swap file 3145724 3145000 10\n'
    assert emergency(load(250, full)), 'should unload when RAM + swap are exhausted'

print('PASS: NPU v4.1 load and emergency checks count RAM + swap')
