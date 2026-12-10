"""Exercise the complete patch chain, persisted MTP configuration and PIN API.

The HTTP tests run the real gateway locally. Model/NPU calls are replaced only
where hardware would otherwise be required; no downloaded weights are needed.
"""
from pathlib import Path
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = Path(__file__).resolve().parents[1]
IMAGES = HERE.parent
DEFAULTS = dict(enabled=False, draft_max=2, draft_min=2,
                probability_min=0, sampling='probabilistic')
CUSTOM = dict(enabled=True, draft_max=7, draft_min=2,
              probability_min=0.65, sampling='probabilistic')
ENV_KEYS = ('ENABLED', 'DRAFT_MAX', 'DRAFT_MIN', 'PROBABILITY_MIN', 'SAMPLING')


def patch_app(app, through_mtp=True):
    app.mkdir()
    for name in ('supervisor.py', 'authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7' / name, app / name)
    shutil.copytree(IMAGES / 'cpu-v7' / 'static', app / 'static')
    for name in ('authchat.py', 'pin_store.py'):
        shutil.copy(IMAGES / 'cpu-v7.1' / name, app / name)
    shutil.copy(IMAGES / 'cpu-v7.1/static/index.html', app / 'static/index.html')
    scripts = ['cpu-v7.2.1/apply_prism_v721.py', 'cpu-v7.2.2/apply_swap_v722.py',
               'cpu-v7.2.3/apply_model_in_ram_v723.py', 'cpu-v7.2.4/apply_lazy_kv_v724.py']
    if through_mtp:
        scripts.append('cpu-v7.2.5/apply_mtp_v725.py')
    for script in scripts:
        subprocess.run([sys.executable, str(IMAGES / script), str(app)], check=True)


def files_at(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def rejected(fn, kind=ValueError):
    try:
        fn()
    except kind:
        return
    raise AssertionError('Expected ' + kind.__name__)


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    app = tmp / 'app'
    patch_app(app, through_mtp=False)
    wrong = tmp / 'wrong-base'
    shutil.copytree(app, wrong)
    auth_file = wrong / 'authchat.py'
    auth_file.write_text(auth_file.read_text().replace('7.2.4-lazy-kv', '7.2.3-model-in-ram'))
    before = files_at(wrong)
    result = subprocess.run([sys.executable, str(HERE / 'apply_mtp_v725.py'), str(wrong)],
                            capture_output=True, text=True)
    assert result.returncode != 0 and files_at(wrong) == before, 'wrong base must stay intact'
    subprocess.run([sys.executable, str(HERE / 'apply_mtp_v725.py'), str(app)], check=True)
    before = files_at(app)
    result = subprocess.run([sys.executable, str(HERE / 'apply_mtp_v725.py'), str(app)],
                            capture_output=True, text=True)
    assert result.returncode != 0 and files_at(app) == before, 'duplicate patch must not write'
    if shutil.which('node'):
        subprocess.run(['node', '--check', str(app / 'static/app.js')], check=True)

    os.environ['BONSAI_API_KEY'] = 'test-only-key-with-at-least-32-characters'
    os.environ['BONSAI_REQUIRE_NPU'] = 'false'
    sys.path.insert(0, str(app))

    def load(state, **env):
        for key in ENV_KEYS:
            os.environ.pop('BONSAI_MTP_' + key, None)
        os.environ.update(env)
        os.environ['BONSAI_STATE_DIR'] = str(state)
        sys.modules.pop('supervisor', None)
        return importlib.import_module('supervisor')

    state = tmp / 'state'
    s = load(state)
    assert s.mtp_status()['settings'] == DEFAULTS
    args = s.model_args('/bin/llama-server')
    assert args[args.index('--spec-type') + 1] == 'none', 'new installs use CPU decoding without drafts'
    assert not any(a.startswith('--spec-draft-') for a in args)
    default_drafts = sys.modules['mtp_settings'].mtp_cli_args({**DEFAULTS, 'enabled': True})
    for flag, value in [('--spec-draft-n-max', '2'), ('--spec-draft-n-min', '2'),
                        ('--spec-draft-sampling', 'probabilistic')]:
        assert default_drafts[default_drafts.index(flag) + 1] == value
    assert args[args.index('-c') + 1] == '65536'
    assert args[args.index('--cache-type-k') + 1] == 'q4_0'
    assert '--load-mode' in args and s.COUNT_SWAP, 'prior memory fixes must remain'
    assert s.update_mtp_settings(CUSTOM)['changed']
    args = s.model_args('/bin/llama-server')
    assert args[args.index('--spec-type') + 1] == 'draft-mtp'
    for flag, value in [('--spec-draft-n-max', '7'), ('--spec-draft-n-min', '2'),
                        ('--spec-draft-p-min', '0.65'), ('--spec-draft-sampling', 'probabilistic')]:
        args = s.model_args('/bin/llama-server')
        assert args[args.index(flag) + 1] == value, (flag, args)
    saved = state / 'mtp-settings.json'
    assert saved.is_file()
    s = load(state, BONSAI_MTP_DRAFT_MAX='5')
    assert s.mtp_status()['settings'] == CUSTOM, 'saved settings must survive restart and override defaults'
    assert s.mtp_status()['defaults']['draft_max'] == 5
    s.update_mtp_settings({'enabled': False})
    args = s.model_args('/bin/llama-server')
    assert args[args.index('--spec-type') + 1] == 'none'
    assert not any(a.startswith('--spec-draft-') for a in args), 'off must not initialize a draft engine'
    assert s.mtp_status()['settings']['draft_max'] == 7, 'turning off must retain tuning'
    s = load(state)
    assert not s.mtp_status()['settings']['enabled']
    # Disabled MTP must not require optional draft flags during binary preflight.
    model = tmp / 'fake.gguf'
    model.write_bytes(b'GGUF')
    child = Mock(pid=4242)
    child.poll.return_value = None
    help_result = subprocess.CompletedProcess([], 0, '--spec-type --cache-type-k --cache-type-v --load-mode', '')
    with patch.object(s, 'MODEL', model), patch.object(s, 'EXPECTED_BYTES', 4), \
            patch.object(s, 'get_server_binary', return_value='/bin/llama-server'), \
            patch.object(s, 'host_mem', return_value=dict(usable_mib=6000, available_mib=3000, swap_usable_mib=3000)), \
            patch.object(s.subprocess, 'run', return_value=help_result), \
            patch.object(s.subprocess, 'Popen', return_value=child):
        assert s.spawn_model()[0], 'MTP off must start without draft flags in --help'
    s.STATE['proc'] = None
    s.update_mtp_settings(DEFAULTS)

    invalid = [None, [], {'unknown': 1}, {'enabled': 'false'}, {'enabled': 1},
               {'draft_max': 0}, {'draft_max': 65}, {'draft_max': True}, {'draft_max': 2.5},
               {'draft_min': -1}, {'draft_min': 3}, {'draft_min': False}, {'draft_min': 0.5},
               {'probability_min': -0.1}, {'probability_min': 1.1}, {'probability_min': True},
               {'probability_min': '0.5'}, {'probability_min': float('nan')},
               {'probability_min': float('inf')}, {'sampling': 'beam'}]
    before = saved.read_bytes()
    for value in invalid:
        rejected(lambda value=value: s.update_mtp_settings(value))
    assert saved.read_bytes() == before and s.mtp_status()['settings'] == DEFAULTS
    for busy_field, busy_value in [('requests', 1), ('starting', True)]:
        s.STATE[busy_field] = busy_value
        rejected(lambda: s.update_mtp_settings(CUSTOM), RuntimeError)
        assert not s.update_mtp_settings(DEFAULTS)['changed'], 'unchanged settings are a harmless no-op'
        s.STATE[busy_field] = False if busy_field == 'starting' else 0
    with patch('mtp_settings.os.replace', side_effect=OSError('simulated full storage')):
        with patch.object(s, 'stop_model') as stop:
            rejected(lambda: s.update_mtp_settings(CUSTOM), OSError)
            stop.assert_not_called()
    assert saved.read_bytes() == before and s.mtp_status()['settings'] == DEFAULTS

    proc = Mock(pid=4242)
    proc.poll.return_value = None
    s.STATE['proc'] = proc
    with patch.object(s, 'is_ready', return_value=False):
        assert s.mtp_status()['starting'], 'manual load stays busy until the model health check succeeds'
        rejected(lambda: s.update_mtp_settings(CUSTOM), RuntimeError)
        assert saved.read_bytes() == before and s.mtp_status()['settings'] == DEFAULTS
    def unload(reason):
        s.STATE['proc'] = None
        return True
    with patch.object(s, 'is_ready', return_value=True), patch.object(s, 'stop_model', side_effect=unload) as stop:
        result = s.update_mtp_settings(CUSTOM)
        assert result['model_unloaded'] and result['changed'] and not result['running']
        stop.assert_called_once()

    # A model ignoring SIGTERM must fully exit after SIGKILL before a new load.
    proc = Mock(pid=4242)
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired('llama-server', 8), 0]
    s.STATE['proc'] = proc
    with patch.object(s, 'is_ready', return_value=True), patch.object(s.os, 'killpg') as kill:
        result = s.update_mtp_settings(DEFAULTS)
        assert result['model_unloaded'] and s.STATE['proc'] is None
        assert [c.args for c in kill.call_args_list] == [(4242, s.signal.SIGTERM), (4242, s.signal.SIGKILL)]
    assert [c.kwargs for c in proc.wait.call_args_list] == [{'timeout': 8}, {'timeout': 8}]

    # If even SIGKILL cannot reap it, keep ownership and restore the previous settings.
    proc = Mock(pid=4242)
    proc.poll.return_value = None
    proc.wait.side_effect = subprocess.TimeoutExpired('llama-server', 8)
    s.STATE['proc'] = proc
    before = saved.read_bytes()
    with patch.object(s, 'is_ready', return_value=True), patch.object(s.os, 'killpg') as kill:
        rejected(lambda: s.update_mtp_settings(CUSTOM), RuntimeError)
        assert s.STATE['proc'] is proc and s.mtp_status()['settings'] == DEFAULTS
        assert [c.args for c in kill.call_args_list] == [(4242, s.signal.SIGTERM), (4242, s.signal.SIGKILL)]
    assert [c.kwargs for c in proc.wait.call_args_list] == [{'timeout': 8}, {'timeout': 8}]
    assert saved.read_bytes() == before, 'failed stop must roll back persisted settings'
    s.STATE['proc'] = None
    saved.write_text('{broken json')
    s = load(state)
    assert s.mtp_status()['error'] and s.mtp_status()['settings'] == DEFAULTS
    assert saved.read_text() == '{broken json', 'bad saved file should remain recoverable'
    s = load(tmp / 'env-state', BONSAI_MTP_ENABLED='false', BONSAI_MTP_DRAFT_MAX='9',
             BONSAI_MTP_DRAFT_MIN='3', BONSAI_MTP_PROBABILITY_MIN='0.4',
             BONSAI_MTP_SAMPLING='probabilistic')
    assert s.mtp_status()['settings'] == dict(enabled=False, draft_max=9, draft_min=3,
                                            probability_min=0.4, sampling='probabilistic')
    s = load(tmp / 'invalid-env-state', BONSAI_MTP_DRAFT_MAX='nan')
    assert s.mtp_status()['error'] and s.mtp_status()['settings'] == DEFAULTS

    # Real HTTP routes: MTP settings share the existing PIN and CSRF protection.
    s = load(tmp / 'api-state')
    s.log = lambda message: None
    s.top_processes = lambda: []
    s.container_mem = lambda: None
    s.host_mem = lambda: dict(total_mib=4096, available_mib=3000, usable_mib=6000,
                             used_pct=27, usable_used_pct=20, swap_usable_mib=3000)
    sys.modules.pop('authchat', None)
    gateway = importlib.import_module('authchat')
    gateway.APP = app / 'static'
    gateway.STORE = gateway.Store(tmp / 'api-state')
    server = ThreadingHTTPServer(('127.0.0.1', 0), gateway.Gateway)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cookie = ''

    def call(method, path='/api/mtp', body=None, *, authenticated=True, action=True, origin=None):
        conn = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        headers = {'Content-Type': 'application/json', 'Connection': 'close'}
        if authenticated and cookie:
            headers['Cookie'] = cookie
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
        assert call('GET')[0] == 401
        assert call('POST', body=CUSTOM)[0] == 401
        token, error, code = gateway.STORE.authenticate('1140', '127.0.0.1')
        assert code == 200 and not error
        cookie = 'bonsai_session=' + token
        assert call('POST', body=CUSTOM)[0] == 403, 'default PIN cannot mutate runtime settings'
        gateway.STORE.change_pin('1140', '928472')
        token, error, code = gateway.STORE.authenticate('928472', '127.0.0.1')
        cookie = 'bonsai_session=' + token
        assert call('POST', body=CUSTOM, action=False)[0] == 403
        assert call('POST', body=CUSTOM, origin='http://untrusted.invalid')[0] == 403
        assert call('GET')[1]['settings'] == DEFAULTS
        for value in invalid:
            assert call('POST', body=value)[0] == 400, value
        for field, value in [('requests', 1), ('starting', True)]:
            s.STATE[field] = value
            assert call('POST', body=CUSTOM)[0] == 409
            s.STATE[field] = False if field == 'starting' else 0
        code, result = call('POST', body=CUSTOM)
        assert code == 200 and result['settings'] == CUSTOM
        assert call('GET', '/api/model')[1]['speculation'] != 'MTP draft 2'
        assert call('GET', '/status')[1]['speculative'] != 'draft-mtp:2'
        assert call('POST', body={'enabled': False})[0] == 200
        off_model = call('GET', '/api/model')[1]['speculation'].lower()
        assert 'off' in off_model or 'none' in off_model, off_model

        # A settings save must see chat as busy throughout retrieval and startup.
        seen = []
        def retrieve(*args, **kwargs):
            seen.append(s.STATE['requests'])
            assert s.STATE['requests'] > 0, 'reserve model use before retrieval'
            assert call('POST', body={'enabled': True})[0] == 409
            return {'backend': 'synap-npu', 'npu_executed': True, 'items': []}
        def refuse_start():
            seen.append(s.STATE['requests'])
            assert s.STATE['requests'] > 0, 'reserve model use before spawn'
            return False, 'simulated memory refusal'
        with patch.object(s, 'npu_request', side_effect=retrieve), patch.object(s, 'spawn_model', side_effect=refuse_start):
            code, result = call('POST', '/v1/chat/completions',
                                {'messages': [{'role': 'user', 'content': 'hello'}], 'stream': False})
        assert code == 503 and len(seen) == 2 and s.STATE['requests'] == 0
        assert call('POST', body={'enabled': True})[0] == 200, 'failed start must release its busy reservation'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

print('PASS: MTP patch guards, validated CLI controls, persistent settings, atomic save, busy protection and authenticated HTTP API')
