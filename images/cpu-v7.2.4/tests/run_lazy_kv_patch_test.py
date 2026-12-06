"""Rebuilds the app from the original sources (v7 -> v7.1 -> v7.2.1 -> v7.2.2 -> v7.2.3),
applies v7.2.4 and checks that llama-server gets LD_PRELOAD only when the lazy KV
library is present and enabled, plus the status field and log lines."""
from pathlib import Path
import importlib, os, re, shutil, subprocess, sys, tempfile

HERE = Path(__file__).resolve().parents[1]
IMAGES = HERE.parent

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    app = tmp / 'app'; app.mkdir()
    for name in ('supervisor.py', 'authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7' / name, app / name)
    shutil.copytree(IMAGES / 'cpu-v7' / 'static', app / 'static')
    for name in ('authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7.1' / name, app / name)
    shutil.copy(IMAGES / 'cpu-v7.1' / 'static' / 'index.html', app / 'static' / 'index.html')
    for script in ('cpu-v7.2.1/apply_prism_v721.py', 'cpu-v7.2.2/apply_swap_v722.py',
                   'cpu-v7.2.3/apply_model_in_ram_v723.py', 'cpu-v7.2.4/apply_lazy_kv_v724.py'):
        subprocess.run([sys.executable, str(IMAGES / script), str(app)], check=True)
    auth_src = (app / 'authchat.py').read_text()
    assert "APP_VERSION = '7.2.4-lazy-kv'" in auth_src
    again = subprocess.run([sys.executable, str(HERE / 'apply_lazy_kv_v724.py'), str(app)], capture_output=True, text=True)
    assert again.returncode != 0 and 'already applied' in again.stderr

    os.environ.update({'BONSAI_API_KEY': 'x' * 32, 'BONSAI_STATE_DIR': str(tmp / 'state')})
    sys.path.insert(0, str(app))

    def load(**env):
        os.environ.pop('BONSAI_LAZY_KV', None); os.environ.pop('LD_PRELOAD', None)
        os.environ.update(env)
        sys.modules.pop('supervisor', None)
        return importlib.import_module('supervisor')

    lib = tmp / 'liblazykv.so'; lib.write_bytes(b'\x7fELF')
    s = load()
    assert s.LAZY_KV is False, 'must stay off when the library is not in the image'
    assert 'LD_PRELOAD' not in s.prism_env()
    s.LAZY_KV, s.LAZY_KV_LIB = True, lib
    assert s.prism_env()['LD_PRELOAD'] == str(lib)
    s = load(LD_PRELOAD='/other.so'); s.LAZY_KV, s.LAZY_KV_LIB = True, lib
    assert s.prism_env()['LD_PRELOAD'] == f'{lib}:/other.so'
    s = load(BONSAI_LAZY_KV='false'); assert s.LAZY_KV is False
    src = (app / 'supervisor.py').read_text()
    assert "'kv_grows_with_use': LAZY_KV" in src and ', KV cache grows with use)' in src

    m = re.search(r"(    core\.log\('KV cache: '.*?up front'\)\)\n)", auth_src, re.S)
    assert m, 'startup log missing'
    out = []
    class Core: pass
    core = Core(); core.CONTEXT = 65536; core.log = out.append
    for lazy in (True, False):
        core.LAZY_KV = lazy
        exec(m.group(1).strip(), {'core': core})
    assert out == ['KV cache: grows with use, up to 65,536 tokens',
                   'KV cache: full 65,536 tokens reserved up front'], out

print('PASS: v7.2.4 LD_PRELOAD wiring, status field and log lines')
