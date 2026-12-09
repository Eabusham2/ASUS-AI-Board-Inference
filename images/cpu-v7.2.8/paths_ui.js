/* Saved path preferences, live routing evidence, and board-native reference tests. */
const NPU_PATH_IDS=['prefill','unpack','scale','sign','activation','kv','sampling'];
const NPU_PATH_LABELS={prefill:'Prefill matrix operations',unpack:'PQ2 weight unpacking',scale:'Scale-factor broadcast',sign:'Vector sign flips',activation:'Nonlinear activations',kv:'Q4 KV-cache row updates',sampling:'Token selection',unpack_scale:'Fused PQ2 unpack + scale'};
let npuPathsState=null,npuPathsLoaded=false,npuPathsDirty=false,npuPathsAction='',npuPathsFailure='',npuPathsUncertain=false,npuPathsEpoch=0,npuPathsRead=null,npuPathsReadAbort=null,npuPathsTimer=null,npuPathsNeedFull=false,npuPathsChatLocked=false;

function npuPathsIsActive(){return npuPathsAction==='start'||npuPathsUncertain||npuPathsState?.test?.running===true}
function npuPathsAppVisible(){return !$('app').classList.contains('hidden')}
function npuPathsOtherTest(){return (typeof benchmarkIsActive==='function'&&benchmarkIsActive())||(typeof npuIsActive==='function'&&npuIsActive())}
function npuPathsOtherBusy(){return busy||npuPathsOtherTest()||!!npuPathsState?.busy||!!mtpState?.starting||Number(mtpState?.active_requests||0)>0||mtpSaving}
function npuPathsNumber(value){return typeof value==='number'&&Number.isFinite(value)?value:null}
function npuPathsMilliseconds(value){const n=npuPathsNumber(value);return n===null?'Not reported':n.toLocaleString(undefined,{maximumFractionDigits:3})}
function npuPathsCount(value){const n=npuPathsNumber(value);return n===null?'not reported':Math.max(0,Math.floor(n)).toLocaleString()}
function npuPathsTime(value){const n=npuPathsNumber(value);if(n===null)return '—';const seconds=Math.max(0,Math.floor(n));return Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0')}

function populateNpuPaths(settings){for(const id of NPU_PATH_IDS)$('npu-path-'+id).checked=settings[id]===true}
function validNpuPathsSettings(settings){return !!settings&&NPU_PATH_IDS.every(id=>typeof settings[id]==='boolean')}

function lockOtherControlsForNpuPaths(){
  if(!npuPathsIsActive())return;
  for(const id of [...Object.values(MTP_FIELDS),'mtp-save','mtp-defaults','mtp-reload','benchmark-start','npu-enabled','npu-save','npu-reload','npu-benchmark-start','test-npu']){
    const element=$(id);if(element)element.disabled=true;
  }
  $('send').disabled=true;npuPathsChatLocked=true;
  if(!busy){$('send').textContent='Path test running';$('chat-hint').textContent='NPU path test running · cancel it in Settings to resume chat'}
}

function refreshNpuPathsLinkedControls(){
  updateMtpControls();updateNpuControls();
  if(!npuPathsIsActive()&&npuPathsChatLocked){
    npuPathsChatLocked=false;$('send').disabled=busy||npuPathsOtherTest();
    if(!busy&&!npuPathsOtherTest()){$('send').textContent='Send ↑';$('chat-hint').textContent='Enter to send · Shift+Enter for newline'}
  }
  lockOtherControlsForNpuPaths();
}

function updateNpuPathsControls(){
  const active=npuPathsIsActive(),writing=!!npuPathsAction,otherBusy=npuPathsOtherBusy();
  const locked=!npuPathsLoaded||writing||active;
  for(const id of NPU_PATH_IDS){
    $('npu-path-'+id).disabled=locked;
    $('npu-path-'+id+'-test').disabled=!npuPathsLoaded||writing||active||otherBusy||!!npuPathsFailure;
  }
  $('npu-paths-save').disabled=locked||!npuPathsDirty||otherBusy;
  $('npu-paths-defaults').disabled=locked;
  $('npu-paths-reload').disabled=writing||active||!!npuPathsRead;
  $('npu-paths-reload').textContent=npuPathsDirty?'Discard edits and reload':'Reload saved';
  $('npu-paths-save').textContent=npuPathsAction==='save'?'Saving…':'Save path settings';
  $('npu-paths-test-all').disabled=!npuPathsLoaded||writing||active||otherBusy||!!npuPathsFailure;
  const stopping=npuPathsState?.test?.running===true&&/cancel|stopp/i.test(npuPathsState.test.phase||'');
  $('npu-paths-cancel').disabled=!active||writing||stopping;
  $('npu-paths-cancel').textContent=npuPathsAction==='cancel'?'Requesting stop…':stopping?'Stopping…':'Cancel test';
  $('npu-paths-refresh').disabled=writing||!!npuPathsRead;
  let message='Saved preferences are shown. Each live operation is checked before it can use the NPU.';
  if(npuPathsAction==='save')message='Saving path preferences…';
  else if(active)message='Path test running. Your saved settings and any unsaved edits are unchanged.';
  else if(!npuPathsLoaded)message='Loading saved path preferences…';
  else if(npuPathsDirty)message=otherBusy?'Unsaved path changes. Save when the current reply or test finishes.':'Unsaved path changes. Save to apply them; running a test does not save them.';
  else if(otherBusy)message='Saved preferences shown. Wait for the current reply or test before saving changes or testing paths.';
  $('npu-paths-settings-state').textContent=message;
  lockOtherControlsForNpuPaths();
}

function paintNpuPathsNative(){
  const native=npuPathsState?.native;
  let message='Native bridge status is unavailable; hardware execution has not been verified.';
  if(native?.installed===false)message='Native bridge unavailable. Generation uses CPU fallback.';
  else if(native?.device_available===false)message=(native.installed===true?'Native bridge installed; ':'')+'NPU device unavailable. Generation uses CPU fallback.';
  else if(native?.installed===true&&native?.device_available===true)message='Native bridge and NPU device detected. Actual path execution, correctness, and live speed still require measurement.';
  if(native?.error)message+=' '+native.error;
  $('npu-paths-native').textContent=message;
  const reported=native?.capabilities;
  const reportedPaths=Array.isArray(reported)?reported:Array.isArray(reported?.paths)?reported.paths:reported&&typeof reported==='object'?Object.keys(reported).filter(key=>reported[key]===true):[];
  const capabilities=reportedPaths.flatMap(value=>typeof value==='string'?[NPU_PATH_LABELS[value]||value]:value&&value.available!==false&&typeof value.key==='string'?[NPU_PATH_LABELS[value.key]||value.label||value.key]:[]);
  $('npu-paths-capabilities').textContent=capabilities.length?'Bridge reports these hooks: '+capabilities.join(', ')+'. Each operation still requires live verification.':'';
  const telemetry=npuPathsState?.telemetry;
  const pid=Number.isInteger(telemetry?.pid)&&telemetry.pid>0?' (PID '+telemetry.pid+')':'';
  $('npu-paths-telemetry').textContent=telemetry?.live?'Live model routing counters'+pid+'. Counts below are execution evidence, separate from switch preferences.':telemetry?.pid||Object.keys(telemetry?.paths||{}).length?'Latest reported model counters'+pid+'; no live model is attached.':'No live model telemetry yet. Switches record preferences; execution counters show what actually ran.';
  for(const id of NPU_PATH_IDS){
    const entry=telemetry?.paths?.[id];
    let text='No live routing evidence yet.';
    if(entry){
      const eligible=typeof entry.eligible==='boolean'?'Eligible: '+(entry.eligible?'yes':'no'):'Eligible calls: '+npuPathsCount(entry.eligible);
      text=eligible+' · NPU device calls: '+npuPathsCount(entry.device_calls??entry.executed);
      if(npuPathsNumber(entry.used)!==null)text+=' · Accelerated outputs used: '+npuPathsCount(entry.used);
      text+=' · CPU fallbacks: '+npuPathsCount(entry.fallback)+' · failures: '+npuPathsCount(entry.failures);
      if(npuPathsNumber(entry.calibration_samples)!==null)text+=' · Calibration samples: '+npuPathsCount(entry.calibration_samples);
      if(npuPathsNumber(entry.profitable_shapes)!==null)text+=' · Approved shapes: '+npuPathsCount(entry.profitable_shapes);
      const decision=entry.reason??entry.calibration_decision??entry.decision;
      if(typeof decision==='string'&&decision)text+=' · Live decision: '+decision;
    }
    $('npu-path-'+id+'-live').textContent=text;
  }
}

function npuPathResult(result){
  const hardware=result.npu_executed===true,correct=hardware&&result.correct===true;
  const cpu=npuPathsNumber(result.cpu_ms),npu=npuPathsNumber(result.npu_ms);
  const ratio=hardware&&correct&&cpu!==null&&cpu>0&&npu!==null&&npu>0?cpu/npu:hardware&&correct?npuPathsNumber(result.speedup):null;
  let outcome='Hardware execution not verified; no NPU speedup established.';
  if(result.npu_executed===false)outcome='NPU did not execute. CPU fallback remains available.';
  else if(hardware&&result.correct===false)outcome='Numerical check failed. Live routing must retain CPU fallback.';
  else if(correct&&result.passed===false)outcome='Correct result reported, but the native test did not pass. Live routing remains independently guarded.';
  else if(correct&&ratio!==null&&ratio<=1)outcome='Valid; no reference-test speedup. Live routing checks the optimized CPU kernel separately.';
  else if(correct&&ratio!==null&&ratio>1)outcome='Faster in reference test. Live routing still verifies the optimized CPU kernel.';
  else if(correct)outcome='Numerical check passed; reference-test speedup not established.';
  return {hardware:result.npu_executed===true?'Yes':result.npu_executed===false?'No':'Not reported',
    correctness:!hardware?'Not tested':result.correct===true?'Passed':result.correct===false?'Failed':'Not reported',
    cpu:npuPathsMilliseconds(result.cpu_ms),npu:hardware?npuPathsMilliseconds(result.npu_ms):'Not executed',
    gain:ratio!==null&&ratio>0?ratio.toFixed(2)+'× ('+(ratio>=1?'+':'')+((ratio-1)*100).toFixed(1)+'%)':'Not established',outcome};
}

function paintNpuPathsTest(){
  const test=npuPathsState?.test;
  const unknown=npuPathsUncertain||npuPathsAction==='start';
  if(unknown&&!test?.running){
    $('npu-paths-phase').textContent=npuPathsUncertain?'Checking test status':'Starting test';
    $('npu-paths-progress').removeAttribute('value');$('npu-paths-percent').textContent='—';
    $('npu-paths-test-state').textContent='Waiting for the router to confirm the native path test. Cancel remains available if the start response is lost.';
    $('npu-paths-elapsed').textContent='Elapsed: —';
  }else if(test){
    const phase=String(test.phase|| (test.running?'running':'idle')).replace(/[_-]/g,' ');
    $('npu-paths-phase').textContent=phase.charAt(0).toUpperCase()+phase.slice(1);
    const progress=npuPathsNumber(test.progress);
    if(progress===null){$('npu-paths-progress').removeAttribute('value');$('npu-paths-percent').textContent='—'}
    else{const value=Math.max(0,Math.min(100,progress));$('npu-paths-progress').value=value;$('npu-paths-percent').textContent=Math.floor(value)+'%'}
    const current=NPU_PATH_LABELS[test.current_path]||test.current_path||'';
    const completed=npuPathsNumber(test.completed),total=npuPathsNumber(test.total);
    const count=completed!==null&&total!==null?' '+completed+' / '+total+' tests completed.':'';
    $('npu-paths-test-state').textContent=(test.current_message||(test.running?'Native path test running.':'Tests leave your saved path settings unchanged.'))+(current?' Current path: '+current+'.':'')+count;
    $('npu-paths-elapsed').textContent='Elapsed: '+npuPathsTime(test.elapsed_seconds)+' · no overall time limit';
  }
  const table=$('npu-paths-results');table.replaceChildren();
  for(const id of [...NPU_PATH_IDS,'unpack_scale']){
    const result=test?.results?.[id];if(!result)continue;
    const view=npuPathResult(result),row=document.createElement('tr');
    for(const value of [NPU_PATH_LABELS[id],view.hardware,view.correctness,view.cpu,view.npu,view.gain,view.outcome]){
      const cell=document.createElement('td');cell.textContent=value;row.append(cell);
    }
    if(result.error){const note=document.createElement('span');note.className='npu-path-result-error';note.textContent=String(result.error);row.lastElementChild.append(note)}
    table.append(row);
  }
  if(!table.childElementCount){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=7;cell.className='muted';cell.textContent='No path test results yet.';row.append(cell);table.append(row)}
}

function renderNpuPaths(){
  paintNpuPathsNative();paintNpuPathsTest();
  const failure=npuPathsFailure||npuPathsState?.error||npuPathsState?.test?.error||'';
  $('npu-paths-error').textContent=failure;$('npu-paths-error').classList.toggle('hidden',!failure);
  updateNpuPathsControls();refreshNpuPathsLinkedControls();
}

function staleNpuPathsTest(next,previous){
  if(typeof next?.job_id!=='number'||typeof previous?.job_id!=='number')return false;
  if(next.job_id!==previous.job_id)return next.job_id<previous.job_id;
  if(!previous.running&&next.running)return true;
  if(next.running&&/cancel|stopp/i.test(previous.phase||'')&&!/cancel|stopp/i.test(next.phase||''))return true;
  return npuPathsNumber(next.progress)!==null&&npuPathsNumber(previous.progress)!==null&&next.progress<previous.progress;
}

function acceptNpuPathsTest(test,authoritative=false){
  if(!test||typeof test.running!=='boolean')throw Error('The router returned an invalid native path test status.');
  if(!authoritative&&(npuPathsAction||npuPathsUncertain))return false;
  const previous=npuPathsState?.test;
  if(staleNpuPathsTest(test,previous))return false;
  const wasActive=npuPathsIsActive();
  if(authoritative)npuPathsUncertain=false;
  npuPathsState={...npuPathsState,test};
  if(wasActive&&!test.running){npuPathsNeedFull=true;refreshSystem()}
  return true;
}

function updateNpuPathsSummary(status,authoritative=false){
  const next=status?.npu_paths||status?.npu_paths_control||status;
  if(!validNpuPathsSettings(next?.settings))return;
  if(!authoritative&&(npuPathsAction||npuPathsUncertain))return;
  const previous=npuPathsState;
  if(staleNpuPathsTest(next.test,previous?.test))return;
  const saved=!authoritative&&npuPathsLoaded?{settings:previous.settings,defaults:previous.defaults}:{};
  npuPathsState={...previous,...next,...saved,test:previous?.test};
  if(next.test)acceptNpuPathsTest(next.test,authoritative);
  if(authoritative){
    npuPathsLoaded=true;
    if(!npuPathsDirty)populateNpuPaths(next.settings);
  }
  for(const path of Array.isArray(next.paths)?next.paths:[]){
    if(!NPU_PATH_IDS.includes(path.id))continue;
    if(typeof path.label==='string')$('npu-path-'+path.id+'-label').textContent=path.label;
    if(typeof path.description==='string')$('npu-path-'+path.id+'-description').textContent=path.description;
  }
  renderNpuPaths();scheduleNpuPathsPoll();
}

async function npuPathsRequest(path,options={},isRead=false){
  const controller=new AbortController();if(isRead)npuPathsReadAbort=controller;
  const timer=setTimeout(()=>controller.abort(),10000);
  try{return await req(path,{...options,signal:controller.signal})}
  catch(error){if(error.name==='AbortError')throw Error('The router did not respond within 10 seconds.');throw error}
  finally{clearTimeout(timer);if(isRead&&npuPathsReadAbort===controller)npuPathsReadAbort=null}
}

function scheduleNpuPathsPoll(){
  if(npuPathsTimer!==null){clearTimeout(npuPathsTimer);npuPathsTimer=null}
  if(!npuPathsAppVisible()||npuPathsAction||npuPathsRead)return;
  const active=npuPathsIsActive();
  const delay=npuPathsNeedFull?0:active?1000:screen==='settings'&&document.visibilityState==='visible'?5000:null;
  if(delay!==null)npuPathsTimer=setTimeout(()=>{npuPathsTimer=null;readNpuPaths(npuPathsNeedFull||!active)},delay);
}

function readNpuPaths(full=true,discard=false){
  if(npuPathsRead)return discard?npuPathsRead.then(()=>readNpuPaths(true,true)):npuPathsRead;
  if(npuPathsAction||!npuPathsAppVisible())return Promise.resolve();
  const epoch=npuPathsEpoch;
  if(full)npuPathsNeedFull=false;
  npuPathsRead=(async()=>{
    try{
      const data=await npuPathsRequest(full?'/api/npu/paths':'/api/npu/paths/test',{},true);
      if(epoch!==npuPathsEpoch)return;
      if(full){
        if(!validNpuPathsSettings(data.settings)||!validNpuPathsSettings(data.defaults)||!data.test)throw Error('The router did not return complete native path settings.');
        if(discard)npuPathsDirty=false;
        updateNpuPathsSummary(data,true);npuPathsNeedFull=false;
      }else{acceptNpuPathsTest(data,true);renderNpuPaths()}
      npuPathsFailure='';renderNpuPaths();
    }catch(error){if(epoch===npuPathsEpoch){npuPathsFailure='Could not refresh native path status: '+error.message+' Showing the last confirmed results.';renderNpuPaths()}}
  })().finally(()=>{npuPathsRead=null;updateNpuPathsControls();scheduleNpuPathsPoll()});
  updateNpuPathsControls();return npuPathsRead;
}
function refreshNpuPaths(discard=false){return readNpuPaths(true,discard)}

function beginNpuPathsAction(action){
  ++npuPathsEpoch;npuPathsReadAbort?.abort();npuPathsAction=action;npuPathsFailure='';renderNpuPaths();scheduleNpuPathsPoll();
}
function endNpuPathsAction(){npuPathsAction='';renderNpuPaths();scheduleNpuPathsPoll()}

for(const id of NPU_PATH_IDS){
  $('npu-path-'+id).addEventListener('change',()=>{npuPathsDirty=true;npuPathsFailure='';updateNpuPathsControls()});
  $('npu-path-'+id+'-test').onclick=()=>startNpuPathsTest([id]);
}
$('npu-paths-defaults').onclick=()=>{if(!npuPathsLoaded||npuPathsIsActive()||npuPathsAction)return;populateNpuPaths(npuPathsState.defaults);npuPathsDirty=true;npuPathsFailure='';updateNpuPathsControls()};
$('npu-paths-reload').onclick=()=>refreshNpuPaths(true);
$('npu-paths-refresh').onclick=()=>refreshNpuPaths();
$('npu-paths-save').onclick=async()=>{
  if(!npuPathsLoaded||npuPathsAction||npuPathsIsActive())return;
  try{
    if(npuPathsOtherBusy())throw Error('Wait for the current reply, model operation, or test before saving path settings.');
    const settings=Object.fromEntries(NPU_PATH_IDS.map(id=>[id,$('npu-path-'+id).checked]));
    beginNpuPathsAction('save');
    const data=await npuPathsRequest('/api/npu/paths',{method:'POST',body:JSON.stringify(settings)});
    if(!validNpuPathsSettings(data.settings))throw Error('The router did not confirm the saved path settings.');
    npuPathsDirty=false;updateNpuPathsSummary(data,true);notify('NPU path preferences saved.');refreshSystem();
  }catch(error){npuPathsFailure=error.message;notify(error.message)}
  finally{endNpuPathsAction()}
};
async function startNpuPathsTest(paths){
  if(npuPathsAction||npuPathsIsActive())return;
  try{
    if(!npuPathsLoaded||npuPathsFailure)throw Error('Refresh the path status before starting a test.');
    if(npuPathsOtherBusy())throw Error('Wait for the current reply, model operation, or other test to finish.');
    if(!Array.isArray(paths)||!paths.length||paths.some(id=>!NPU_PATH_IDS.includes(id)))throw Error('Select a known generation path to test.');
    beginNpuPathsAction('start');
    const data=await npuPathsRequest('/api/npu/paths/test',{method:'POST',body:JSON.stringify({paths:[...new Set(paths)]})});
    if(!validNpuPathsSettings(data.settings)||!data.test)throw Error('The router did not confirm the native path test.');
    updateNpuPathsSummary(data,true);notify('Native path test started. Your path settings are unchanged.');refreshSystem();
  }catch(error){if(npuPathsAction==='start')npuPathsUncertain=true;npuPathsFailure=error.message;notify(error.message)}
  finally{endNpuPathsAction()}
}
$('npu-paths-test-all').onclick=()=>startNpuPathsTest(NPU_PATH_IDS);
$('npu-paths-cancel').onclick=async()=>{
  if(npuPathsAction||!npuPathsIsActive())return;
  try{
    beginNpuPathsAction('cancel');
    const test=await npuPathsRequest('/api/npu/paths/test/cancel',{method:'POST',body:'{}'});
    acceptNpuPathsTest(test,true);renderNpuPaths();notify('Native path test cancellation requested.');
  }catch(error){npuPathsFailure='Could not confirm cancellation: '+error.message;notify(npuPathsFailure)}
  finally{endNpuPathsAction()}
};

const __pathsUpdateMtpControls=updateMtpControls;
updateMtpControls=function(){__pathsUpdateMtpControls();lockOtherControlsForNpuPaths()};
const __pathsUpdateBenchmarkControls=updateBenchmarkControls;
updateBenchmarkControls=function(){__pathsUpdateBenchmarkControls();lockOtherControlsForNpuPaths()};
const __pathsUpdateNpuControls=updateNpuControls;
updateNpuControls=function(){__pathsUpdateNpuControls();lockOtherControlsForNpuPaths()};
const __pathsRefreshModel=refreshModel;
refreshModel=async function(){await Promise.all([__pathsRefreshModel(),refreshNpuPaths()])};
const __pathsEnter=enter;
enter=async function(){await __pathsEnter();if(npuPathsAppVisible())await refreshNpuPaths()};
const __pathsGenerate=generate;
generate=async function(...args){if(npuPathsIsActive()){notify('Cancel the native path test in Settings before sending a chat.');return}return __pathsGenerate.apply(this,args)};
const __pathsSubmit=$('chat-form').onsubmit;
$('chat-form').onsubmit=function(event){if(npuPathsIsActive()){event.preventDefault();notify('Cancel the native path test in Settings before sending a chat.');return}return __pathsSubmit.call(this,event)};
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&npuPathsAppVisible()&&(npuPathsIsActive()||screen==='settings'))readNpuPaths(!npuPathsIsActive());else scheduleNpuPathsPoll()});
updateNpuPathsControls();
