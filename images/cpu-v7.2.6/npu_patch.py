"""Source edits for the NPU toggle and embedding test; caller owns final writes."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def replace(source, old, new, label):
    if source.count(old) != 1:
        raise ValueError(label + ': expected exactly one source anchor')
    return source.replace(old, new, 1)


def patch(sup, auth, js, html, css):
    if 'NPU_CONTROL = NPUControl(' in sup:
        raise ValueError('NPU controls already installed')
    sup = replace(sup, 'from urllib.parse import urlsplit\n',
                  'from urllib.parse import urlsplit\nfrom npu_settings import NPUControl\n', 'NPU controls import')
    sup = replace(sup, '\ndef main():\n',
                  '\nNPU_CONTROL = NPUControl(sys.modules[__name__])\n\n\ndef main():\n', 'NPU controls initialization')
    sup = replace(sup, "                'process_scope': str(PROC_ROOT),\n",
                  "                'npu_enabled': NPU_CONTROL.enabled, 'npu_control': NPU_CONTROL.status(),\n"
                  "                'process_scope': str(PROC_ROOT),\n", 'NPU settings status')
    sup = replace(sup, "    return not NPU_REQUIRED and time.monotonic() < STATE.get('npu_skip_until', 0.0)\n",
                  "    return not NPU_CONTROL.enabled or (not NPU_REQUIRED and time.monotonic() < STATE.get('npu_skip_until', 0.0))\n",
                  'NPU disabled means no recall writes')
    sup = replace(sup, '    """Call real SyNAP NPU worker; fail closed, never fake NPU embeddings."""\n',
                  '    """Call real SyNAP NPU worker; fail closed, never fake NPU embeddings."""\n'
                  "    if not NPU_CONTROL.enabled:\n        raise RuntimeError('NPU retrieval is disabled in Settings')\n",
                  'Central NPU toggle gate')

    # The model can still answer with retrieval disabled, including required-NPU
    # deployments. When enabled, existing required/failure behavior is unchanged.
    begin = '            try:\n                if npu_skipping():\n'
    end = '            ok, reason = spawn_model'
    if sup.count(begin) != 1:
        raise ValueError('NPU retrieval lifecycle anchors missing')
    a = sup.index(begin)
    b = sup.find(end, a)
    if b < 0:
        raise ValueError('NPU retrieval launch anchor missing')
    retrieval = replace(sup[a:b], '                if NPU_REQUIRED:\n',
                        '                if NPU_REQUIRED and NPU_CONTROL.enabled:\n',
                        'Intentional NPU disable permits CPU reply')
    sup = sup[:a] + '            if NPU_CONTROL.enabled:\n' + ''.join(
        '    ' + line if line.strip() else line for line in retrieval.splitlines(keepends=True)
    ) + "            data=json.dumps(request).encode('utf-8')\n" + sup[b:]

    # Legacy dashboard NPU test and note routes also reserve the hardware so a
    # benchmark cannot start halfway through one of those direct calls.
    begin = "        if path in ('/npu/test', '/knowledge/add'):\n"
    end = "        if path != '/v1/chat/completions':\n"
    if sup.count(begin) != 1 or sup.count(end) != 1:
        raise ValueError('Direct NPU route anchors missing')
    a, b = sup.index(begin), sup.index(end)
    direct = sup[a + len(begin):b]
    sup = sup[:a] + begin + '            try:\n                with NPU_CONTROL.direct_request():\n' + ''.join(
        '        ' + line if line.strip() else line for line in direct.splitlines(keepends=True)
    ) + "            except RuntimeError as exc:\n                self.json_out(409,{'error':str(exc)})\n            return\n" + sup[b:]

    start, end = auth.index('    def do_GET(self):\n'), auth.index('    def do_POST(self):\n')
    getter = replace(auth[start:end], "        if path=='/api/mtp':\n",
                     "        if path=='/api/npu':\n            self._reply(200,core.NPU_CONTROL.status());return\n"
                     "        if path=='/api/npu/benchmark':\n            self._reply(200,core.NPU_CONTROL.benchmark_status());return\n"
                     "        if path=='/api/mtp':\n", 'Authenticated NPU reads')
    auth = auth[:start] + getter + auth[end:]
    start, end = auth.index('    def do_POST(self):\n'), auth.index('    def do_DELETE(self):\n')
    poster = replace(auth[start:end], "        if path=='/api/mtp':\n", '''        if path in ('/api/npu','/api/npu/benchmark','/api/npu/benchmark/cancel'):
            try:
                data=self._read()
                if path=='/api/npu':result=core.NPU_CONTROL.configure(data)
                else:
                    if data:raise ValueError('NPU speed test does not accept custom inputs')
                    result=(core.NPU_CONTROL.start_benchmark() if path=='/api/npu/benchmark'
                            else core.NPU_CONTROL.cancel_benchmark())
                self._reply(202 if path=='/api/npu/benchmark' else 200,result)
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            except RuntimeError as e:self._reply(409,{'error':str(e)})
            except OSError as e:self._reply(500,{'error':'Could not update NPU controls: '+str(e)})
            return
        if path=='/api/mtp':
''', 'Authenticated NPU writes after PIN and CSRF checks')
    auth = auth[:start] + poster + auth[end:]
    html = replace(html, '<div class="panel-card" id="mtp-panel">',
                   (HERE / 'npu_ui.html').read_text() + '\n<div class="panel-card" id="mtp-panel">', 'NPU settings panel')
    js = replace(js, '\nenter();', '\n' + (HERE / 'npu_ui.js').read_text() + '\nenter();', 'NPU controls')
    js = replace(js, "const d=await req('/status');", "const d=await req('/status');updateNpuSummary(d);", 'NPU status refresh')
    js = replace(js, "$('npu-pill').textContent=d.npu_last_error?", "$('npu-pill').textContent=d.npu_enabled===false?'NPU off':d.npu_last_error?", 'NPU status pill')
    js = replace(js, "$('sys-npu').textContent=d.npu_last_error?", "$('sys-npu').textContent=d.npu_enabled===false?'Off':d.npu_last_error?", 'NPU dashboard state')
    css += '\n#npu-benchmark-progress{display:block;width:100%;height:12px;margin:10px 0;accent-color:var(--accent)}\n'
    return sup, auth, js, html, css
