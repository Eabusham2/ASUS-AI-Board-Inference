#!/usr/bin/env python3
"""Add native NPU path controls to v7.2.7 without changing retrieval fallback."""
import ast
from pathlib import Path
import sys

from embedding_patch import patch as patch_embedding

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app')
HERE = Path(__file__).resolve().parent
VERSION = '7.2.8-native-npu'


def replace(source, old, new, label):
    if source.count(old) != 1:
        raise ValueError(label + ': expected exactly one v7.2.7 source anchor')
    return source.replace(old, new, 1)


sup = (ROOT / 'supervisor.py').read_text()
auth = (ROOT / 'authchat.py').read_text()
emergency = (ROOT / 'emergency.py').read_text()
npu = (ROOT / 'npu_settings.py').read_text()
js = (ROOT / 'static/app.js').read_text()
html = (ROOT / 'static/index.html').read_text()
css = (ROOT / 'static/style.css').read_text()
if "APP_VERSION = '7.2.7-cpu-retrieval'" not in auth or 'NPU_PATHS = ' in sup:
    raise ValueError('Build native NPU paths from the unmodified v7.2.7-cpu-retrieval image')

sup = replace(sup, 'from urllib.parse import urlsplit\n',
              'from urllib.parse import urlsplit\nfrom npu_paths import NPUPaths\n', 'Native path import')
sup = replace(sup, '\ndef main():\n',
              '\nNPU_PATHS = NPUPaths(sys.modules[__name__])\n\n\ndef main():\n', 'Native path controller')
sup = replace(sup, '    return env\n',
              "    env['BONSAI_NPU_PATHS'] = NPU_PATHS.enabled_csv()\n"
              "    env['BONSAI_NPU_STATS_FILE'] = str(NPU_PATHS.stats_path)\n"
              "    env['BONSAI_NPU_MIN_GAIN'] = '1.03'\n"
              "    env['XDG_CACHE_HOME'] = '/tmp/bonsai-npu-cache'\n"
              '    return env\n', 'Native launch preferences')
sup = replace(sup, '    mtp_info = mtp_status()\n',
              '    mtp_info = mtp_status()\n    npu_paths_info = NPU_PATHS.status()\n',
              'Read native statistics outside the model lock')
sup = replace(sup, "                'process_scope': str(PROC_ROOT),\n",
              "                'npu_paths': npu_paths_info,\n                'process_scope': str(PROC_ROOT),\n",
              'Native statistics status')
sup = replace(sup, "'npu_generation': 'not available/verified'",
              "'npu_generation': 'Optional native tensor paths; see measured execution counters'",
              'Accurate native generation status')
sup = replace(sup, "'CPU generation; NPU-first retrieval with optional CPU fallback'",
              "'CPU model with optional native NPU tensor paths; NPU-first retrieval with CPU fallback'",
              'Backend description')
sup = replace(sup, 'used for non-invasive Top-25 RSS reporting. Not a SyNAP NPU backend.',
              'used for non-invasive Top-25 RSS reporting. Native NPU routing is independently configurable.',
              'Supervisor description')

auth = replace(auth, "APP_VERSION = '7.2.7-cpu-retrieval'", f"APP_VERSION = '{VERSION}'", 'Version')
auth = replace(auth, 'BONSAI V7.2.7 STARTED', 'BONSAI V7.2.8 STARTED', 'Startup version')
auth = replace(auth, "'cpu_retrieval_fallback']", "'cpu_retrieval_fallback','native_npu_paths']", 'Capabilities')
auth = replace(auth, "'generation_backend':'ARM CPU'",
               "'generation_backend':'ARM CPU with optional measured native NPU tensor paths'", 'Model metadata')
start, end = auth.index('    def do_GET(self):\n'), auth.index('    def do_POST(self):\n')
getter = replace(auth[start:end], "        if path=='/api/npu':\n", '''        if path=='/api/npu/paths':
            self._reply(200,core.NPU_PATHS.status());return
        if path=='/api/npu/paths/test':
            self._reply(200,core.NPU_PATHS.test_status());return
        if path=='/api/npu':
''', 'Authenticated native path reads')
auth = auth[:start] + getter + auth[end:]
start, end = auth.index('    def do_POST(self):\n'), auth.index('    def do_DELETE(self):\n')
poster = replace(auth[start:end], "        if path in ('/api/npu','/api/npu/benchmark','/api/npu/benchmark/cancel'):\n", '''        if path in ('/api/npu/paths','/api/npu/paths/test','/api/npu/paths/test/cancel'):
            try:
                data=self._read()
                if path=='/api/npu/paths':
                    result=core.NPU_PATHS.configure(data)
                elif path=='/api/npu/paths/test':
                    if set(data)!={'paths'}:raise ValueError('Expected only the paths to test')
                    result=core.NPU_PATHS.start_test(data['paths'])
                else:
                    if data:raise ValueError('Cancel does not accept options')
                    result=core.NPU_PATHS.cancel_test()
                self._reply(200 if path=='/api/npu/paths' else 202,result)
            except (ValueError,TypeError) as exc:self._reply(400,{'error':str(exc)})
            except RuntimeError as exc:self._reply(409,{'error':str(exc)})
            except OSError as exc:self._reply(500,{'error':'Native NPU control failed: '+str(exc)})
            return
        if path in ('/api/npu','/api/npu/benchmark','/api/npu/benchmark/cancel'):
''', 'Authenticated native path changes and test actions')
auth = auth[:start] + poster + auth[end:]
emergency = replace(emergency,
                    "for name, method in (('MTP_BENCHMARK', 'cancel'), ('NPU_CONTROL', 'cancel_benchmark')):",
                    "for name, method in (('MTP_BENCHMARK', 'cancel'), ('NPU_CONTROL', 'cancel_benchmark'), ('NPU_PATHS', 'cancel_test')):",
                    'Emergency native-test cancellation')
npu, js, html = patch_embedding(npu, js, html)
html = replace(html, '<div class="panel-card" id="mtp-panel">',
               (HERE / 'paths_ui.html').read_text() + '\n<div class="panel-card" id="mtp-panel">', 'Native paths panel')
js = replace(js, '\nenter();', '\n' + (HERE / 'paths_ui.js').read_text() + '\nenter();', 'Native paths UI')
js = replace(js, "const d=await req('/status');", "const d=await req('/status');updateNpuPathsSummary(d);", 'Native UI status')
css += '\n' + (HERE / 'paths_ui.css').read_text()
outputs = {'supervisor.py': sup, 'authchat.py': auth, 'emergency.py': emergency,
           'npu_settings.py': npu, 'npu_paths.py': (HERE / 'npu_paths.py').read_text(),
           'static/app.js': js, 'static/index.html': html, 'static/style.css': css}
for name, source in outputs.items():
    if name.endswith('.py'):
        ast.parse(source, filename=name)
for name, source in outputs.items():
    (ROOT / name).write_text(source)
print('BONSAI V7.2.8 PATCH OK: independent native NPU paths, on-board tester and no overall NPU test limit')
