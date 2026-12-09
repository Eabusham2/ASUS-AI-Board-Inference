#!/usr/bin/env python3
"""Install measured MTP tuning, NPU controls and a physical-RAM emergency stop."""
import ast
from pathlib import Path
import sys

from emergency_patch import patch as patch_emergency
from npu_patch import patch as patch_npu

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app')
HERE = Path(__file__).resolve().parent
VERSION = '7.2.6-speed-controls'


def replace(source, old, new, label):
    if source.count(old) != 1:
        raise ValueError(label + ': expected one source anchor; refusing to modify this base')
    return source.replace(old, new, 1)


def function(source, start, end, body, label):
    if source.count(start) != 1 or source.count(end) != 1:
        raise ValueError(label + ': function anchors changed')
    a, b = source.index(start), source.index(end)
    if b <= a:
        raise ValueError(label + ': invalid function order')
    return source[:a] + body + '\n\n' + source[b:]


sup = (ROOT / 'supervisor.py').read_text()
auth = (ROOT / 'authchat.py').read_text()
js = (ROOT / 'static/app.js').read_text()
html = (ROOT / 'static/index.html').read_text()
css = (ROOT / 'static/style.css').read_text()
if VERSION in auth or 'MTP_BENCHMARK' in sup:
    raise ValueError('Speed controls already installed; build from v7.2.5-mtp-settings')
if "APP_VERSION = '7.2.5-mtp-settings'" not in auth:
    raise ValueError('Base image is not Bonsai v7.2.5-mtp-settings')

sup = replace(sup, 'from urllib.parse import urlsplit\n',
              'from urllib.parse import urlsplit\nfrom mtp_benchmark import MTPBenchmark\n', 'Benchmark import')
sup = replace(sup, "    'npu_last_error':'', 'rag_matches':0,\n",
              "    'npu_last_error':'', 'rag_matches':0,\n"
              "    'benchmark_active': False, 'npu_benchmark_active': False,\n"
              "    'mtp_test_settings': None, 'stopping': False, 'settings_changing': False,\n",
              'Exclusive model operations')
sup = replace(sup, 'def mtp_status():\n', '''def effective_mtp_settings():
    with LOCK:
        return dict(STATE.get('mtp_test_settings') or MTP_CONFIG.settings)


def mtp_status():
''', 'Temporary benchmark configuration')
sup = function(sup, 'def mtp_status():\n', 'def update_mtp_settings(changes):\n', '''def mtp_status(check_health=True):
    # A health request may take two seconds; do not hold the emergency-stop
    # lock while waiting for it.
    with LOCK:
        p = STATE['proc']
        running = p is not None and p.poll() is None
        requests = STATE['requests']
        starting = STATE['starting'] or STATE['stopping'] or STATE['settings_changing']
        info = {'settings': dict(MTP_CONFIG.settings), 'defaults': dict(MTP_CONFIG.defaults),
                'active': effective_mtp_settings(), 'benchmark_active': STATE['benchmark_active'],
                'npu_benchmark_active': STATE['npu_benchmark_active'], 'running': running,
                'starting': starting, 'active_requests': requests, 'error': MTP_CONFIG.error}
    if check_health and running and not requests and not starting:
        info['starting'] = not is_ready()
    return info
''', 'Benchmark-aware MTP status')
sup = function(sup, 'def update_mtp_settings(changes):\n', 'def host_mem():\n', '''def update_mtp_settings(changes):
    with LOCK:
        settings = MTP_CONFIG.candidate(changes)
        changed = settings != MTP_CONFIG.settings
        if not changed and not MTP_CONFIG.error:
            return {**mtp_status(check_health=False), 'changed': False, 'model_unloaded': False}
        if (STATE['requests'] or STATE['starting'] or STATE['stopping'] or
                STATE['settings_changing'] or STATE['benchmark_active'] or STATE['npu_benchmark_active']):
            raise RuntimeError('Wait for the current reply, speed test or model operation before changing MTP')
        # Reserve the operation before releasing the lock. Emergency kill can
        # still interrupt a slow graceful unload because stop_model waits outside it.
        STATE['settings_changing'] = True
        STATE['requests'] += 1
        previous = dict(MTP_CONFIG.settings)
    try:
        if STATE['proc'] is not None and not is_ready():
            raise RuntimeError('Wait for the current model startup before changing MTP')
        with LOCK:
            MTP_CONFIG.save(settings)
        try:
            stopped = stop_model('MTP settings changed; reload on next chat') if changed else False
        except (OSError, RuntimeError):
            with LOCK:
                MTP_CONFIG.save(previous)
            raise
        log('MTP SETTINGS SAVED: ' + mtp_label(settings))
    finally:
        with LOCK:
            STATE['settings_changing'] = False
            STATE['requests'] -= 1
    return {**mtp_status(), 'changed': changed, 'model_unloaded': stopped}
''', 'Interruptible settings reload')
sup = replace(sup,
              "'speculative': ('draft-mtp:' + str(MTP_CONFIG.settings['draft_max'])\n"
              "                                if MTP_CONFIG.settings['enabled'] else 'none'),",
              "'speculative': ('draft-mtp:' + str(effective_mtp_settings()['draft_max'])\n"
              "                                if effective_mtp_settings()['enabled'] else 'none'),",
              'Actual active speculation status')
sup = replace(sup, "    with LOCK:\n        proc = STATE['proc']; starting = STATE['starting']\n",
              "    mtp_info = mtp_status()\n    with LOCK:\n        proc = STATE['proc']; starting = STATE['starting']\n",
              'Health probe outside the snapshot lock')
sup = replace(sup, "'mtp': mtp_status(), 'backend':",
              "'mtp': mtp_info, 'backend':", 'Nonblocking snapshot composition')
sup = replace(sup, 'cmd.extend(mtp_cli_args(MTP_CONFIG.settings))',
              'cmd.extend(mtp_cli_args(effective_mtp_settings()))', 'Tested CLI options')
sup = replace(sup, "        if MTP_CONFIG.settings['enabled']:\n",
              "        if effective_mtp_settings()['enabled']:\n", 'Tested CLI preflight')
sup = replace(sup, '+mtp_label(MTP_CONFIG.settings)\n',
              '+mtp_label(effective_mtp_settings())\n', 'Tested launch log')
sup = replace(sup, "def spawn_model():\n    with LOCK:\n        p = STATE['proc']\n", '''def spawn_model(benchmark=False, emergency_generation=None):
    with LOCK:
        if STATE['stopping'] or STATE['settings_changing']:
            return False, 'A model unload or settings change is still in progress'
        if STATE['npu_benchmark_active'] or (STATE['benchmark_active'] and not benchmark):
            return False, 'A speed test is running; cancel it before loading the model'
        if benchmark and (not STATE['benchmark_active'] or MTP_BENCHMARK.cancelled):
            return False, 'MTP speed test was cancelled'
        try:
            launch_generation = EMERGENCY.check_start(emergency_generation)
        except RuntimeError as exc:
            return False, str(exc)
        p = STATE['proc']
''', 'Guard model launches and capture emergency generation')
sup = replace(sup, '''        # Child's stdin is discarded. Logs go to Docker / Portainer logs.
        proc = subprocess.Popen(model_args(binary), stdin=subprocess.DEVNULL, env=env,
                                start_new_session=True)
        with LOCK:
            STATE['proc'] = proc; STATE['started_at'] = time.monotonic()
''', '''        # Check cancellation immediately before launch, with Popen and ownership
        # registration in the same critical section. A kill during preflight
        # cannot be followed by a late, untracked replacement process.
        with LOCK:
            EMERGENCY.check_start(launch_generation)
            if benchmark and MTP_BENCHMARK.cancelled:
                raise RuntimeError('MTP speed test was cancelled')
            proc = subprocess.Popen(model_args(binary), stdin=subprocess.DEVNULL, env=env,
                                    start_new_session=True)
            STATE['proc'] = proc; STATE['started_at'] = time.monotonic()
''', 'Atomic launch ownership')
sup = function(sup, 'def stop_model(reason):\n', 'def watchdog():\n', '''def stop_model(reason):
    with LOCK:
        p = STATE['proc']
        if not p or p.poll() is not None or STATE['stopping']:
            return False
        STATE['last_stop_reason'] = reason
        STATE['stopping'] = True
        # Keep ownership visible so emergency kill can interrupt this wait.
    log('STOPPING BONSAI ONLY: ' + reason)
    stopped = False
    try:
        if 'RAM' in reason or 'cgroup' in reason:
            for item in top_processes():
                log(f"RAM TOP25 pid={item['pid']} name={item['name']} rss={item['rss_mib']} MiB host_ram={item['ram_pct']}%")
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError as exc:
            log('Could not signal model: ' + str(exc))
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError('Bonsai did not stop; settings were not applied') from exc
        stopped = True
        return True
    finally:
        with LOCK:
            if stopped and STATE['proc'] is p:
                STATE['proc'] = None
            STATE['stopping'] = False
''', 'Emergency-interruptible graceful unload')
sup = replace(sup, '''        if path == '/control/stop':
            stopped = stop_model('User requested memory release')
            self.json_out(200, {'stopped':stopped,'status':snapshot()});return
''', '''        if path == '/control/stop':
            with LOCK:
                if STATE['benchmark_active'] or STATE['npu_benchmark_active'] or STATE['settings_changing']:
                    self.json_out(409, {'error':'Cancel the speed test first, or use Kill model now'});return
                STATE['settings_changing'] = True
            try:
                stopped = stop_model('User requested memory release')
                self.json_out(200, {'stopped':stopped,'status':snapshot()})
            finally:
                with LOCK: STATE['settings_changing'] = False
            return
''', 'Reserve manual model unload')
sup = replace(sup, '''        with LOCK:
            STATE['requests'] += 1; STATE['last_used'] = time.monotonic()
        try:
            try:
                if npu_skipping():
''', '''        with LOCK:
            if (STATE['benchmark_active'] or STATE['npu_benchmark_active'] or
                    STATE['settings_changing'] or STATE['stopping']):
                self.json_out(409, {'error':'A speed test or model operation is running; wait or cancel it before chatting'});return
            try:
                request_generation = EMERGENCY.check_start()
            except RuntimeError as exc:
                self.json_out(503, {'error':str(exc)});return
            STATE['requests'] += 1; STATE['last_used'] = time.monotonic()
        try:
            try:
                if npu_skipping():
''', 'Exclusive chat reservation before retrieval')
sup = replace(sup, '            ok, reason = spawn_model()\n            if not ok:\n',
              '            ok, reason = spawn_model(emergency_generation=request_generation)\n            if not ok:\n',
              'Cancel pending chat launch after emergency stop')
sup = replace(sup, '\ndef main():\n',
              '\nMTP_BENCHMARK = MTPBenchmark(sys.modules[__name__])\n\n\ndef main():\n',
              'Benchmark controller initialization')

auth = replace(auth, "APP_VERSION = '7.2.5-mtp-settings'", f"APP_VERSION = '{VERSION}'", 'Version')
start, end = auth.index('    def do_GET(self):\n'), auth.index('    def do_POST(self):\n')
getter = replace(auth[start:end], "        if path=='/api/mtp':\n",
                 "        if path=='/api/mtp/benchmark':\n"
                 "            self._reply(200,core.MTP_BENCHMARK.status());return\n"
                 "        if path=='/api/mtp':\n", 'Authenticated benchmark read')
auth = auth[:start] + getter + auth[end:]
start, end = auth.index('    def do_POST(self):\n'), auth.index('    def do_DELETE(self):\n')
poster = replace(auth[start:end], "        if path=='/api/mtp':\n", '''        if path=='/api/mtp/benchmark/start':
            try:
                body=self._read()
                if set(body)-{'profile'}:raise ValueError('Expected only a generation profile')
                self._reply(202,core.MTP_BENCHMARK.start(body.get('profile',{})))
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            except RuntimeError as e:self._reply(409,{'error':str(e)})
            return
        if path=='/api/mtp/benchmark/cancel':
            try:
                if self._read():raise ValueError('Cancel does not accept options')
                core.MTP_BENCHMARK.cancel()
                self._reply(202,core.MTP_BENCHMARK.status())
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            return
        if path=='/api/mtp':
''', 'Authenticated benchmark writes')
auth = auth[:start] + poster + auth[end:]
auth = replace(auth, 'BONSAI V7.2.5 STARTED:', 'BONSAI V7.2.6 STARTED:', 'Startup version')
auth = replace(auth, "'https_high_port','mtp_settings'",
               "'https_high_port','mtp_settings','mtp_benchmark','emergency_stop','npu_controls'",
               'Feature discovery')
html = replace(html, '<div class="panel-card"><h2>Generation options</h2>',
               (HERE / 'benchmark_ui.html').read_text() + '\n<div class="panel-card"><h2>Generation options</h2>',
               'MTP benchmark panel')
js = replace(js, '\nenter();', '\n' + (HERE / 'benchmark_ui.js').read_text() + '\nenter();',
             'MTP benchmark controls')
css += '\n' + (HERE / 'benchmark_ui.css').read_text()

sup, auth, js, html, css = patch_emergency(sup, auth, js, html, css)
sup, auth, js, html, css = patch_npu(sup, auth, js, html, css)
outputs = {'supervisor.py': sup, 'authchat.py': auth, 'static/app.js': js,
           'static/index.html': html, 'static/style.css': css}
for name in ('mtp_benchmark.py', 'emergency.py', 'npu_settings.py'):
    outputs[name] = (HERE / name).read_text()
# All anchors and Python syntax checks must succeed before any installed file changes.
for name, body in outputs.items():
    if name.endswith('.py'):
        ast.parse(body, filename=name)
for name, body in outputs.items():
    (ROOT / name).write_text(body)
print('BONSAI V7.2.6 PATCH OK: measured speed tests, separate NPU toggle and immediate RAM emergency stop')
