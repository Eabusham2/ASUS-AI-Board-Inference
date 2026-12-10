"""Full app patches, real gateway authentication and mocked native test hardware."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
IMAGES = HERE.parent
sys.dont_write_bytecode = True
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'


def build_previous(app):
    app.mkdir()
    for name in ('supervisor.py', 'authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7' / name, app / name)
    shutil.copytree(IMAGES / 'cpu-v7/static', app / 'static')
    for name in ('authchat.py', 'pin_store.py', 'static/index.html'):
        shutil.copy(IMAGES / 'cpu-v7.1' / name, app / name)
    for version, script in [('1', 'apply_prism_v721'), ('2', 'apply_swap_v722'),
                            ('3', 'apply_model_in_ram_v723'), ('4', 'apply_lazy_kv_v724'),
                            ('5', 'apply_mtp_v725'), ('6', 'apply_controls_v726'), ('7', 'apply_fallback')]:
        subprocess.run([sys.executable, str(IMAGES / ('cpu-v7.2.' + version) / (script + '.py')), str(app)],
                       check=True, capture_output=True, text=True)


def files_at(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob('*') if path.is_file()}


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    app = root / 'app'
    build_previous(app)
    installer = HERE / 'apply_paths_v728.py'
    for name, filename, old, new in (
        ('wrong-version', 'authchat.py', '7.2.7-cpu-retrieval', '7.2.6-speed-controls'),
        ('missing-anchor', 'npu_settings.py', 'BUDGET_SECONDS = 60', 'BUDGET_SECONDS = 61'),
    ):
        broken = root / name
        shutil.copytree(app, broken)
        target = broken / filename
        target.write_text(target.read_text().replace(old, new, 1))
        before = files_at(broken)
        run = subprocess.run([sys.executable, str(installer), str(broken)], capture_output=True, text=True)
        assert run.returncode != 0 and files_at(broken) == before, name + ' must fail before writes'
    subprocess.run([sys.executable, str(installer), str(app)], check=True)
    before = files_at(app)
    run = subprocess.run([sys.executable, str(installer), str(app)], capture_output=True, text=True)
    assert run.returncode != 0 and files_at(app) == before, 'Duplicate patch must fail before writes'
    for source in app.glob('*.py'):
        compile(source.read_text(), str(source), 'exec')
    if shutil.which('node'):
        subprocess.run(['node', '--check', str(app / 'static/app.js')], check=True)
    assert 'No overall time limit; Stop test cancels it.' in (app / 'static/index.html').read_text()
    assert 'BUDGET_SECONDS' not in (app / 'npu_settings.py').read_text()
    assert 'threading.Timer' not in (app / 'npu_settings.py').read_text()

    state = root / 'state'
    os.environ.update(BONSAI_STATE_DIR=str(state), BONSAI_API_KEY='fixture-key-at-least-32-characters',
                      BONSAI_REQUIRE_NPU='false', BONSAI_NPU_ENABLED='true')
    sys.path.insert(0, str(app))
    s = importlib.import_module('supervisor')
    s.log = lambda message: None
    s.host_mem = lambda: dict(total_mib=4096, available_mib=3000, usable_mib=6000,
                             used_pct=27, usable_used_pct=20, swap_usable_mib=3000)
    s.top_processes = lambda: []
    s.container_mem = lambda: None
    assert s.NPU_PATHS.__class__.__name__ == 'NPUPaths'
    assert s.NPU_PATHS.settings == {key: key == 'prefill' for key in s.NPU_PATHS.settings}
    assert s.prism_env()['BONSAI_NPU_PATHS'] == 'prefill'
    assert s.NPU_PATHS.status()['test']['limit_seconds'] is None
    gateway = importlib.import_module('authchat')
    gateway.APP = app / 'static'
    gateway.STORE = gateway.Store(state)
    gateway.Gateway.log_message = lambda *args: None
    server = ThreadingHTTPServer(('127.0.0.1', 0), gateway.Gateway)
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    cookie = ''

    def call(method, path, body=None, *, action=True, origin=None):
        connection = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        headers = {'Content-Type': 'application/json', 'Connection': 'close', 'Cookie': cookie}
        if action:
            headers['X-Bonsai-Action'] = '1'
        if origin:
            headers['Origin'] = origin
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    writes = [('/api/npu/paths', {'prefill': True}), ('/api/npu/paths/test', {'paths': ['prefill']}),
              ('/api/npu/paths/test/cancel', {})]
    reads = ['/api/npu/paths', '/api/npu/paths/test']
    release = threading.Event()
    try:
        for path in reads:
            assert call('GET', path)[0] == 401, path
        for path, body in writes:
            assert call('POST', path, body)[0] == 401, path
        token, error, code = gateway.STORE.authenticate('1140', '127.0.0.1')
        assert code == 200 and not error
        cookie = 'bonsai_session=' + token
        for path, body in writes:
            assert call('POST', path, body)[0] == 403, 'Initial PIN must not mutate ' + path
        gateway.STORE.change_pin('1140', '642861')
        token, error, code = gateway.STORE.authenticate('642861', '127.0.0.1')
        assert code == 200 and not error
        cookie = 'bonsai_session=' + token
        for path, body in writes:
            assert call('POST', path, body, action=False)[0] == 403, path
            assert call('POST', path, body, origin='http://untrusted.invalid')[0] == 403, path
        for path in reads:
            assert call('GET', path)[0] == 200, path
        metadata = call('GET', '/api/version')[1]
        assert metadata['version'] == '7.2.8-native-npu' and 'native_npu_paths' in metadata['features']
        assert 'optional measured native NPU' in call('GET', '/api/model')[1]['generation_backend']
        for path, body in [('/api/npu/paths', {'prefill': 1}), ('/api/npu/paths', {'unknown': False}),
                           ('/api/npu/paths/test', {'paths': []}), ('/api/npu/paths/test', {'paths': ['unknown']}),
                           ('/api/npu/paths/test', {'paths': ['kv', 'kv']}),
                           ('/api/npu/paths/test', {'paths': ['kv'], 'seconds': 60}),
                           ('/api/npu/paths/test/cancel', {'pid': 1})]:
            assert call('POST', path, body)[0] == 400, (path, body)

        # Retrieval and native model switches persist independently.
        assert call('POST', '/api/npu/paths', {'prefill': True})[0] == 200
        assert call('POST', '/api/npu', {'enabled': False})[0] == 200
        assert call('POST', '/api/npu/paths', {'sampling': True})[0] == 200
        assert not s.NPU_CONTROL.enabled and s.NPU_PATHS.settings['prefill'] and s.NPU_PATHS.settings['sampling']
        assert s.NPU_PATHS.__class__(s, state).settings == s.NPU_PATHS.settings
        assert s.NPU_CONTROL.__class__(s, state).settings == {'enabled': False}
        environment = s.prism_env()
        assert environment['BONSAI_NPU_PATHS'] == 'prefill,sampling'
        assert environment['BONSAI_NPU_STATS_FILE'] == str(s.NPU_PATHS.stats_path)
        assert environment['BONSAI_NPU_MIN_GAIN'] == '1.03'
        assert call('GET', '/status')[1]['npu_paths']['settings'] == s.NPU_PATHS.settings
        with patch.object(sys.modules['npu_paths'], 'atomic_json', side_effect=OSError('fixture disk full')):
            assert call('POST', '/api/npu/paths', {'kv': True})[0] == 500
        assert not s.NPU_PATHS.settings['kv']

        # Run the real background controller, with only its native tensor call mocked.
        binary = root / 'fake-native-tester'
        binary.write_text('#!/bin/sh\nexit 99\n')
        binary.chmod(0o700)
        s.NPU_PATHS.binary = binary
        entered = threading.Event()
        def blocked_native(path):
            entered.set()
            while not release.wait(0.01):
                s.NPU_PATHS._check()
            raise AssertionError('The test should have been cancelled before release')
        with patch.object(s.NPU_PATHS, '_test_one', side_effect=blocked_native), \
                patch.object(s.subprocess, 'Popen') as spawn, patch.object(s, 'npu_request') as retrieval:
            code, data = call('POST', '/api/npu/paths/test', {'paths': ['prefill']})
            assert code == 202 and data['test']['running'], data
            assert entered.wait(2), 'Native controller never reached its isolated test boundary'
            assert s.STATE['requests'] == 1 and s.STATE['npu_benchmark_active']
            assert call('GET', '/api/npu/paths/test')[1]['running']
            for path, body in [('/api/npu/paths', {'kv': True}), ('/api/npu/paths/test', {'paths': ['kv']}),
                               ('/api/npu', {'enabled': True}), ('/api/npu/benchmark', {}),
                               ('/api/mtp', {'draft_max': 8}), ('/api/mtp/benchmark/start', {'profile': {}}),
                               ('/control/stop', {}), ('/npu/test', {}),
                               ('/v1/chat/completions', {'messages': [{'role': 'user', 'content': 'fixture'}]})]:
                assert call('POST', path, body)[0] == 409, path
            code, response = call('POST', '/control/start', {})
            assert code in (409, 503) and 'speed test' in response.get('reason', response.get('error', '')).lower(), response
            cancelled = s.NPU_PATHS.cancel_test
            with patch.object(s.NPU_PATHS, 'cancel_test', wraps=cancelled) as cancel:
                assert call('POST', '/api/emergency/kill', {})[0] == 200
                cancel.assert_called_once()
            s.NPU_PATHS._thread.join(timeout=3)
            assert not s.NPU_PATHS._thread.is_alive()
            assert s.NPU_PATHS.test_status()['phase'] == 'cancelled'
            spawn.assert_not_called()
            retrieval.assert_not_called()
        assert s.STATE['requests'] == 0 and not s.STATE['npu_benchmark_active']
        assert call('POST', '/api/npu/paths/test/cancel', {})[0] == 202
    finally:
        release.set()
        s.NPU_PATHS.cancel_test('Test cleanup')
        if s.NPU_PATHS._thread is not None:
            s.NPU_PATHS._thread.join(timeout=3)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)

print('PASS: v7.2.8 full patch, no-write guards, authenticated native APIs, independent settings and emergency/test isolation')
