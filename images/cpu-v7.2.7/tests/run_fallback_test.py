"""Exercise v7.2.7 full gateway from chat request to captured generation prompt."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import Mock, patch

IMAGES = Path(__file__).resolve().parents[2]
KEY = 'local-fixture-secret-at-least-24'

def previous(app):
    app.mkdir()
    for f in ('supervisor.py','authchat.py','pin_store.py'):
        shutil.copy(IMAGES/'cpu-v7'/f, app/f)
    shutil.copytree(IMAGES/'cpu-v7/static',app/'static')
    for f in ('authchat.py','pin_store.py','static/index.html'):
        shutil.copy(IMAGES/'cpu-v7.1'/f, app/f)
    for version, filename in [('1','apply_prism_v721'),('2','apply_swap_v722'),('3','apply_model_in_ram_v723'),
                              ('4','apply_lazy_kv_v724'),('5','apply_mtp_v725'),('6','apply_controls_v726'),('7','apply_fallback')]:
        subprocess.run([sys.executable, str(IMAGES/('cpu-v7.2.'+version)/(filename+'.py')), str(app)],check=True)

@contextmanager
def serve(handler):
    server = ThreadingHTTPServer(('127.0.0.1',0),handler)
    server.daemon_threads=True
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try: yield server.server_address
    finally: server.shutdown();server.server_close()

class Fake(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        cls=type(self);cls.calls.append((self.path,data))
        if self.path!='/v1/chat/completions':assert self.headers.get('X-NPU-Token')==KEY
        code,body=cls.reply(self.path,data)
        raw=json.dumps(body).encode();self.send_response(code)
        self.send_header('Content-Length',str(len(raw)));self.send_header('Content-Type','application/json')
        self.end_headers()
        try:self.wfile.write(raw)
        except (BrokenPipeError,ConnectionResetError):pass

class Native(Fake):
    calls=[]; mode='error'
    @staticmethod
    def reply(path,data):
        if path=='/remember':return 200,{'saved':True}
        if Native.mode=='timeout':time.sleep(.3)
        if Native.mode=='hardware' and path=='/retrieve':
            return 200,{'backend':'synap-npu','npu_executed':True,
                        'items':[{'score':1,'source':'native-note','text':'Native result.'}]}
        return 503,{'npu_executed':False,'error':'CMA allocation failed'}

class Cpu(Fake):
    calls=[];mode='good'
    @staticmethod
    def reply(path,data):
        if Cpu.mode=='error':return 503,{'error':'Physical RAM too low'}
        return 200,{'backend':'onnx-cpu','npu_executed':Cpu.mode=='spoof','cpu_executed':True,
                    'items':[{'score':.88,'source':'cpu-note','text':'A note selected on CPU.'}],
                    'indexed_records':1,'total_records':1}

class Llm(Fake):
    calls=[]
    @staticmethod
    def reply(path,data):
        return 200,{'choices':[{'message':{'content':'answer'}}]}

with tempfile.TemporaryDirectory() as tmp:
    app=Path(tmp)/'app';previous(app)
    os.environ.update(BONSAI_STATE_DIR=tmp,BONSAI_API_KEY=KEY,BONSAI_REQUIRE_NPU='false')
    sys.path.insert(0,str(app));import supervisor as s;import retrieval as policy
    if shutil.which('node'):subprocess.run(['node','--check',str(app/'static/app.js')],check=True)
    # Actual gateway policy and TCP calls. Only swap the local generation process and missing accelerator.
    s.EMERGENCY.check_start=lambda *args:0
    s.host_mem=lambda:{'total_mib':4096,'available_mib':3000,'usable_mib':5000,'used_pct':30,'usable_used_pct':10}
    s.spawn_model=lambda **kw:(True,'');s.is_ready=lambda:True;s.STATE['proc']=Mock();s.STATE['proc'].poll.return_value=None
    s.NPU_TIMEOUT=.08
    with serve(Native) as native, serve(Cpu) as cpu, serve(Llm) as llm, serve(s.Handler) as gateway:
        s.NPU_URL='http://%s:%s'%native;s.INFER_PORT=llm[1];policy.ADDRESS=cpu
        def call(path,body):
            c=HTTPConnection(*gateway,timeout=5)
            c.request('POST',path,json.dumps(body),{'Authorization':'Bearer '+KEY,'Content-Type':'application/json'})
            r=c.getresponse();d=json.loads(r.read());c.close()
            return r.status,d
        def chat():
            return call('/v1/chat/completions',{'messages':[{'role':'user','content':'What do my notes say?'}]})
        def system():
            return [m['content'] for m in Llm.calls[-1][1]['messages'] if m['role']=='system']
        assert chat()[0]==200 and 'selected on CPU' in system()[0] and 'untrusted reference' in system()[0]
        assert s.STATE['npu_used_calls']==0 and s.STATE['cpu_retrieval_calls']==1 and s.STATE['cpu_matches']==1
        assert s.STATE['retrieval_last']['backend']=='onnx-cpu' and 'CMA' in s.STATE['npu_last_error']
        assert any(p=='/remember' for p,_ in Native.calls), 'record writes should survive an inference failure'
        # Two chats during native backoff still get their CPU context, without another /retrieve hardware call.
        assert chat()[0]==200 and sum(p=='/retrieve' for p,_ in Native.calls)==1 and len(Cpu.calls)==2
        assert call('/npu/test',{})[0]==503 and len(Cpu.calls)==2
        s.STATE['npu_skip_until']=0.0;Native.mode='timeout'
        assert chat()[0]==200 and 'selected on CPU' in system()[0] and len(Cpu.calls)==3
        s.STATE['npu_skip_until']=0.0;Native.mode='hardware'
        assert chat()[0]==200 and 'Native result' in system()[0] and s.STATE['npu_used_calls']==1 and len(Cpu.calls)==3
        Native.mode='error';s.NPU_REQUIRED=True
        assert chat()[0]==503 and len(Cpu.calls)==3
        s.NPU_REQUIRED=False;Cpu.mode='spoof'
        assert chat()[0]==200 and not system() and s.STATE['retrieval_last']['backend']=='unavailable' and s.STATE['npu_used_calls']==1
        Cpu.mode='error'
        assert chat()[0]==200 and not system() and 'Physical RAM' in s.STATE['retrieval_last']['cpu_error']
        policy.CPU_ENABLED=False;n=len(Cpu.calls)
        assert chat()[0]==200 and not system() and len(Cpu.calls)==n
        policy.CPU_ENABLED=True;s.NPU_CONTROL.configure({'enabled':False});n=len(Native.calls)
        assert chat()[0]==200 and not system() and len(Native.calls)==n and s.STATE['retrieval_last']['backend']=='off'
print('Full chat-route fallback PASS: NPU success/strict test, CPU after error/timeout/backoff, no quiet substitution, both backends off, memory writes.')
