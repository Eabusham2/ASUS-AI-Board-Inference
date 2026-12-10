"""Exercise the full v7.2.6 app, authenticated APIs and model ownership races.

Only model/NPU hardware boundaries are mocked. Gateway authentication, shared
reservations, cancellation generations, persistence and source patches are real.
"""
from contextlib import contextmanager, ExitStack
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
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
DEFAULT_MTP = dict(enabled=False, draft_max=2, draft_min=2, probability_min=0.0, sampling='probabilistic')
CHAT = {'messages': [{'role': 'user', 'content': 'hello'}], 'stream': False}
MEMORY = dict(total_mib=4096, available_mib=3000, usable_mib=6000,
              used_pct=27, usable_used_pct=20, swap_usable_mib=3000)


def build_previous(app):
    app.mkdir()
    for name in ('supervisor.py', 'authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7' / name, app / name)
    shutil.copytree(IMAGES / 'cpu-v7/static', app / 'static')
    for name in ('authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7.1' / name, app / name)
    shutil.copy(IMAGES / 'cpu-v7.1/static/index.html', app / 'static/index.html')
    for directory, script in [('cpu-v7.2.1', 'apply_prism_v721.py'),
                               ('cpu-v7.2.2', 'apply_swap_v722.py'),
                               ('cpu-v7.2.3', 'apply_model_in_ram_v723.py'),
                               ('cpu-v7.2.4', 'apply_lazy_kv_v724.py'),
                               ('cpu-v7.2.5', 'apply_mtp_v725.py')]:
        subprocess.run([sys.executable, str(IMAGES / directory / script), str(app)], check=True)


def files_at(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def rejected(fn, kind=RuntimeError):
    try:
        fn()
    except kind:
        return
    raise AssertionError('Expected ' + kind.__name__)


def background(fn):
    result = {}
    def run():
        try:
            result['value'] = fn()
        except BaseException as exc:
            result['error'] = exc
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, result


def finished(thread, result):
    thread.join(timeout=3)
    assert not thread.is_alive(), 'operation did not finish after its blocker was released'
    if 'error' in result:
        raise result['error']
    return result['value']


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    app = root / 'app'
    build_previous(app)
    patch_script = HERE / 'apply_controls_v726.py'
    for name, filename, old, new in [
            ('wrong-base', 'authchat.py', "APP_VERSION = '7.2.5-mtp-settings'", "APP_VERSION = '7.2.4-lazy-kv'"),
            ('changed-anchor', 'supervisor.py', 'def stop_model(reason):', 'def old_stop_model(reason):')]:
        broken = root / name
        shutil.copytree(app, broken)
        source = broken / filename
        source.write_text(source.read_text().replace(old, new, 1))
        before = files_at(broken)
        run = subprocess.run([sys.executable, str(patch_script), str(broken)], capture_output=True, text=True)
        assert run.returncode != 0 and files_at(broken) == before, name + ' must fail before writing'
    subprocess.run([sys.executable, str(patch_script), str(app)], check=True)
    before = files_at(app)
    run = subprocess.run([sys.executable, str(patch_script), str(app)], capture_output=True, text=True)
    assert run.returncode != 0 and 'already' in run.stderr.lower() and files_at(app) == before
    for source in app.glob('*.py'):
        compile(source.read_text(), str(source), 'exec')
    if shutil.which('node'):
        subprocess.run(['node', '--check', str(app / 'static/app.js')], check=True)

    state_dir = root / 'state'
    for name in list(os.environ):
        if name.startswith('BONSAI_MTP_'):
            os.environ.pop(name)
    os.environ.update(BONSAI_STATE_DIR=str(state_dir), BONSAI_API_KEY='test-only-key-with-at-least-32-characters',
                      BONSAI_REQUIRE_NPU='false', BONSAI_NPU_ENABLED='true')
    sys.path.insert(0, str(app))
    for name in ('supervisor', 'authchat', 'pin_store', 'mtp_settings', 'mtp_benchmark', 'emergency', 'npu_settings'):
        sys.modules.pop(name, None)
    s = importlib.import_module('supervisor')
    s.log = lambda message: None
    s.host_mem = lambda: dict(MEMORY)
    s.top_processes = lambda: []
    s.container_mem = lambda: None
    assert s.MTP_BENCHMARK.__class__.__name__ == 'MTPBenchmark'
    assert s.EMERGENCY.__class__.__name__ == 'EmergencyControl'
    assert s.NPU_CONTROL.__class__.__name__ == 'NPUControl'
    assert s.mtp_status()['settings'] == DEFAULT_MTP
    assert s.EMERGENCY.status()['settings'] == dict(enabled=True, min_available_mib=25)
    assert s.NPU_CONTROL.status()['settings'] == {'enabled': True}
    assert not s.MTP_BENCHMARK.status()['active'] and not s.NPU_CONTROL.benchmark_status()['running']
    assert s.COUNT_SWAP and '--load-mode' in s.model_args('/bin/llama-server')

    # Each persistent controller restores its own state without starting hardware.
    s.update_mtp_settings({'draft_max': 6})
    s.EMERGENCY.configure({'min_available_mib': 40})
    s.NPU_CONTROL.configure({'enabled': False})
    assert s.MTP_CONFIG.__class__(state_dir).settings['draft_max'] == 6
    assert s.EMERGENCY.__class__(s, state_dir).settings['min_available_mib'] == 40
    assert s.NPU_CONTROL.__class__(s, state_dir).settings == {'enabled': False}
    s.update_mtp_settings(DEFAULT_MTP)
    s.EMERGENCY.configure({'enabled': True, 'min_available_mib': 25})
    s.NPU_CONTROL.configure({'enabled': True})

    model = root / 'fake.gguf'
    model.write_bytes(b'GGUF')
    help_result = subprocess.CompletedProcess([], 0,
        '--spec-type --spec-draft-n-max --spec-draft-n-min --spec-draft-p-min '
        '--spec-draft-sampling --cache-type-k --cache-type-v --load-mode', '')

    @contextmanager
    def preflight(help_callback=None):
        with ExitStack() as stack:
            stack.enter_context(patch.object(s, 'MODEL', model))
            stack.enter_context(patch.object(s, 'EXPECTED_BYTES', 4))
            binary = stack.enter_context(patch.object(s, 'get_server_binary', return_value='/fake/llama-server'))
            stack.enter_context(patch.object(s.subprocess, 'run', side_effect=help_callback,
                                            return_value=help_result))
            spawn = stack.enter_context(patch.object(s.subprocess, 'Popen'))
            yield binary, spawn

    # A kill while --help/model preflight is in flight must invalidate the
    # launch even though no PID existed when the user pressed Kill model now.
    entered, release = threading.Event(), threading.Event()
    def slow_help(*args, **kwargs):
        entered.set()
        assert release.wait(3), 'preflight blocker was never released'
        return help_result
    with preflight(slow_help) as (_, spawn):
        thread, result = background(s.spawn_model)
        try:
            assert entered.wait(2)
            killed = s.EMERGENCY.kill()
            assert killed['cancelled_start'] and not killed['killed']
        finally:
            release.set()
        ok, reason = finished(thread, result)
        assert not ok and 'emergency' in reason.lower(), reason
        spawn.assert_not_called()
    assert not s.STATE['starting'] and s.STATE['proc'] is None

    gateway = importlib.import_module('authchat')
    gateway.APP = app / 'static'
    gateway.STORE = gateway.Store(state_dir)
    server = ThreadingHTTPServer(('127.0.0.1', 0), gateway.Gateway)
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    cookie = ''

    def call(method, path, body=None, *, action=True, origin=None):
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

    writes = [('/api/mtp/benchmark/start', {'profile': {}}), ('/api/mtp/benchmark/cancel', {}),
              ('/api/npu', {'enabled': True}), ('/api/npu/benchmark', {}), ('/api/npu/benchmark/cancel', {}),
              ('/api/emergency', {'enabled': True}), ('/api/emergency/kill', {})]
    reads = ['/api/mtp/benchmark', '/api/npu', '/api/npu/benchmark', '/api/emergency']
    try:
        for path in reads:
            assert call('GET', path)[0] == 401, path
        for path, body in writes:
            assert call('POST', path, body)[0] == 401, path
        token, error, code = gateway.STORE.authenticate('1140', '127.0.0.1')
        assert code == 200 and not error
        cookie = 'bonsai_session=' + token
        for path, body in writes:
            assert call('POST', path, body)[0] == 403, 'initial PIN may not mutate ' + path
        gateway.STORE.change_pin('1140', '928472')
        token, error, code = gateway.STORE.authenticate('928472', '127.0.0.1')
        assert code == 200 and not error
        cookie = 'bonsai_session=' + token
        for path, body in writes:
            assert call('POST', path, body, action=False)[0] == 403, path
            assert call('POST', path, body, origin='http://untrusted.invalid')[0] == 403, path
        for path in reads:
            assert call('GET', path)[0] == 200, path
        features = call('GET', '/api/version')[1]['features']
        assert {'mtp_benchmark', 'emergency_stop', 'npu_controls'} <= set(features)
        for path, body in [('/api/mtp/benchmark/start', {'prompt': 'arbitrary input'}),
                           ('/api/mtp/benchmark/cancel', {'pid': 1}),
                           ('/api/npu/benchmark', {'texts': ['arbitrary input']}),
                           ('/api/npu/benchmark/cancel', {'pid': 1}),
                           ('/api/npu', {'enabled': 'false'}),
                           ('/api/emergency/kill', {'pid': 1})]:
            assert call('POST', path, body)[0] == 400, path
        profile = {'thinking': False, 'temperature': 0.7, 'top_p': 0.8}
        with patch.object(s.MTP_BENCHMARK, 'start', return_value={'active': True}) as start:
            assert call('POST', '/api/mtp/benchmark/start', {'profile': profile}) == (202, {'active': True})
            start.assert_called_once_with(profile)
        with patch.object(s.MTP_BENCHMARK, 'cancel') as cancel:
            assert call('POST', '/api/mtp/benchmark/cancel', {})[0] == 202
            cancel.assert_called_once()
        with patch.object(s.NPU_CONTROL, 'start_benchmark', return_value={'benchmark': {'running': True}}) as start:
            assert call('POST', '/api/npu/benchmark', {})[0] == 202
            start.assert_called_once_with()
        with patch.object(s.NPU_CONTROL, 'cancel_benchmark', return_value={'running': False}) as cancel:
            assert call('POST', '/api/npu/benchmark/cancel', {})[0] == 200
            cancel.assert_called_once_with()

        # Neither benchmark flag may be bypassed even during a moment when its
        # request counter is zero, e.g. between candidate loads.
        with preflight() as (_, spawn), patch.object(s, 'npu_request') as npu:
            for flag in ('benchmark_active', 'npu_benchmark_active'):
                s.STATE[flag] = True
                try:
                    assert call('POST', '/v1/chat/completions', CHAT)[0] == 409
                    code, data = call('POST', '/control/start', {})
                    assert code in (409, 503) and 'speed test' in data.get('reason', data.get('error', '')).lower()
                    assert call('POST', '/control/stop', {})[0] == 409
                    assert call('POST', '/api/mtp', {'draft_max': 8})[0] == 409
                    assert call('POST', '/api/mtp/benchmark/start', {'profile': {}})[0] == 409
                    assert call('POST', '/api/npu/benchmark', {})[0] == 409
                    assert call('POST', '/npu/test', {})[0] == 409
                    assert call('POST', '/knowledge/add', {'text': 'test note'})[0] == 409
                    assert s.STATE['requests'] == 0
                finally:
                    s.STATE[flag] = False
            spawn.assert_not_called()
            npu.assert_not_called()

        # Chat owns a reservation during pending retrieval. An emergency stop
        # invalidates that request's generation before any later model launch.
        entered, release = threading.Event(), threading.Event()
        def slow_retrieval(path, payload=None, **kwargs):
            assert path == '/retrieve'
            assert s.STATE['requests'] == 1
            entered.set()
            assert release.wait(3), 'retrieval blocker was never released'
            return {'backend': 'synap-npu', 'npu_executed': True, 'items': []}
        with preflight() as (binary, spawn), patch.object(s, 'npu_request', side_effect=slow_retrieval):
            thread, result = background(lambda: call('POST', '/v1/chat/completions', CHAT))
            try:
                assert entered.wait(2)
                assert call('POST', '/api/mtp', {'draft_max': 8})[0] == 409
                code, killed = call('POST', '/api/emergency/kill', {})
                assert code == 200 and killed['cancelled_start'] and not killed['killed']
            finally:
                release.set()
            code, response = finished(thread, result)
            assert code == 503 and 'emergency' in response['error'].lower(), response
            binary.assert_not_called()
            spawn.assert_not_called()
        assert s.STATE['requests'] == 0 and s.STATE['proc'] is None

        # A graceful unload retains its PID but releases LOCK while it waits.
        # A concurrent emergency call can therefore deliver SIGKILL immediately.
        waiting, exited = threading.Event(), threading.Event()
        proc = Mock(pid=4242)
        proc.poll.side_effect = lambda: 0 if exited.is_set() else None
        def wait_for_exit(timeout):
            if timeout == 8:
                waiting.set()
                assert exited.wait(3), 'emergency kill could not interrupt graceful wait'
            else:
                assert timeout == 2 and exited.is_set()
            return 0
        proc.wait.side_effect = wait_for_exit
        signals = []
        def send_signal(pid, kind):
            assert pid == 4242, 'only the owned Bonsai process group may be signalled'
            signals.append(kind)
            if kind == signal.SIGKILL:
                exited.set()
        s.STATE['proc'] = proc
        with patch.object(s.os, 'killpg', side_effect=send_signal):
            thread, result = background(lambda: s.stop_model('Test graceful unload'))
            try:
                assert waiting.wait(2)
                assert s.LOCK.acquire(timeout=0.5), 'graceful process wait must not hold emergency lock'
                try:
                    assert s.STATE['proc'] is proc and s.STATE['stopping']
                finally:
                    s.LOCK.release()
                code, killed = call('POST', '/api/emergency/kill', {})
                assert code == 200 and killed['killed']
            finally:
                exited.set()
            assert finished(thread, result)
        assert signals == [signal.SIGTERM, signal.SIGKILL]
        assert s.STATE['proc'] is None and not s.STATE['stopping']

        # Slow health probes in /status must also leave the emergency lock free.
        entered, release = threading.Event(), threading.Event()
        proc = Mock(pid=4242)
        proc.poll.return_value = None
        s.STATE['proc'] = proc
        def slow_health():
            entered.set()
            assert release.wait(3)
            return True
        with patch.object(s, 'is_ready', side_effect=slow_health):
            thread, result = background(s.snapshot)
            try:
                assert entered.wait(2)
                assert s.LOCK.acquire(timeout=0.5), 'status health probe must not hold emergency lock'
                s.LOCK.release()
            finally:
                release.set()
            finished(thread, result)
        s.STATE['proc'] = None
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)

print('PASS: v7.2.6 full patch, persistent controls, authenticated APIs, benchmark isolation and emergency launch/unload races')
