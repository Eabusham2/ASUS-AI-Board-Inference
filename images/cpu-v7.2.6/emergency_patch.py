"""Exact source edits for the v7.2.6 emergency controls; writes are owned by caller."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def replace(source, old, new, label):
    if source.count(old) != 1:
        raise ValueError(label + ': expected exactly one source anchor')
    return source.replace(old, new, 1)


def patch(sup, auth, js, html, css):
    if 'EMERGENCY = EmergencyControl(' in sup:
        raise ValueError('Emergency controls already installed')
    sup = replace(sup, 'from urllib.parse import urlsplit\n',
                  'from urllib.parse import urlsplit\nfrom emergency import EmergencyControl\n', 'Emergency import')
    sup = replace(sup, '\ndef main():\n',
                  '\nEMERGENCY = EmergencyControl(sys.modules[__name__])\n\n\ndef main():\n', 'Emergency initialization')
    sup = replace(sup, "                'process_scope': str(PROC_ROOT),\n",
                  "                'emergency': EMERGENCY.status(),\n                'process_scope': str(PROC_ROOT),\n",
                  'Emergency status')
    sup = replace(sup, '            if p is not None and p.poll() is None:\n',
                  '            if EMERGENCY.watchdog(mem):\n                pass\n'
                  '            elif p is not None and p.poll() is None:\n', 'Physical RAM watchdog')

    start, end = auth.index('    def do_GET(self):\n'), auth.index('    def do_POST(self):\n')
    getter = replace(auth[start:end], "        if path=='/api/mtp':\n",
                     "        if path=='/api/emergency':\n"
                     "            self._reply(200,core.EMERGENCY.status());return\n"
                     "        if path=='/api/mtp':\n", 'Authenticated emergency read')
    auth = auth[:start] + getter + auth[end:]
    start, end = auth.index('    def do_POST(self):\n'), auth.index('    def do_DELETE(self):\n')
    poster = replace(auth[start:end], "        if path=='/api/mtp':\n", '''        if path=='/api/emergency':
            try:self._reply(200,core.EMERGENCY.configure(self._read()))
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            except OSError as e:self._reply(500,{'error':'Could not save emergency settings: '+str(e)})
            return
        if path=='/api/emergency/kill':
            try:
                if self._read():raise ValueError('Emergency stop does not accept process IDs or options')
                self._reply(200,core.EMERGENCY.kill())
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            except RuntimeError as e:self._reply(503,{'error':str(e)})
            return
        if path=='/api/mtp':
''', 'Authenticated emergency writes after PIN and CSRF checks')
    auth = auth[:start] + poster + auth[end:]
    html = replace(html, '<div class="panel-card" id="mtp-panel">',
                   (HERE / 'emergency_ui.html').read_text() + '\n<div class="panel-card" id="mtp-panel">',
                   'Emergency settings panel')
    js = replace(js, '\nenter();', '\n' + (HERE / 'emergency_ui.js').read_text() + '\nenter();',
                 'Emergency settings controls')
    js = replace(js, "const d=await req('/status');", "const d=await req('/status');updateEmergencySummary(d);",
                 'Emergency status refresh')
    css += '\n.panel-card button.emergency-kill{background:#763c46;border-color:#ab515d;color:#fff}\n'
    return sup, auth, js, html, css
