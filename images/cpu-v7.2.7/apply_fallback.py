"""Add optional CPU retrieval to the verified v7.2.6 gateway. Abort on divergent sources."""
from pathlib import Path
import ast
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('/app')
HERE = Path(__file__).resolve().parent

def replace(s, a, b):
    if s.count(a) != 1:
        raise ValueError('Expected exactly one v7.2.6 anchor: ' + repr(a[:95]))
    return s.replace(a, b, 1)

sup = (ROOT/'supervisor.py').read_text()
auth = (ROOT/'authchat.py').read_text()
html = (ROOT/'static/index.html').read_text()
js = (ROOT/'static/app.js').read_text()
auth = replace(auth, "APP_VERSION = '7.2.6-speed-controls'", "APP_VERSION = '7.2.7-cpu-retrieval'")
auth = replace(auth, 'BONSAI V7.2.6 STARTED', 'BONSAI V7.2.7 STARTED')
auth = replace(auth, "'emergency_stop','npu_controls']", "'emergency_stop','npu_controls','cpu_retrieval_fallback']")
auth = replace(auth, "'npu_backend':'SyNAP MiniLM retrieval (hardware not yet verified)'",
               "'npu_backend':'SyNAP MiniLM (see NPU test)', 'retrieval_backend':core.STATE.get('retrieval_last',{}).get('backend','untested')")
sup = replace(sup, 'from npu_settings import NPUControl', 'from npu_settings import NPUControl\nimport retrieval as retrieval_policy')
start = sup.index('            if NPU_CONTROL.enabled:\n                try:\n                    if npu_skipping():')
end = sup.index("            data=json.dumps(request).encode('utf-8')\n            ok, reason = spawn_model", start)
sup = sup[:start] + """            try:
                recall = retrieval_policy.select(sys.modules[__name__], question, request_generation)
            except RuntimeError as exc:
                self.json_out(503, {'error':str(exc)});return
            if recall:
                request = add_retrieval_context(request, recall)
""" + sup[end:]
sup = replace(sup, "'CPU generation + SyNAP NPU retrieval'", "'CPU generation; NPU-first retrieval with optional CPU fallback'")
sup = replace(sup, "'npu_required': NPU_REQUIRED,",
              "'retrieval_last':dict(STATE.get('retrieval_last',{})), 'cpu_retrieval_requests':STATE.get('cpu_retrieval_calls',0),\n"
              "                'cpu_retrieval_matches':STATE.get('cpu_matches',0), 'cpu_fallback_enabled':retrieval_policy.CPU_ENABLED,\n"
              "                'npu_required': NPU_REQUIRED,")
sup = replace(sup, "            STATE['npu_last_error']=''\n        return result",
              "            if result.get('npu_executed') is True:\n                STATE['npu_last_error']=''\n        return result")
sup = replace(sup, "            STATE['npu_last']={k:v for k,v in result.items() if k not in ('vector','items')}",
              "            if path in ('/embed','/retrieve'):\n                STATE['npu_last']={k:v for k,v in result.items() if k not in ('vector','items')}")
sup = replace(sup, 'Give retrieved text to Bonsai only if actual NPU inference succeeded.',
              'Add local references only after the selected embedding backend returned matches.')
sup = replace(sup, 'local memory excerpts selected using an NPU-accelerated ', 'local memory excerpts selected using a local ')
sup = replace(sup, "    with LOCK: STATE['rag_matches']+=len(extras)",
              "    counter='rag_matches' if retrieve.get('backend')=='synap-npu' else 'cpu_matches'\n"
              "    with LOCK: STATE[counter]=STATE.get(counter,0)+len(extras)")
sup = replace(sup, "                        if not npu_skipping():\n                            npu_request('/remember'",
              "                        if NPU_CONTROL.enabled and (not npu_skipping() or retrieval_policy.CPU_ENABLED):\n                            npu_request('/remember'")
js = replace(js, "?'NPU off':d.npu_last_error?", "?'Retrieval off':d.retrieval_last?.backend==='onnx-cpu'?'CPU fallback':d.npu_last_error?")
js = replace(js, "?'Off':d.npu_last_error?", "?'Off':d.retrieval_last?.backend==='onnx-cpu'?'CPU fallback ('+(d.retrieval_last.indexed_records??0)+'/'+(d.retrieval_last.total_records??0)+' indexed)':d.retrieval_last?.backend==='none'?'No notes':d.npu_last_error?")
js = replace(js, "$('diagnostics').textContent=d.npu_last_error||d.last_error||",
             "$('diagnostics').textContent=[d.npu_last_error&&('NPU: '+d.npu_last_error),d.retrieval_last?.cpu_error&&('CPU: '+d.retrieval_last.cpu_error),d.last_error].filter(Boolean).join(' · ')||")
html = replace(html, 'Only a successful SyNAP inference counts as NPU retrieval.',
               'Notes are searched locally. If SyNAP fails, optional mode uses CPU MiniLM; CPU results never count as NPU tests.')
html = replace(html, 'NPU retrieval<strong id="sys-npu">', 'Note retrieval<strong id="sys-npu">')
html = replace(html, 'NPU retrieves context, CPU generates text', 'NPU-first local retrieval, CPU text generation')
html = replace(html, 'Use NPU retrieval for chats', 'Use local retrieval for chats (NPU preferred)')
html = replace(html, "Off stops this app's NPU requests, including automatic memory retrieval and storage.",
               'Off disables automatic retrieval and storage, including the CPU fallback.')
for name, data in {'supervisor.py':sup,'authchat.py':auth,'retrieval.py':(HERE/'retrieval.py').read_text(),
                   'static/index.html':html,'static/app.js':js}.items():
    if name.endswith('.py'):
        ast.parse(data, filename=name)
for name,data in [('supervisor.py',sup),('authchat.py',auth),('retrieval.py',(HERE/'retrieval.py').read_text()),
                  ('static/index.html',html),('static/app.js',js)]:
    (ROOT/name).write_text(data)
