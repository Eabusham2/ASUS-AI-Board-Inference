#!/usr/bin/env python3
"""Idempotent Bonsai v7.1 -> v7.2 upgrade (base image retains all user data/logic).

Edits the source files already present in the v7.1-pin4 Docker image.
Fails the Docker build if an expected source anchor is missing instead of silently
shipping a half-upgraded application.
"""
from __future__ import annotations
import ast
from pathlib import Path
import re
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv)>1 else Path('/app')

PROFILE_ON = {'temperature':1.0,'top_p':0.95,'top_k':20,'min_p':0.0,'presence_penalty':1.0,'repeat_penalty':1.0,'repeat_last_n':64}
PROFILE_OFF = {'temperature':0.7,'top_p':0.80,'top_k':20,'min_p':0.0,'presence_penalty':1.5,'repeat_penalty':1.0,'repeat_last_n':64}


def replace(source, old, new, *, label, count=1):
    seen=source.count(old)
    if seen != count:
        raise ValueError(f'{label}: expected {count} exact occurrence(s), got {seen}. Stopping upgrade before modifying source.')
    return source.replace(old,new,count)


def substitute(source, pattern, replacement, *, label, count=1, flags=0):
    updated, n=re.subn(pattern,replacement,source,count=count,flags=flags)
    if n!=count:
        raise ValueError(f'{label}: expected {count} match(es), got {n}. Stopping upgrade.')
    return updated


jsfile=ROOT/'static'/'app.js';htmlfile=ROOT/'static'/'index.html';supfile=ROOT/'supervisor.py';authfile=ROOT/'authchat.py'
for f in (jsfile,htmlfile,supfile,authfile):
    if not f.is_file():raise FileNotFoundError('Missing Bonsai v7.1 source: '+str(f))
js=jsfile.read_text();html=htmlfile.read_text();sup=supfile.read_text();auth=authfile.read_text()
if 'BONSAI_PRISM_V72' in js or '7.2.1-prism-thinking-http-hotfix' in auth:
    raise ValueError('Patch appears already applied; use the v7.1-pin4 base image, not an upgraded image')

# The preexisting app has a 4096 artificial limit in HTML, JS, and the backend.
js=replace(js,'max_tokens:1024','max_tokens:8192',label='JS default budget')
js=replace(js,'temperature:0.7,top_p:0.9,top_k:40,min_p:0.05,repeat_penalty:1.1',
           'temperature:1.0,top_p:0.95,top_k:20,min_p:0,repeat_penalty:1.0,presence_penalty:1.0,repeat_last_n:64',
           label='PrismML default sampling')
# The v7 UI stored old defaults in localStorage; don't overwrite chat history,
# custom system prompt, prompt cache, PIN or data volumes.
if js.count("const fieldMap={")!=1:raise ValueError("Missing or duplicated fieldMap in v7.1 frontend")
# Preserve existing generated UI controls; add the missing presence/penalty-window fields.
html=replace(html, '<label>Repeat penalty<input id="opt-repeat-penalty"',
             '<label>Presence penalty<input id="opt-presence-penalty" type="number" min="0" max="2" step="0.05" value="1"></label>\n<label>Penalty window<input id="opt-repeat-last-n" type="number" min="1" max="65536" step="1" value="64"></label>\n<label>Repeat penalty<input id="opt-repeat-penalty"',
             label='Settings sampling controls')
# Allow an automatic output choice (-1), 32768 and up to the available context.
# Exact v7 order is min,max,step,value, so transform just the matching input tag.
match=re.search(r'<input\s+id="opt-max-tokens"[^>]*>',html)
if not match:raise ValueError('Output-token input field not found')
old_tag=match.group(0)
for k,v in [('min','-1'),('max','65536'),('step','1'),('value','8192')]:
    if not re.search(r'\b'+k+r'="[^"]*"',old_tag):raise ValueError('Max token input lacks attribute '+k)
new_tag=old_tag
for k,v in [('min','-1'),('max','65536'),('step','1'),('value','8192')]:
    new_tag=re.sub(r'\b'+k+r'="[^"]*"',k+'="'+v+'"',new_tag,count=1)
html=replace(html,old_tag,new_tag,label='Output-token field rewrite')
html=replace(html,'<div class="composer-foot">',
 '''<div class="composer-options"><label class="composer-thinking-label" for="composer-thinking"><input type="checkbox" id="composer-thinking" checked> Thinking</label><span class="composer-thinking-hint">PrismML recommended sampling presets · change when idle</span></div>
<div class="composer-foot">''',label='Chat composer Thinking checkbox')
# Fix any nearby settings copy that still describes the old artificial cap.
html=html.replace('max output tokens (16–4096)','max output tokens (auto or 1–65536)')

# Snapshot and lock Thinking when a request starts. Complete API sampler presets
# are sent with EACH request; they do not rely on older server defaults.
js=replace(js,'busy=true;', 'busy=true;setThinkingLock(true);const __prismRequestSettings=modelOptions();',label='Request-start thinking lock')
js=replace(js,'...modelOptions()', '...__prismRequestSettings',label='Request sampling snapshot')
js=replace(js,'busy=false;controller=null;', 'busy=false;setThinkingLock(false);controller=null;',label='Unlock thinking after response')
# Widen Settings form validation (and validate -1 as the only negative sentinel).
js=replace(js,"['max_tokens',16,4096]", "['max_tokens',-1,65536]",label='JS output validator range')
js=replace(js,"return o}", "if(o.max_tokens!==-1 && !(o.max_tokens>=1 && o.max_tokens<=65536))throw Error('Max tokens must be -1 or 1–65536');return o}",
           label='JS explicit -1 validator')
# Attach a migration and UI wiring BEFORE the existing `enter()` that loads
# saved settings. Changes to Thinking switch the whole sampling profile, while
# the output budget and system prompt are preserved on subsequent toggles.
upgrade_js='''
/* BONSAI_PRISM_V72: PrismML mode presets and synchronous toggles. */
const PRISM_PROFILES={
  on:{temperature:1.0,top_p:0.95,top_k:20,min_p:0.0,presence_penalty:1.0,repeat_penalty:1.0,repeat_last_n:64},
  off:{temperature:0.7,top_p:0.80,top_k:20,min_p:0.0,presence_penalty:1.5,repeat_penalty:1.0,repeat_last_n:64}
};
function setThinkingLock(locked){
  for(const id of ['composer-thinking','opt-thinking']){
    const checkbox=$(id);if(checkbox)checkbox.disabled=!!locked;
  }
}
function persistPrism(){localStorage.setItem('bonsai-v7-options',JSON.stringify(opts))}
function applyPrismProfile(on){
  if(busy)return false;
  const output=Number.isFinite(Number(opts.max_tokens))?Number(opts.max_tokens):8192;
  opts={...opts,...(on?PRISM_PROFILES.on:PRISM_PROFILES.off),thinking:!!on,max_tokens:output};
  populateSettings();persistPrism();return true;
}
const __prismOrigPopulate=populateSettings;
populateSettings=function(){
  if(!localStorage.getItem('bonsai-prism-v72-migrated')){
    // One-time migration to upstream defaults; don't change conversations or PIN.
    const previousPrompt=typeof opts.system_prompt==='string'?opts.system_prompt:'';
    const previousCache=opts.cache_prompt!==false;
    opts={...opts,...PRISM_PROFILES.on,thinking:true,max_tokens:8192,system_prompt:previousPrompt,cache_prompt:previousCache};
    localStorage.setItem('bonsai-prism-v72-migrated','1');persistPrism();
  }
  __prismOrigPopulate();
  $('opt-presence-penalty').value=opts.presence_penalty??1.0;
  $('opt-repeat-last-n').value=opts.repeat_last_n??64;
  $('composer-thinking').checked=!!opts.thinking;
  $('opt-thinking').checked=!!opts.thinking;
  setThinkingLock(busy);
};
const __prismOrigCollect=collectSettings;
collectSettings=function(){
  const o=__prismOrigCollect();
  o.presence_penalty=Number($('opt-presence-penalty').value);
  o.repeat_last_n=Number($('opt-repeat-last-n').value);
  if(!Number.isFinite(o.presence_penalty)||o.presence_penalty<0||o.presence_penalty>2)throw Error('Presence penalty 0–2');
  if(!Number.isInteger(o.repeat_last_n)||o.repeat_last_n<1||o.repeat_last_n>65536)throw Error('Penalty window 1–65536');
  if(o.max_tokens!==-1&&(!Number.isInteger(o.max_tokens)||o.max_tokens<1||o.max_tokens>65536))throw Error('Output tokens: -1 or 1–65536');
  return o;
};
const __prismOrigModelOptions=modelOptions;
modelOptions=function(){
  const o=__prismOrigModelOptions();
  o.presence_penalty=opts.presence_penalty??1.0;
  o.repeat_last_n=opts.repeat_last_n??64;
  o.repeat_penalty=opts.repeat_penalty??1.0;
  o.chat_template_kwargs={enable_thinking:!!opts.thinking};
  // -1 represents automatic/EOS/context bound; no artificial 4096 cap.
  if(Number(opts.max_tokens)===-1)delete o.max_tokens;
  return o;
};
$('composer-thinking').addEventListener('change',e=>applyPrismProfile(e.target.checked));
$('opt-thinking').addEventListener('change',e=>applyPrismProfile(e.target.checked));
'''
js=replace(js,'\nenter();','\n'+upgrade_js+'\nenter();',label='Install thinking UI before app startup')

# python supervisor: backend validates/output range and applies official CLI defaults.
# Preserve 64K context, Q4 KV, MTP and all RAM/NPU safety checks.
sup=replace(sup,"'max_tokens':(16,4096)","'max_tokens':(-1,65536)",label='Python output cap')
sup=substitute(sup,
    r"(?m)^([ \t]*)if isinstance\(value,bool\) or not isinstance\(value,\(int,float\)\) or not low<=value<=high:",
    r"\g<1>if isinstance(value,bool) or not isinstance(value,(int,float)) or not low<=value<=high or (name=='max_tokens' and value==0):",
    label='Backend auto output -1 handling')
sup=replace(sup,"'seed':(-1,2147483647)","'seed':(-1,2147483647),'presence_penalty':(0,2),'repeat_last_n':(1,65536)",label='Backend new profile parameters')
# For automatic output, omit max_tokens rather than send an OpenAI-invalid negative
# value to llama.cpp; the server's -n/--predict default (-1) then applies.
def auto_budget_rewrite(m):
    ind=m.group(1)
    return (ind+"if request.get('max_tokens') == -1:\n"+ind+"    request.pop('max_tokens')\n"+ind+"request['model']='bonsai2-4b'")
sup=substitute(sup, r"(?m)^([ \t]*)request\['model'\]='bonsai2-4b'$", auto_budget_rewrite,
               label='Automatic output normalization')
# Modify only the model_args function, not the other functions or model state.
a=sup.find('def model_args(');b=sup.find('\ndef is_ready(',a)
if a<0 or b<0:raise ValueError('model_args or following is_ready function not found')
part=sup[a:b]
if part.count('    return cmd')!=1:raise ValueError('Expected one model_args return cmd')
part=replace(part,'    return cmd', '''    # Official PrismML 4B thinking defaults. Per-request options override.
    cmd.extend(['--temp','1.0','--top-p','0.95','--top-k','20','--min-p','0',
                '--presence-penalty','1.0','--repeat-penalty','1.0','--repeat-last-n','64'])
    return cmd''',label='Server launch defaults')
sup=sup[:a]+part+sup[b:]

# Preserve PIN authentication; add a dedicated, explicit *unencrypted* high port.
# LAN local initial-setup login remains usable, but remote listener denies unchanged PIN.
auth=replace(auth,"APP_VERSION = '7.1.0-pin4'","APP_VERSION = '7.2.1-prism-thinking-http-hotfix'",label='New app version')
auth=replace(auth,"REMOTE_PORT = int(os.environ.get('BONSAI_REMOTE_PORT','58437'))", '''REMOTE_PORT = int(os.environ.get('BONSAI_REMOTE_PORT','58437'))
REMOTE_HTTP_ENABLE = os.environ.get('BONSAI_REMOTE_HTTP_ENABLE','false').lower() == 'true'
REMOTE_HTTP_PORT = int(os.environ.get('BONSAI_REMOTE_HTTP_INTERNAL_PORT','8082'))''',label='Remote HTTP config')
# v7.1 image variants differ in their public-mode validation error wording.
# Do NOT require a cosmetic string at all. Public-mode MUST remain disabled in
# Compose to retain local HTTP login, with the dedicated high-port listener
# adding its own first-login gate independently of PUBLIC_MODE.
# Insert the gate using the stable login route, not release-specific text.
auth=replace(auth,"if path=='/auth/login':", """if path=='/auth/login':
            if self.server.server_port == REMOTE_HTTP_PORT and STORE.record.get('must_change',True):
                self._reply(403, {'error':'Change the initial PIN from local LAN before remote use'});return""",
             label='High-port setup PIN gate')
# Preserve original public-mode code (error strings vary); the stack explicitly
# configures BONSAI_PUBLIC_MODE=false until the actual router rule is reviewed.
auth=replace(auth,"'remote_port':REMOTE_PORT,", "'remote_port':REMOTE_PORT,'http_enabled':REMOTE_HTTP_ENABLE,'protocol':'http' if REMOTE_HTTP_ENABLE else 'https',",label='Remote endpoint status')
# v7.1 hotfix tags do not all carry identical startup log text; version API
# and the Docker build label are the authoritative proof of the upgraded app.
auth=auth.replace('BONSAI V7.1 PIN4 FULL CHAT HTTPS STARTED',
                  'BONSAI V7.2.1 PRISM THINKING HTTP STARTED')
auth=auth.replace('BONSAI V7 FULL CHAT HTTPS STARTED',
                  'BONSAI V7.2.1 PRISM THINKING HTTP STARTED')
needle='''    try:http_server.serve_forever()'''
auth=replace(auth,needle,'''    if REMOTE_HTTP_ENABLE:
        if not 1024<=REMOTE_HTTP_PORT<=65535 or REMOTE_HTTP_PORT==core.PORT:
            raise SystemExit('Invalid remote HTTP listener port')
        remote_http=ThreadingHTTPServer(('0.0.0.0',REMOTE_HTTP_PORT),Gateway)
        remote_http.daemon_threads=True
        servers.append(remote_http)
        threading.Thread(target=remote_http.serve_forever,daemon=True).start()
        core.log('WARNING: UNENCRYPTED REMOTE HTTP LISTENER ACTIVE on '+str(REMOTE_HTTP_PORT))
    try:http_server.serve_forever()''',label='Dedicated public HTTP listener')

# update Settings help (no modifications to user's app data, volumes, PIN).
html=html.replace('New PIN (4–20 digits)', 'New PIN (4–20 digits)')
html=html.replace('Remote HTTPS on custom port','Remote HTTP on custom port')
html=html.replace('HTTPS listener:', 'HTTP listener:')
html=html.replace('Use HTTPS through the included', 'Use HTTP through the included')
html=html.replace('The generated certificate is self-signed, so browsers will show a certificate warning unless you supply and trust a certificate for your hostname.',
                  'HTTP is unencrypted and exposes PIN, session, prompt and reply traffic. A random port does not provide encryption.')
# Ensure app displays truthful protocol and warning in the Settings view.
js=js.replace('HTTPS on high host port', 'HTTP on high host port')
js=js.replace('HTTPS listener disabled', 'Remote listener disabled')
js=js.replace('Certificate: ${tls.certificate}', 'WARNING: Plaintext login and chat over the network')
html=html.replace('Bonsai v7 · Chat + Metrics + Custom HTTPS Port','Bonsai v7.2 · PrismML Thinking + HTTP')

# Syntax verification before writing any file: old image content stays intact on failure.
for filename,body in [(authfile,auth),(supfile,sup)]:ast.parse(body,filename=str(filename))
for f,body in [(jsfile,js),(htmlfile,html),(supfile,sup),(authfile,auth)]:f.write_text(body)
print('BONSAI V7.2.1 PATCH OK: official PrismML defaults + 32K/auto + live Thinking toggle + dedicated HTTP port')
