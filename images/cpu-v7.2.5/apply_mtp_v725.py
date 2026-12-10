#!/usr/bin/env python3
"""Apply configurable MTP to v7.2.4, preserving the existing runtime and guards."""
import ast
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app')
HERE = Path(__file__).resolve().parent
VERSION = '7.2.5-mtp-settings'


def replace(source, old, new, label):
    if source.count(old) != 1:
        raise ValueError(label + ': expected one source anchor; refusing to modify this base')
    return source.replace(old, new, 1)


sup = (ROOT / 'supervisor.py').read_text()
auth = (ROOT / 'authchat.py').read_text()
js = (ROOT / 'static/app.js').read_text()
html = (ROOT / 'static/index.html').read_text()
css = (ROOT / 'static/style.css').read_text()
module = (HERE / 'mtp_settings.py').read_text()
if VERSION in auth or 'MTP_CONFIG' in sup:
    raise ValueError('MTP patch already applied; build from v7.2.4-lazy-kv')
if "APP_VERSION = '7.2.4-lazy-kv'" not in auth:
    raise ValueError('Base image is not Bonsai v7.2.4-lazy-kv')

sup = replace(sup, 'from urllib.parse import urlsplit\n',
    'from urllib.parse import urlsplit\n'
    'from mtp_settings import MTPConfig, mtp_cli_args, mtp_label\n', 'MTP import')
sup = replace(sup, 'def host_mem():\n', '''MTP_CONFIG = MTPConfig(os.environ.get('BONSAI_STATE_DIR', '/state'))


def mtp_status():
    with LOCK:
        p = STATE['proc']
        running = p is not None and p.poll() is None
        starting = STATE['starting'] or (running and not STATE['requests'] and not is_ready())
        return {'settings': dict(MTP_CONFIG.settings), 'defaults': dict(MTP_CONFIG.defaults),
                'running': running,
                'starting': starting, 'active_requests': STATE['requests'],
                'error': MTP_CONFIG.error}


def update_mtp_settings(changes):
    # Keep checking, saving and unloading under one lock. A new chat cannot
    # spawn a replacement while the previous idle model is still stopping.
    with LOCK:
        settings = MTP_CONFIG.candidate(changes)
        changed = settings != MTP_CONFIG.settings
        if not changed and not MTP_CONFIG.error:
            return {**mtp_status(), 'changed': False, 'model_unloaded': False}
        if STATE['requests'] or mtp_status()['starting']:
            raise RuntimeError('Wait for the current reply or model startup to finish before changing MTP')
        # Failed writes leave both the running model and current options intact.
        previous = dict(MTP_CONFIG.settings)
        MTP_CONFIG.save(settings)
        try:
            stopped = stop_model('MTP settings changed; reload on next chat') if changed else False
        except (OSError, RuntimeError):
            MTP_CONFIG.save(previous)
            raise
        log('MTP SETTINGS SAVED: ' + mtp_label(settings))
        return {**mtp_status(), 'changed': changed, 'model_unloaded': stopped}


def host_mem():
''', 'Persistent MTP settings')
sup = replace(sup, "'speculative': 'draft-mtp:2',",
    "'speculative': ('draft-mtp:' + str(MTP_CONFIG.settings['draft_max'])\n"
    "                                if MTP_CONFIG.settings['enabled'] else 'none'),\n"
    "                'mtp': mtp_status(),", 'Dynamic status')
sup = replace(sup, "'model': 'Ternary Bonsai 2 4B PQ2_0 + MTP'",
    "'model': 'Ternary Bonsai 2 4B PQ2_0'", 'Model status name')
sup = replace(sup, """           '--cache-type-v', 'q4_0', '--spec-type', 'draft-mtp',
           '--spec-draft-n-max', '2', '--spec-draft-n-min', '0',
           '--spec-draft-p-min', '0', '-t', str(THREADS), '-tb', str(THREADS),
""", """           '--cache-type-v', 'q4_0', '-t', str(THREADS), '-tb', str(THREADS),
""", 'Remove fixed draft flags')
sup = replace(sup,
    '    # No daemon --sleep flag: the supervisor will terminate/reload model on idle to reclaim RAM.\n',
    "    with LOCK:\n        cmd.extend(mtp_cli_args(MTP_CONFIG.settings))\n"
    '    # No daemon --sleep flag: the supervisor will terminate/reload model on idle to reclaim RAM.\n',
    'Configured draft flags')
sup = replace(sup,
    "        for flag in ['--spec-type', '--spec-draft-n-max', '--cache-type-k', '--cache-type-v']:\n",
    "        flags = ['--spec-type', '--cache-type-k', '--cache-type-v']\n"
    "        if MTP_CONFIG.settings['enabled']:\n"
    "            flags += ['--spec-draft-n-max', '--spec-draft-n-min',\n"
    "                      '--spec-draft-p-min', '--spec-draft-sampling']\n"
    "        for flag in flags:\n", 'Enabled-only draft preflight')
sup = replace(sup, 'refusing to change required 64K/MTP/Q4 configuration',
    'cannot apply the requested model configuration', 'Preflight error')
sup = replace(sup,
    "        log('MODEL STARTED pid='+str(proc.pid)+' (requested 64K context, Q4 KV, 2-token MTP'\n",
    "        log('MODEL STARTED pid='+str(proc.pid)+' (requested 64K context, Q4 KV, '\n"
    "            +mtp_label(MTP_CONFIG.settings)\n", 'Accurate launch log')
sup = replace(sup, """    except subprocess.TimeoutExpired:
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
    return True
""", """    except subprocess.TimeoutExpired:
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired as exc:
            with LOCK:
                STATE['proc'] = p
            raise RuntimeError('Bonsai did not stop; settings were not applied') from exc
    return True
""", 'Wait for killed model to release its port')

# Count model use before retrieval/startup, including failures. Otherwise saving
# between spawn_model() and the old request increment could interrupt a reply.
begin = "        try:\n            if npu_skipping():\n"
end = "        try:\n            for _ in range(120):\n"
reservation = "        with LOCK:\n            STATE['requests'] += 1; STATE['last_used'] = time.monotonic()\n"
if sup.count(begin) != 1 or sup.count(end) != 1:
    raise ValueError('Chat lifecycle anchors missing; refusing upgrade')
a, b = sup.index(begin), sup.index(end)
preparation = replace(sup[a:b], reservation, '', 'Move request reservation')
sup = sup[:a] + reservation + '        try:\n' + ''.join(
    '    ' + line if line.strip() else line for line in preparation.splitlines(keepends=True)
) + sup[b + len('        try:\n'):]

auth = replace(auth, "APP_VERSION = '7.2.4-lazy-kv'", f"APP_VERSION = '{VERSION}'", 'Version')
auth = replace(auth, "        if path=='/api/chats':\n",
    "        if path=='/api/mtp':\n"
    "            self._reply(200,core.mtp_status());return\n"
    "        if path=='/api/chats':\n", 'Authenticated MTP read')
auth = replace(auth, "'speculation':'MTP draft 2',",
    "'speculation':core.mtp_label(core.mtp_status()['settings']),", 'Model metadata')
auth = replace(auth, "        if path=='/api/chats/new':\n", '''        if path=='/api/mtp':
            try:self._reply(200,core.update_mtp_settings(self._read()))
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            except RuntimeError as e:self._reply(409,{'error':str(e)})
            except OSError as e:self._reply(500,{'error':'Could not save MTP settings: '+str(e)})
            return
        if path=='/api/chats/new':
''', 'Authenticated MTP write after PIN/CSRF checks')
auth = replace(auth, "    core.log('BONSAI V7.2.4 STARTED: '+APP_VERSION+'; browser uses PIN')\n",
    "    core.log('BONSAI V7.2.5 STARTED: '+APP_VERSION+'; browser uses PIN')\n"
    "    core.log('MTP configuration: '+core.mtp_label(core.MTP_CONFIG.settings))\n"
    "    if core.MTP_CONFIG.error:core.log(core.MTP_CONFIG.error)\n", 'Startup log')
auth = replace(auth, "'system_prompt','https_high_port'", "'system_prompt','https_high_port','mtp_settings'",
    'Feature discovery')

html = replace(html, '<div class="panel-card"><h2>Generation options</h2>',
    (HERE / 'mtp_ui.html').read_text() + '\n<div class="panel-card"><h2>Generation options</h2>',
    'MTP settings panel')
html = replace(html, '· PQ2_0 · MTP</small>',
    '· PQ2_0 · <span id="mtp-chat-badge">MTP: checking</span></small>', 'Chat MTP badge')
html = replace(html, '· Q4 KV · MTP · 10 min idle unload by default',
    '· Q4 KV · <span id="mtp-summary">MTP: checking</span> · 10 min idle unload by default', 'Model MTP summary')
js = replace(js, '\nenter();', '\n' + (HERE / 'mtp_ui.js').read_text() + '\nenter();', 'MTP controls')
js = replace(js, "const d=await req('/status');",
    "const d=await req('/status');updateMtpSummary(d);", 'Refresh MTP status')
js = replace(js, '· MTP · Min free RAM',
    "· ${d.mtp.settings.enabled?'MTP up to '+d.mtp.settings.draft_max+' tokens':'MTP off'} · Min free RAM",
    'Dashboard MTP state')
css = replace(css, 'button,input,textarea{font:inherit}',
    'button,input,textarea,select{font:inherit}', 'Select font')
css = replace(css, '.settings-grid input{', '.settings-grid input,.settings-grid select{', 'Select styling')

outputs = {'supervisor.py': sup, 'authchat.py': auth, 'mtp_settings.py': module,
           'static/app.js': js, 'static/index.html': html, 'static/style.css': css}
# Complete every anchor and syntax check before writing any installed files.
for name, body in outputs.items():
    if name.endswith('.py'):
        ast.parse(body, filename=name)
for name, body in outputs.items():
    (ROOT / name).write_text(body)
print('BONSAI V7.2.5 PATCH OK: persistent MTP toggle, draft counts, probability and sampling')
