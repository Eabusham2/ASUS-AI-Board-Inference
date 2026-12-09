"""Physical RAM floor, immediate model-only kill, persistence and PIN API checks."""
from pathlib import Path
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

HERE = Path(__file__).resolve().parents[1]
IMAGES = HERE.parent
sys.path.insert(0, str(HERE))
from emergency import EmergencyControl, DEFAULTS
from emergency_patch import patch as apply_emergency


def rejected(fn, kind=ValueError):
    try:
        fn()
    except kind:
        return
    raise AssertionError('Expected ' + kind.__name__)


def process():
    proc = Mock(pid=4242)
    proc.poll.return_value = None
    proc.wait.return_value = 0
    return proc


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    mem = dict(available_mib=25, usable_mib=5000, swap_usable_mib=4975)
    core = SimpleNamespace(LOCK=threading.RLock(),
                           STATE=dict(proc=None, starting=False, requests=0, last_error='', last_stop_reason=''),
                           host_mem=lambda: dict(mem), log=Mock(), MTP_BENCHMARK=Mock())
    control = EmergencyControl(core, root / 'state')
    assert control.status()['settings'] == DEFAULTS
    assert not control.status()['below_floor']
    token = control.check_start()  # exactly 25 MiB is allowed
    mem['available_mib'] = 24
    assert control.status()['below_floor'], 'swap must never satisfy the physical RAM floor'
    rejected(control.check_start, RuntimeError)
    core.STATE.update(proc=process(), requests=1)
    proc = core.STATE['proc']
    with patch('emergency.os.killpg') as kill:
        assert control.watchdog(dict(mem))
        kill.assert_called_once_with(proc.pid, signal.SIGKILL)
    proc.wait.assert_called_once_with(timeout=2)
    assert core.STATE['proc'] is None and core.STATE['requests'] == 1
    assert not control.watchdog(dict(mem)), 'one low-memory episode must not repeatedly cancel idle work'
    core.MTP_BENCHMARK.cancel.assert_called_once()
    mem['available_mib'] = 50
    rejected(lambda: control.check_start(token), RuntimeError)
    assert control.check_start() == token + 1
    control.configure({'min_available_mib': 40})
    assert EmergencyControl(core, root / 'state').settings['min_available_mib'] == 40
    control.configure({'enabled': False})
    mem['available_mib'] = 1
    assert not control.watchdog(dict(mem)) and not control.status()['below_floor']
    assert control.check_start() == control.generation

    invalid = [None, [], {'pid': 1}, {'enabled': 1}, {'enabled': 'false'},
               {'min_available_mib': 0}, {'min_available_mib': 65537},
               {'min_available_mib': True}, {'min_available_mib': 25.5},
               {'min_available_mib': float('nan')}, {'min_available_mib': '25'}]
    before, previous = control.path.read_bytes(), dict(control.settings)
    for candidate in invalid:
        rejected(lambda candidate=candidate: control.configure(candidate))
    with patch('emergency.os.replace', side_effect=OSError('simulated full storage')):
        rejected(lambda: control.configure({'enabled': True}), OSError)
    assert control.settings == previous and control.path.read_bytes() == before

    # Manual kill works while automatic protection is off, during reply/startup,
    # and even if a test cancellation callback fails; only the owned PID is used.
    proc = process()
    core.STATE.update(proc=proc, starting=True, requests=2)
    core.MTP_BENCHMARK.cancel.side_effect = RuntimeError('cancel callback failed')
    with patch('emergency.os.killpg') as kill:
        result = control.kill()
        kill.assert_called_once_with(4242, signal.SIGKILL)
    assert result['killed'] and result['cancelled_start'] and core.STATE['proc'] is None
    proc.wait.assert_called_once_with(timeout=2)
    core.STATE['starting'] = False
    core.MTP_BENCHMARK.cancel.side_effect = None
    generation = control.generation
    with patch('emergency.os.killpg') as kill:
        assert not control.kill()['killed']
        kill.assert_not_called()
    assert control.generation == generation + 1, 'kill must invalidate work without a PID yet'
    proc = process()
    proc.wait.side_effect = subprocess.TimeoutExpired('llama-server', 2)
    core.STATE['proc'] = proc
    with patch('emergency.os.killpg') as kill:
        rejected(control.kill, RuntimeError)
        kill.assert_called_once_with(4242, signal.SIGKILL)
    assert core.STATE['proc'] is proc and control.error, 'retain ownership if the model has not exited'
    control.path.write_text('{invalid')
    recovered = EmergencyControl(core, root / 'state')
    assert recovered.settings == DEFAULTS and recovered.error
    assert recovered.path.read_text() == '{invalid'

    # Apply the emergency patch to the actual v7.2.5 app, then exercise its API.
    app = root / 'app'
    app.mkdir()
    for name in ('supervisor.py', 'authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7' / name, app / name)
    shutil.copytree(IMAGES / 'cpu-v7/static', app / 'static')
    for name in ('authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7.1' / name, app / name)
    shutil.copy(IMAGES / 'cpu-v7.1/static/index.html', app / 'static/index.html')
    for version, script in [('7.2.1', 'apply_prism_v721.py'), ('7.2.2', 'apply_swap_v722.py'),
                            ('7.2.3', 'apply_model_in_ram_v723.py'), ('7.2.4', 'apply_lazy_kv_v724.py'),
                            ('7.2.5', 'apply_mtp_v725.py')]:
        subprocess.run([sys.executable, str(IMAGES / ('cpu-v' + version) / script), str(app)], check=True)
    names = ('supervisor.py', 'authchat.py', 'static/app.js', 'static/index.html', 'static/style.css')
    output = apply_emergency(*((app / name).read_text() for name in names))
    rejected(lambda: apply_emergency(*output))
    for name, content in zip(names, output):
        (app / name).write_text(content)
    shutil.copy(HERE / 'emergency.py', app / 'emergency.py')
    if shutil.which('node'):
        subprocess.run(['node', '--check', str(app / 'static/app.js')], check=True)
    os.environ.update(BONSAI_STATE_DIR=str(root / 'api-state'), BONSAI_API_KEY='x' * 32)
    sys.path.insert(0, str(app))
    for name in ('supervisor', 'authchat', 'pin_store'):
        sys.modules.pop(name, None)
    runtime = importlib.import_module('supervisor')
    runtime.host_mem = lambda: dict(available_mib=100, usable_mib=5000, total_mib=4096, used_pct=70)
    runtime.log = Mock()
    runtime.MTP_BENCHMARK = Mock()
    gateway = importlib.import_module('authchat')
    gateway.APP = app / 'static'
    gateway.STORE = gateway.Store(root / 'api-state')
    server = ThreadingHTTPServer(('127.0.0.1', 0), gateway.Gateway)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cookie = ''

    def request(method, path='/api/emergency', body=None, action=True, origin=None):
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        headers = {'Content-Type': 'application/json', 'Connection': 'close', 'Cookie': cookie}
        if action:
            headers['X-Bonsai-Action'] = '1'
        if origin:
            headers['Origin'] = origin
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    try:
        assert request('GET')[0] == 401
        assert request('POST', '/api/emergency/kill', {})[0] == 401
        token, _, _ = gateway.STORE.authenticate('1140', '127.0.0.1')
        cookie = 'bonsai_session=' + token
        assert request('POST', body={'enabled': False})[0] == 403
        assert request('POST', '/api/emergency/kill', {})[0] == 403
        gateway.STORE.change_pin('1140', '928472')
        token, _, _ = gateway.STORE.authenticate('928472', '127.0.0.1')
        cookie = 'bonsai_session=' + token
        assert request('POST', '/api/emergency/kill', {}, action=False)[0] == 403
        assert request('POST', '/api/emergency/kill', {}, origin='http://untrusted.invalid')[0] == 403
        assert request('POST', '/api/emergency/kill', {'pid': 1})[0] == 400
        assert request('GET')[1]['settings'] == DEFAULTS
        for candidate in invalid:
            assert request('POST', body=candidate)[0] == 400
        runtime.STATE.update(requests=2, starting=True)
        code, data = request('POST', body={'enabled': True, 'min_available_mib': 50})
        assert code == 200 and data['settings']['min_available_mib'] == 50
        proc = process()
        runtime.STATE['proc'] = proc
        with patch('emergency.os.killpg') as kill:
            code, data = request('POST', '/api/emergency/kill', {})
            kill.assert_called_once_with(4242, signal.SIGKILL)
        assert code == 200 and data['killed'] and data['cancelled_start']
        assert runtime.STATE['proc'] is None and runtime.STATE['requests'] == 2
        runtime.MTP_BENCHMARK.cancel.assert_called_once()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

print('PASS: emergency physical RAM floor, immediate owned-model kill, cancellation, persistence and PIN/CSRF APIs')
