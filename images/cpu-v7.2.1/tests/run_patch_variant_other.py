from pathlib import Path
import os, subprocess, sys, tempfile
SCRIPT=Path(__file__).resolve().parents[1]/'apply_prism_v721.py'
with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp); (root/'static').mkdir()
 (root/'static/app.js').write_text('''
const $=id=>document.getElementById(id);
const DEFAULTS={temperature:0.7,top_p:0.9,top_k:40,min_p:0.05,repeat_penalty:1.1,max_tokens:1024,seed:-1,thinking:true,cache_prompt:true,system_prompt:''};
let opts={...DEFAULTS};let busy=false;let controller=null;
const fieldMap={temperature:'opt-temperature',top_p:'opt-top-p',top_k:'opt-top-k',min_p:'opt-min-p',repeat_penalty:'opt-repeat-penalty',max_tokens:'opt-max-tokens',seed:'opt-seed',thinking:'opt-thinking',cache_prompt:'opt-cache'};
function modelOptions(){return {temperature:+opts.temperature,top_p:+opts.top_p,top_k:+opts.top_k,min_p:+opts.min_p,repeat_penalty:+opts.repeat_penalty,max_tokens:+opts.max_tokens,seed:+opts.seed,chat_template_kwargs:{enable_thinking:!!opts.thinking}}}
function populateSettings(){for(const [key,id] of Object.entries(fieldMap)){const el=$(id);if(el.type==='checkbox')el.checked=!!opts[key];else el.value=opts[key]}$('system-prompt').value=opts.system_prompt}
function collectSettings(){const o={...DEFAULTS};for(const [key,id] of Object.entries(fieldMap)){const el=$(id);o[key]=el.type==='checkbox'?el.checked:Number(el.value)}for(const [k,min,max] of [['temperature',0,2],['top_p',0,1],['top_k',1,200],['min_p',0,1],['repeat_penalty',1,2],['max_tokens',16,4096],['seed',-1,2147483647]]){if(!Number.isFinite(o[k])||o[k]<min||o[k]>max)throw Error('Invalid '+k)}return o}
async function generate(){if(busy)return;busy=true;const reqbody={model:'bonsai2-4b',...modelOptions()};try{console.log(reqbody)}finally{busy=false;controller=null;}}
function enter(){populateSettings()}
enter();
''')
 (root/'static/index.html').write_text('''<form id="chat-form"><textarea></textarea><div class="composer-foot"></div></form>
<label>Repeat penalty<input id="opt-repeat-penalty" type="number" min="1" max="2" step="0.05" value="1.1"></label>
<label>Max output tokens<input id="opt-max-tokens" type="number" min="16" max="4096" step="16" value="1024"></label>
<label><input id="opt-thinking" type="checkbox" checked>Thinking</label>
''')
 (root/'supervisor.py').write_text('''
def model_args(binary):
    cmd=[binary,'--host','127.0.0.1']
    return cmd

def is_ready():
    return True

def parse_request(request):
    bounds={'max_tokens':(16,4096),'temperature':(0,2),'top_p':(0,1),'top_k':(1,200),'min_p':(0,1),'repeat_penalty':(1,2),'seed':(-1,2147483647)}
    for name,(low,high) in bounds.items():
        if name not in request:continue
        value=request[name]
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not low<=value<=high:
            raise ValueError('Invalid generation option '+name)
    request['model']='bonsai2-4b'
''')
 (root/'authchat.py').write_text('''
import os,ssl,threading
APP_VERSION = '7.1.0-pin4'
REMOTE_PORT = int(os.environ.get('BONSAI_REMOTE_PORT','58437'))
PUBLIC_MODE = False
COOKIE_SECURE = False
class ThreadingHTTPServer:
    def __init__(self,*args):self.daemon_threads=True
    def serve_forever(self):pass
class Gateway:
    def __init__(self,port):
        self.server=type('S', (), {'server_port':port})()
        self.denied=[]
    def _reply(self,*args): self.denied.append(args)
    def do_POST(self):
        path='/auth/login'
        if path=='/auth/login':
            return None
class State:
    record={'must_change':False,'pin_length':4}
STORE=State()
class Server:
    server_port=8080
class Login:
    server=Server()
    connection=None
    def _reply(self,*args):pass
    def action(self):
        if (PUBLIC_MODE or isinstance(self.connection,ssl.SSLSocket)) and (
                        STORE.record['must_change'] or STORE.record.get('pin_length',0)<4):
            self._reply(403,{'error':'Change the initial PIN on your local LAN to a unique PIN of at least 12 digits before remote login'});return

def report():
    d={'remote_port':REMOTE_PORT,}
    return d

def main():
    if PUBLIC_MODE and not COOKIE_SECURE:
        raise SystemExit('Public mode requires BONSAI_COOKIE_SECURE=true and an HTTPS reverse proxy')
    print('BONSAI V7.1 PIN4 FULL CHAT HTTPS STARTED')
    servers=[]
    http_server=ThreadingHTTPServer(('0.0.0.0',8080),Gateway)
    servers.append(http_server)
    try:http_server.serve_forever()
    finally:pass
''')
 p=subprocess.run([sys.executable,str(SCRIPT),str(root)],capture_output=True,text=True)
 print(p.stdout,p.stderr)
 assert p.returncode==0,p.stderr
 from importlib.util import spec_from_file_location,module_from_spec
 spec=spec_from_file_location('new_sup',root/'supervisor.py');m=module_from_spec(spec);spec.loader.exec_module(m)
 assert '--presence-penalty' in m.model_args('llama-server')
 auth_spec=spec_from_file_location('new_auth',root/'authchat.py')
 a=module_from_spec(auth_spec); auth_spec.loader.exec_module(a)
 a.STORE.record['must_change']=True
 probe_remote=a.Gateway(8082);probe_remote.do_POST()
 assert probe_remote.denied and probe_remote.denied[0][0]==403, probe_remote.denied
 probe_local=a.Gateway(8080);probe_local.do_POST()
 assert not probe_local.denied, probe_local.denied
 m.parse_request({'max_tokens':32768,'presence_penalty':1.5,'repeat_last_n':64})
 m.parse_request({'max_tokens':-1})
 try:m.parse_request({'max_tokens':0});assert False
 except ValueError:pass
 try:m.parse_request({'max_tokens':65537});assert False
 except ValueError:pass
 import shutil
 if shutil.which('node'):
  n=subprocess.run(['node','--check',str(root/'static/app.js')],capture_output=True,text=True)
  assert n.returncode==0,n.stderr
 # Test mode and output behavior with a fake browser DOM.
 script=r"""
const fs=require('fs'),vm=require('vm');
const controls=new Map();
const el=id=>{
 if(!controls.has(id))controls.set(id,{id,value:0,checked:false,disabled:false,type:id.includes('thinking')||id==='opt-cache'?'checkbox':'number',addEventListener(name,fn){this['on'+name]=fn}});
 return controls.get(id);
};
const memory=new Map();
const context={document:{getElementById:el},localStorage:{getItem(k){return memory.get(k)||null},setItem(k,v){memory.set(k,v)}},console};vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),context);
let state=vm.runInContext('opts',context);
if(state.max_tokens!==8192||state.temperature!==1||state.presence_penalty!==1||state.repeat_last_n!==64||!state.thinking)throw Error('Thinking defaults incorrect '+JSON.stringify(state));
el('composer-thinking').checked=false;el('composer-thinking').onchange({target:el('composer-thinking')});
state=vm.runInContext('opts',context);
if(state.thinking||state.temperature!==.7||state.top_p!==.8||state.presence_penalty!==1.5)throw Error('OFF toggle not applied');
vm.runInContext('opts.max_tokens=32768',context);
el('composer-thinking').checked=true;el('composer-thinking').onchange({target:el('composer-thinking')});
state=vm.runInContext('opts',context);
if(state.max_tokens!==32768||state.top_p!==.95||!state.thinking)throw Error('ON toggle changed output budget');
vm.runInContext('opts.max_tokens=-1',context);
const req=vm.runInContext('modelOptions()',context);
if(('max_tokens' in req)||req.chat_template_kwargs.enable_thinking!==true||req.repeat_last_n!==64)throw Error('Auto output request failed');
vm.runInContext('busy=true;setThinkingLock(true);',context);
if(!el('composer-thinking').disabled||!el('opt-thinking').disabled)throw Error('Checkbox did not lock');
if(vm.runInContext('applyPrismProfile(false)',context)!==false)throw Error('Allowed mode switch while generating');
vm.runInContext('busy=false;setThinkingLock(false)',context);
if(el('composer-thinking').disabled||el('opt-thinking').disabled)throw Error('Checkbox did not unlock');
console.log('PASS: Prism mode toggling / snapshots / disabled while generating / 32K / auto (-1)');
"""
 (root/'state_test.cjs').write_text(script)
 st=subprocess.run(['node',str(root/'state_test.cjs'),str(root/'static/app.js')],capture_output=True,text=True)
 print(st.stdout,st.stderr)
 assert st.returncode==0,st.stderr
 # Ensure changed public login mode cannot disable the LAN setup port.
 newauth=(root/'authchat.py').read_text()
 assert "if self.server.server_port == REMOTE_HTTP_PORT and STORE.record.get('must_change',True)" in newauth
 assert 'Public mode requires BONSAI_COOKIE_SECURE=true and an HTTPS reverse proxy' in newauth
 assert "7.2.1-prism-thinking-http-hotfix" in newauth
 print('PASS: fixture patch, Python bounds, Node JS syntax')
