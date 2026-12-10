'use strict';
const $=id=>document.getElementById(id);
const DEFAULTS={temperature:0.7,top_p:0.9,top_k:40,min_p:0.05,repeat_penalty:1.1,max_tokens:1024,seed:-1,thinking:true,cache_prompt:true,system_prompt:''};
let opts={...DEFAULTS}, chats=[], current=null, messages=[], screen='chat', busy=false, controller=null;
const thoughtOpen=new Map();
function notify(text){const t=$('toast');t.textContent=text;t.classList.remove('hidden');setTimeout(()=>t.classList.add('hidden'),5200)}
function route(name,replace=false){
 screen=name;for(const [key,id] of Object.entries({chat:'chat-screen',dashboard:'dashboard-screen',settings:'settings-screen'}))$(id).classList.toggle('hidden',key!==name);
 for(const [key,id] of Object.entries({chat:'nav-chat',dashboard:'nav-dashboard',settings:'nav-settings'}))$(id).classList.toggle('active',key===name);
 $('page-title').textContent=name==='chat'?chatTitle():name==='dashboard'?'Dashboard':'Settings';$('sidebar').classList.remove('show');
 const path='/'+name;if(location.pathname!==path){if(replace)history.replaceState({},'',path);else history.pushState({},'',path)}
 if(name==='dashboard')refreshSystem();if(name==='settings')refreshModel();
}
function chatTitle(){return current?(chats.find(x=>x.id===current)?.title||'Chat'):'New chat'}
window.onpopstate=()=>route(['chat','dashboard','settings'].includes(location.pathname.slice(1))?location.pathname.slice(1):'chat',true);
async function req(path,options={}){
 const init={...options,credentials:'same-origin',headers:{'X-Bonsai-Action':'1',...(options.body?{'Content-Type':'application/json'}:{}),...(options.headers||{})}};
 const resp=await fetch(path,init);let data={};try{data=await resp.json()}catch(_){data={error:'HTTP '+resp.status}}
 if(resp.status===401&&path!=='/auth/login'){showLogin();throw Error('Session expired. Please sign in again.')}
 if(!resp.ok)throw Error(data.error||data.reason||`HTTP ${resp.status}`);return data;
}
function showLogin(){$('app').classList.add('hidden');$('pin-change').classList.add('hidden');$('auth').classList.remove('hidden');$('pin').focus()}
function showChange(required=false){$('auth').classList.add('hidden');$('pin-change').classList.remove('hidden');$('app').classList.toggle('hidden',required);$('cancel-pin').classList.toggle('hidden',required);$('old-pin').focus()}
async function enter(afterLogin=false){
 try{const s=await req('/auth/status');if(!s.authenticated){if(afterLogin)throw Error('Session cookie was not accepted. Open Bonsai directly in your browser and make sure cookies are allowed.');showLogin();return}
 $('auth').classList.add('hidden');$('app').classList.remove('hidden');if(s.must_change){showChange(true);return}
 try{opts={...DEFAULTS,...JSON.parse(localStorage.getItem('bonsai-v7-options')||'{}')}}catch(e){opts={...DEFAULTS}}
 populateSettings();await listChats();route(['chat','dashboard','settings'].includes(location.pathname.slice(1))?location.pathname.slice(1):'chat',true);refreshSystem();
 }catch(e){showLogin();if(afterLogin)throw e}
}
let signingIn=false;
$('login-form').onsubmit=async e=>{
 e.preventDefault();if(signingIn)return;
 const button=$('login-form').querySelector('button[type="submit"]');
 signingIn=true;button.disabled=true;$('auth-error').textContent='';
 try{
  await req('/auth/login',{method:'POST',body:JSON.stringify({pin:$('pin').value})});
  await enter(true);
 }catch(err){showLogin();$('auth-error').textContent=err.message}
 finally{$('pin').value='';button.disabled=false;signingIn=false}
};
$('change-form').onsubmit=async e=>{e.preventDefault();$('change-error').textContent='';try{await req('/auth/pin',{method:'POST',body:JSON.stringify({current:$('old-pin').value,new:$('new-pin').value})});$('old-pin').value='';$('new-pin').value='';notify('PIN updated. Sign in again.');showLogin()}catch(err){$('change-error').textContent=err.message}};
$('cancel-pin').onclick=()=>{$('pin-change').classList.add('hidden');$('app').classList.remove('hidden')};
$('logout').onclick=async()=>{if(busy)controller?.abort();try{await req('/auth/logout',{method:'POST'})}catch(e){}current=null;messages=[];showLogin()};
$('settings-change-pin').onclick=()=>showChange(false);
$('nav-chat').onclick=()=>route('chat');$('nav-dashboard').onclick=()=>route('dashboard');$('nav-settings').onclick=()=>route('settings');
$('mobile-menu').onclick=()=>$('sidebar').classList.toggle('show');
async function listChats(){const d=await req('/api/chats');chats=d.chats;paintChats()}
function paintChats(){const nav=$('chat-list');nav.replaceChildren();const q=$('search-chats').value.toLowerCase();for(const x of chats.filter(c=>c.title.toLowerCase().includes(q))){
 const item=document.createElement('div');item.className='history-item'+(current===x.id?' active':'');
 const b=document.createElement('button');b.className='history-open';b.textContent=x.title;b.title=x.title;b.onclick=()=>openChat(x.id);
 const del=document.createElement('button');del.className='history-delete';del.textContent='×';del.title='Delete chat';del.onclick=async()=>{if(!confirm('Delete this conversation permanently?'))return;try{await req('/api/chats/'+x.id,{method:'DELETE'});if(current===x.id){current=null;messages=[];paintMessages()}await listChats()}catch(e){notify(e.message)}};
 item.append(b,del);nav.append(item)
}}
$('search-chats').oninput=paintChats;
async function openChat(id){if(busy){notify('Stop generation before switching chats.');return}try{const chat=await req('/api/chats/'+id);current=id;messages=chat.messages||[];await listChats();route('chat');paintMessages()}catch(e){notify(e.message)}}
$('new-chat').onclick=()=>{if(busy){notify('Stop generation first.');return}current=null;messages=[];paintChats();route('chat');paintMessages()};
$('rename-chat').onclick=async()=>{if(!current){notify('Start a chat first.');return}const next=prompt('Rename conversation:',chatTitle());if(next===null)return;try{await req('/api/chats/'+current+'/rename',{method:'POST',body:JSON.stringify({title:next})});await listChats();$('page-title').textContent=chatTitle()}catch(e){notify(e.message)}};
function saveFile(name,content,mime){const url=URL.createObjectURL(new Blob([content],{type:mime}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),8000)}
$('export-chat').onclick=async()=>{if(!current){notify('No conversation selected.');return}try{const c=await req('/api/chats/'+current);saveFile('bonsai-chat-'+current.slice(0,8)+'.json',JSON.stringify(c,null,2),'application/json')}catch(e){notify(e.message)}};
$('export-all').onclick=async()=>{try{const c=await req('/api/export');saveFile('bonsai-chats-'+new Date().toISOString().slice(0,10)+'.json',JSON.stringify(c,null,2),'application/json')}catch(e){notify(e.message)}};
$('import-chat').onclick=()=>$('import-file').click();
$('import-file').onchange=async e=>{const f=e.target.files[0];if(!f)return;try{if(f.size>225000)throw Error('Import files must be smaller than 225 KB');const d=JSON.parse(await f.text());if(Array.isArray(d.chats)){for(const chat of d.chats)await req('/api/chats/import',{method:'POST',body:JSON.stringify(chat)})}else{const c=await req('/api/chats/import',{method:'POST',body:JSON.stringify(d)});current=c.id;messages=c.messages||[]}await listChats();route('chat');paintMessages();notify('Conversation imported')}catch(e){notify(e.message)}finally{e.target.value=''}};
function parseThought(content,reasoning){let text=String(content||''),think=String(reasoning||'');text=text.replace(/<think>([\s\S]*?)(?:<\/think>|$)/g,(_,v)=>{think+=(think?'\n':'')+v;return ''});return {text:text.replace(/<\/think>/g,''),think}}
function appendInline(el,source){const raw=String(source||'');let at=0;const re=/(\*\*[^*\n]+\*\*|\*[^*\n]+\*|`[^`\n]+`|\[[^\]\n]+\]\(https?:\/\/[^)\s]+\))/g;let m;
 while((m=re.exec(raw))){if(m.index>at)el.append(document.createTextNode(raw.slice(at,m.index)));const t=m[0];let n;
 if(t.startsWith('**')){n=document.createElement('strong');n.textContent=t.slice(2,-2)}else if(t.startsWith('*')){n=document.createElement('em');n.textContent=t.slice(1,-1)}else if(t.startsWith('`')){n=document.createElement('code');n.textContent=t.slice(1,-1)}else{const found=t.match(/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/);n=document.createElement('a');n.textContent=found[1];n.href=found[2];n.target='_blank';n.rel='noopener noreferrer'}el.append(n);at=re.lastIndex}
 if(at<raw.length)el.append(document.createTextNode(raw.slice(at)))
}
function renderMarkdown(el,src){el.replaceChildren();const segments=String(src||'').split(/(```[\s\S]*?```)/g);for(const segment of segments){if(!segment)continue;
 if(segment.startsWith('```')){const [first,...lines]=segment.slice(3,-3).split('\n');const wrap=document.createElement('div');wrap.className='code-block';const heading=document.createElement('div');heading.className='code-head';heading.textContent=first.trim()||'Code';const b=document.createElement('button');b.textContent='Copy';b.onclick=()=>navigator.clipboard.writeText(lines.join('\n')).then(()=>notify('Code copied')).catch(()=>notify('Could not copy code'));heading.append(b);const pre=document.createElement('pre'),code=document.createElement('code');code.textContent=lines.join('\n');pre.append(code);wrap.append(heading,pre);el.append(wrap);continue}
 let list=null;for(const line of segment.split('\n')){if(!line.trim()){list=null;continue}const li=line.match(/^\s*[-*] (.+)$/);if(li){if(!list){list=document.createElement('ul');el.append(list)}const item=document.createElement('li');appendInline(item,li[1]);list.append(item);continue}list=null;const head=line.match(/^(#{1,3})\s+(.+)$/);const node=document.createElement(head?'h'+head[1].length:'p');appendInline(node,head?head[2]:line);el.append(node)}
}}
function messageMetric(m){const meta=m.meta||{};const generated=meta.completion_tokens;const tps=meta.tps;const parts=[];
 if(generated!==undefined)parts.push((meta.tokens_estimated?'≈':'')+generated+' tokens');
 if(tps!==undefined)parts.push((meta.tps_estimated?'≈':'')+Number(tps).toFixed(1)+' tok/s');
 if(meta.prompt_tokens!==undefined)parts.push(meta.prompt_tokens+' prompt');
 if(meta.duration_s!==undefined)parts.push(Number(meta.duration_s).toFixed(1)+'s');if(meta.time_to_first_s!==undefined)parts.push('TTFT '+Number(meta.time_to_first_s).toFixed(1)+'s');
 if(meta.stopped)parts.push('stopped');return parts.join(' · ')
}
function mkBubble(msg){const a=document.createElement('article');a.className='bubble '+msg.role;
 const av=document.createElement('div');av.className='avatar';av.textContent=msg.role==='assistant'?'✺':'You';
 const body=document.createElement('div');body.className='bubble-body';const head=document.createElement('div');head.className='bubble-head';head.textContent=msg.role==='assistant'?'Bonsai 4B':'You';body.append(head);
 const parsed=parseThought(msg.content,msg.reasoning);if(parsed.think){const details=document.createElement('details');details.className='thought';details.open=(!!msg.generating&&!msg.thinkingDone)||(thoughtOpen.get(msg.id)===true);const summary=document.createElement('summary');summary.textContent=msg.generating&&!msg.thinkingDone?'Thinking…':'Thinking (expand)';const pre=document.createElement('pre');pre.textContent=parsed.think;details.append(summary,pre);details.addEventListener('toggle',()=>{if(!msg.generating)thoughtOpen.set(msg.id,details.open)});body.append(details)}
 const txt=document.createElement('div');txt.className='body-text';renderMarkdown(txt,parsed.text||(msg.generating?'Generating…':''));body.append(txt);
 const actions=document.createElement('div');actions.className='msg-actions';const copy=document.createElement('button');copy.textContent='Copy';copy.onclick=()=>navigator.clipboard.writeText(parsed.text).then(()=>notify('Copied')).catch(()=>notify('Copy not available'));actions.append(copy);
 if(msg.role==='user'&&!busy){const edit=document.createElement('button');edit.textContent='Edit';edit.onclick=async()=>{const next=prompt('Edit message and regenerate from this point:',msg.content);if(next===null||!next.trim())return;try{const c=await req('/api/chats/'+current+'/messages/'+msg.id+'/edit',{method:'POST',body:JSON.stringify({content:next})});messages=c.messages;paintMessages();await sendLastUser()}catch(e){notify(e.message)}};actions.append(edit)}
 if(msg.role==='assistant'&&!busy&&msg===messages[messages.length-1]){const regen=document.createElement('button');regen.textContent='Regenerate';regen.onclick=async()=>{try{const c=await req('/api/chats/'+current+'/regenerate',{method:'POST'});messages=c.messages;paintMessages();await sendLastUser()}catch(e){notify(e.message)}};actions.append(regen)}
 const stats=document.createElement('span');stats.className='msg-metrics';stats.textContent=messageMetric(msg);actions.append(stats);body.append(actions);a.append(av,body);return a
}
function paintMessages(){const view=$('chat-view'),nearEnd=view.scrollHeight-view.scrollTop-view.clientHeight<180;
 const list=$('messages');list.replaceChildren();$('empty').classList.toggle('hidden',messages.length>0);
 for(const m of messages)list.append(mkBubble(m));$('page-title').textContent=chatTitle();if(nearEnd)view.scrollTop=view.scrollHeight}
function refreshLiveMetrics(m,start,first){const chars=(m.content||'').length+(m.reasoning||'').length;
 const estimated=Math.ceil(chars/4),sec=Math.max(.1,(performance.now()-(first||start))/1000);
 m.meta={...(m.meta||{}),completion_tokens:estimated,tps:Math.round(estimated/sec*10)/10,duration_s:Math.round((performance.now()-start)/100)/10,estimated:true,tokens_estimated:true,tps_estimated:true};
}
let pendingStart=0;
function modelOptions(){return {temperature:+opts.temperature,top_p:+opts.top_p,top_k:+opts.top_k,min_p:+opts.min_p,repeat_penalty:+opts.repeat_penalty,max_tokens:+opts.max_tokens,seed:+opts.seed,cache_prompt:!!opts.cache_prompt,chat_template_kwargs:{enable_thinking:!!opts.thinking}}}
function buildHistory(){let parts=messages.filter(m=>m.role==='user'||m.role==='assistant').filter(m=>!m.generating).slice(-80).map(m=>({role:m.role,content:m.content}));if(opts.system_prompt.trim())parts.unshift({role:'system',content:opts.system_prompt.trim()});
 // Keep within the API request size: actual context accounting occurs in llama.cpp.
 let count=0;const out=[];for(let i=parts.length-1;i>=0;i--){count+=parts[i].content.length;if(count>130000&&out.length)break;out.unshift(parts[i])}return out}
async function sendLastUser(){if(busy)return;const last=messages[messages.length-1];if(!last||last.role!=='user')return;await generate()}
async function generate(){if(busy||!current)return;busy=true;$('send').disabled=true;$('message-input').disabled=true;$('stop-generation').classList.remove('hidden');$('send').textContent='Generating…';$('chat-hint').textContent='Streaming · stop any time';controller=new AbortController();
 const draft={id:'draft-'+Date.now(),role:'assistant',content:'',reasoning:'',generating:true,meta:{}};messages.push(draft);paintMessages();const start=performance.now();let first=0,exact=null,got=false,stopped=false;
 try{
 const reqbody={model:'bonsai2-4b',messages:buildHistory(),stream:true,stream_options:{include_usage:true},...modelOptions()};
 const response=await fetch('/v1/chat/completions',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Bonsai-Action':'1'},body:JSON.stringify(reqbody),signal:controller.signal});
 if(!response.ok){const err=await response.json().catch(()=>({error:'HTTP '+response.status}));throw Error(err.error||err.reason||'Model inference failed')}
 const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='';let lastPaint=0;
 function consume(data){if(!data||data==='[DONE]')return;let x;try{x=JSON.parse(data)}catch(e){return}
 if(x.error)throw Error(x.error.message||x.error);
 if(x.usage||x.timings)exact={...exact,...x.usage, timings:x.timings||exact?.timings};
 for(const choice of x.choices||[]){const d=choice.delta||choice.message||{};
 let content=typeof d.content==='string'?d.content:Array.isArray(d.content)?d.content.filter(v=>v&&v.type==='text').map(v=>v.text||'').join(''):'';
 let thought=d.reasoning_content||d.reasoning||'';
 if(content||thought){if(!first)first=performance.now();got=true}
 draft.content+=content;draft.reasoning+=thought;if((content && draft.reasoning) || draft.content.includes('</think>'))draft.thinkingDone=true;
 }
 }
 while(true){const {value,done}=await reader.read();if(done)break;buffer+=decoder.decode(value,{stream:true}).replace(/\r\n/g,'\n');let end;
 while((end=buffer.indexOf('\n\n'))>=0){const event=buffer.slice(0,end);buffer=buffer.slice(end+2);const data=event.split('\n').filter(v=>v.startsWith('data:')).map(v=>v.slice(5).trim()).join('\n');consume(data)}
 if(performance.now()-lastPaint>150){refreshLiveMetrics(draft,start,first);paintMessages();lastPaint=performance.now()}
 }
 if(buffer.trim()){const data=buffer.split('\n').filter(v=>v.startsWith('data:')).map(v=>v.slice(5).trim()).join('\n');consume(data)}
 if(!got)throw Error('The model did not emit tokens. Inspect Portainer logs and AI Board RAM.');
 }catch(err){if(err.name==='AbortError'){stopped=true;notify('Generation stopped')}else{notify(err.message);if(!got){messages=messages.filter(m=>m!==draft);paintMessages();return}}}
 finally{
 if(messages.includes(draft)){
 draft.generating=false;const elapsed=(performance.now()-start)/1000;
 const count=exact?.completion_tokens ?? exact?.timings?.predicted_n;
 const speed=exact?.timings?.predicted_per_second;
 const prompt=exact?.prompt_tokens;
 if(Number.isFinite(count))draft.meta.completion_tokens=count;
 else draft.meta.completion_tokens=Math.ceil((draft.content.length+draft.reasoning.length)/4);
 if(Number.isFinite(speed))draft.meta.tps=Math.round(speed*10)/10;
 else draft.meta.tps=Math.round(draft.meta.completion_tokens/Math.max(.1,(performance.now()-(first||start))/1000)*10)/10;
 draft.meta.tokens_estimated=!Number.isFinite(count);
 draft.meta.tps_estimated=!Number.isFinite(speed);
 if(Number.isFinite(prompt))draft.meta.prompt_tokens=prompt;
 draft.meta.duration_s=Math.round(elapsed*10)/10;draft.meta.time_to_first_s=Math.round(((first||performance.now())-start)/100)/10;
 draft.meta.estimated=!Number.isFinite(count)||!Number.isFinite(speed);
 draft.meta.stopped=stopped;
 // Persist partial responses only if something was generated.
 if(draft.content.trim()||draft.reasoning.trim()){
 try{const d=await req('/api/chats/'+current+'/messages',{method:'POST',body:JSON.stringify({role:'assistant',content:draft.content,reasoning:draft.reasoning,meta:draft.meta})});draft.id=d.message_id}catch(err){notify('Response not saved: '+err.message)}
 }else messages=messages.filter(m=>m!==draft);
 thoughtOpen.delete(draft.id); // Finished thinking is collapsed by default.
 }
 busy=false;controller=null;$('send').disabled=false;$('message-input').disabled=false;$('stop-generation').classList.add('hidden');$('send').textContent='Send ↑';$('chat-hint').textContent='Enter to send · Shift+Enter for newline';paintMessages();listChats().catch(()=>{});$('message-input').focus();
 }
}
$('chat-form').onsubmit=async e=>{e.preventDefault();if(busy)return;const text=$('message-input').value.trim();if(!text)return;
 try{if(!current){const chat=await req('/api/chats/new',{method:'POST'});current=chat.id}const result=await req('/api/chats/'+current+'/messages',{method:'POST',body:JSON.stringify({role:'user',content:text})});messages.push({id:result.message_id,role:'user',content:text,reasoning:'',meta:{}});$('message-input').value='';await listChats();paintMessages();await generate()}catch(err){notify(err.message)}};
$('stop-generation').onclick=()=>controller?.abort();
$('message-input').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('chat-form').requestSubmit()}};
for(const b of document.querySelectorAll('.suggestion'))b.onclick=()=>{$('message-input').value=b.dataset.prompt;$('message-input').focus()};
async function refreshSystem(){try{const d=await req('/status');$('model-pill').textContent=d.running?'● Model loaded':d.starting?'◌ Starting':'◌ Model unloaded';$('ram-pill').textContent='RAM '+d.host_memory.used_pct+'%';$('npu-pill').textContent=d.npu_last_error?'NPU error':d.npu_used_requests?'NPU active':'NPU untested';$('sys-model').textContent=d.running?'Running':d.starting?'Starting':'Unloaded';$('sys-free').textContent=d.host_memory.available_mib+' MiB';$('sys-used').textContent=d.host_memory.used_pct+'%';$('sys-npu').textContent=d.npu_last_error?'Error':d.npu_used_requests?'Executed '+d.npu_used_requests:'Untested';$('sys-detail').textContent=`64K context target · Q4 KV cache · MTP · Min free RAM ${d.min_start_available_mib} MiB · Last stop ${d.last_stop_reason||'none'}`;$('diagnostics').textContent=d.npu_last_error||d.last_error||'Supervisor healthy; model may remain unloaded due to RAM.';const list=$('top25');list.replaceChildren();for(const item of d.top25_by_rss){const tr=document.createElement('tr');for(const value of [item.pid,item.name,item.rss_mib,item.ram_pct]){const td=document.createElement('td');td.textContent=value;tr.append(td)}list.append(tr)}}catch(e){$('diagnostics').textContent=e.message}}
for(const [id,path] of [['start-model','/control/start'],['stop-model','/control/stop'],['test-npu','/npu/test']])$(id).onclick=async()=>{try{const d=await req(path,{method:'POST'});$('diagnostics').textContent=JSON.stringify(d,null,2)}catch(e){$('diagnostics').textContent=e.message}refreshSystem()};
$('refresh-system').onclick=refreshSystem;
$('save-note').onclick=async()=>{const text=$('note-text').value.trim();if(!text)return;try{const d=await req('/knowledge/add',{method:'POST',body:JSON.stringify({text})});$('diagnostics').textContent=JSON.stringify(d,null,2);$('note-text').value=''}catch(e){notify(e.message)}};
const fieldMap={temperature:'opt-temperature',top_p:'opt-top-p',top_k:'opt-top-k',min_p:'opt-min-p',repeat_penalty:'opt-repeat-penalty',max_tokens:'opt-max-tokens',seed:'opt-seed',thinking:'opt-thinking',cache_prompt:'opt-cache'};
function populateSettings(){for(const [key,id] of Object.entries(fieldMap)){const el=$(id);if(el.type==='checkbox')el.checked=!!opts[key];else el.value=opts[key]}$('system-prompt').value=opts.system_prompt}
function collectSettings(){const o={...DEFAULTS};for(const [key,id] of Object.entries(fieldMap)){const el=$(id);o[key]=el.type==='checkbox'?el.checked:Number(el.value)}o.system_prompt=$('system-prompt').value.slice(0,12000);
 for(const [k,min,max] of [['temperature',0,2],['top_p',0,1],['top_k',1,200],['min_p',0,1],['repeat_penalty',1,2],['max_tokens',16,4096],['seed',-1,2147483647]]){if(!Number.isFinite(o[k])||o[k]<min||o[k]>max)throw Error('Invalid value for '+k)}return o}
$('save-options').onclick=()=>{try{opts=collectSettings();localStorage.setItem('bonsai-v7-options',JSON.stringify(opts));notify('Generation settings saved')}catch(e){notify(e.message)}};
$('reset-options').onclick=()=>{opts={...DEFAULTS};populateSettings();localStorage.setItem('bonsai-v7-options',JSON.stringify(opts));notify('Defaults restored')};
async function refreshModel(){try{const m=await req('/api/model');$('model-info').textContent=`${m.name} · ${m.generation_backend} · ${m.kv_type} · ${m.speculation} · ${m.context_target.toLocaleString()} context target`;
 const tls=await req('/api/tls');$('remote-port').textContent=tls.remote_port;$('remote-info').textContent=tls.enabled?`HTTPS on high host port ${tls.remote_port}. Certificate: ${tls.certificate}`:'HTTPS listener disabled';}
 catch(e){$('remote-info').textContent='Status unavailable: '+e.message}}
setInterval(()=>{if(!$('app').classList.contains('hidden')&&document.visibilityState==='visible')refreshSystem()},15000);
enter();
