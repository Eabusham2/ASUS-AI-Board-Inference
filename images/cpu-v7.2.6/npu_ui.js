/* Independent NPU retrieval switch and hardware embedding speed test. */
let npuState=null,npuLoaded=false,npuDirty=false,npuLoading=false,npuSaving=false,npuStarting=false,npuUncertain=false,npuCancelling=false,npuFailure='',npuPollTimer=null,npuChatLocked=false,npuReadVersion=0;
function npuIsActive(){return npuStarting||npuUncertain||!!npuState?.benchmark?.running}
function otherSpeedTestActive(){return typeof benchmarkIsActive==='function'&&benchmarkIsActive()}
function updateNpuControls(){
  const active=npuIsActive(),locked=!npuLoaded||npuLoading||npuSaving;
  $('npu-enabled').disabled=locked||active;
  $('npu-save').disabled=locked||active||!npuDirty;
  $('npu-save').textContent=npuSaving?'Saving…':'Save NPU setting';
  $('npu-reload').disabled=npuLoading||npuSaving;
  $('npu-reload').textContent=npuDirty?'Discard edits and reload':'Reload saved';
  $('npu-benchmark-start').disabled=!npuLoaded||active||busy||otherSpeedTestActive()||!!npuState?.busy;
  $('npu-benchmark-cancel').disabled=!active||npuCancelling;
  $('npu-setting-state').textContent=npuFailure||npuState?.error||(npuSaving?'Saving NPU setting…':npuLoading?'Loading NPU setting…':npuDirty?'Unsaved change. Save to apply the NPU switch.':npuLoaded?`NPU retrieval is ${npuState.settings.enabled?'on':'off'}.`:'NPU setting unavailable. Use Reload saved to retry.');
  if(active){$('send').disabled=true;npuChatLocked=true;$('chat-hint').textContent='NPU embedding speed test is running. Stop it before sending a chat.'}
  else if(npuChatLocked){npuChatLocked=false;$('send').disabled=busy||otherSpeedTestActive();if(!busy&&!otherSpeedTestActive())$('chat-hint').textContent='Enter to send · Shift+Enter for newline'}
}
function paintNpuBenchmark(){
  const test=npuState?.benchmark;if(!test){if(npuUncertain)$('npu-benchmark-state').textContent='Start status is unknown. Checking the router; Stop test remains available.';return}
  if(test.running&&test.phase==='warmup')$('npu-benchmark-progress').removeAttribute('value');else $('npu-benchmark-progress').value=test.completed||0;
  const phase={idle:'No NPU speed test has run.',warmup:'Warming up the real NPU…',testing:`Testing embeddings: ${test.completed||0} / ${test.total||8}`,cancelling:'Stopping NPU speed test…',complete:'NPU embedding speed test complete.',unavailable:'NPU is unavailable.',cancelled:'NPU embedding speed test stopped.',error:'NPU speed test could not complete.'}[test.phase]||test.phase;
  $('npu-benchmark-state').textContent=npuUncertain?'Start status is unknown. Checking the router; Stop test remains available.':phase+(test.error?' '+test.error:'')+(test.elapsed_seconds?` (${test.elapsed_seconds}s)`:'');
  const results=test.results,visible=!!results;
  $('npu-benchmark-results').classList.toggle('hidden',!visible);
  const table=$('npu-benchmark-metrics');table.replaceChildren();if(!results)return;
  const number=(value,unit)=>typeof value==='number'&&Number.isFinite(value)?value.toLocaleString(undefined,{maximumFractionDigits:2})+' '+unit:'Not reported';
  for(const [label,value] of [['Measured embeddings',number(results.samples,'')],['Mean end-to-end latency',number(results.mean_ms,'ms')],['Median end-to-end latency',number(results.median_ms,'ms')],['Fastest / slowest',number(results.min_ms,'ms')+' / '+number(results.max_ms,'ms')],['Embedding rate',number(results.embeddings_per_second,'embeddings/s')],['Mean NPU predict time',number(results.mean_predict_ms,'ms')],['Warmup (excluded from averages)',number(results.warmup_ms,'ms')]]){
    const row=document.createElement('tr'),name=document.createElement('th'),cell=document.createElement('td');name.textContent=label;cell.textContent=value;row.append(name,cell);table.append(row);
  }
}
function scheduleNpuPoll(){
  if(npuPollTimer!==null||!npuIsActive()||$('app').classList.contains('hidden'))return;
  npuPollTimer=setTimeout(()=>{npuPollTimer=null;refreshNpuSettings()},1000);
}
function updateNpuSummary(status,authoritative=false){
  const next=status?.npu_control||status;if(!next?.settings)return;
  if(!authoritative&&(npuStarting||npuUncertain))return;
  if(!authoritative&&Number(next.benchmark?.job_id||0)<Number(npuState?.benchmark?.job_id||0))return;
  if(authoritative)npuUncertain=false;
  npuState=next;if(!npuDirty&&!npuSaving)$('npu-enabled').checked=!!next.settings.enabled;
  paintNpuBenchmark();updateNpuControls();scheduleNpuPoll();
}
async function refreshNpuSettings(discard=false){
  if(npuLoading||npuSaving)return;
  const version=npuReadVersion;
  npuLoading=true;npuFailure='';updateNpuControls();
  try{const data=await req('/api/npu');if(version!==npuReadVersion)return;if(!data.settings||!data.benchmark)throw Error('The router did not return NPU settings.');if(discard)npuDirty=false;npuLoaded=true;updateNpuSummary(data,true)}
  catch(error){if(version===npuReadVersion)npuFailure=error.message}
  finally{npuLoading=false;updateNpuControls();scheduleNpuPoll()}
}
$('npu-enabled').onchange=()=>{npuDirty=true;npuFailure='';updateNpuControls()};
$('npu-reload').onclick=()=>refreshNpuSettings(true);
$('npu-save').onclick=async()=>{
  if(npuSaving||npuIsActive())return;
  ++npuReadVersion;npuSaving=true;npuFailure='';updateNpuControls();
  try{const data=await req('/api/npu',{method:'POST',body:JSON.stringify({enabled:$('npu-enabled').checked})});npuDirty=false;updateNpuSummary(data,true);notify('NPU retrieval '+(data.settings.enabled?'enabled.':'disabled.'));refreshSystem()}
  catch(error){npuFailure=error.message;notify(error.message)}finally{npuSaving=false;updateNpuControls()}
};
async function startNpuSpeedTest(){
  if(npuIsActive())return;
  if(busy||otherSpeedTestActive()||npuState?.busy){notify('Wait for the current reply or model operation to finish.');return}
  const version=++npuReadVersion;npuStarting=true;npuFailure='';updateNpuControls();
  try{const data=await req('/api/npu/benchmark',{method:'POST',body:'{}'});if(version!==npuReadVersion)return;if(!data.settings||!data.benchmark)throw Error('The router did not confirm the test status.');updateNpuSummary(data,true);notify('NPU embedding speed test started.');refreshSystem()}
  catch(error){if(version===npuReadVersion){npuUncertain=true;npuFailure='Test start status is unknown: '+error.message;notify(npuFailure)}}finally{npuStarting=false;paintNpuBenchmark();updateNpuControls();scheduleNpuPoll()}
}
$('npu-benchmark-start').onclick=startNpuSpeedTest;
$('npu-benchmark-cancel').onclick=async()=>{
  if(npuCancelling)return;++npuReadVersion;npuCancelling=true;updateNpuControls();
  try{const result=await req('/api/npu/benchmark/cancel',{method:'POST',body:'{}'});if(npuState)npuState.benchmark=result;npuUncertain=false;paintNpuBenchmark();notify('Stopping NPU speed test.');refreshNpuSettings();refreshSystem();scheduleNpuPoll()}
  catch(error){notify(error.message)}finally{npuCancelling=false;updateNpuControls()}
};
const __npuRefreshModel=refreshModel;
refreshModel=async function(){await Promise.all([__npuRefreshModel(),refreshNpuSettings()])};
const __npuGenerate=generate;
generate=async function(...args){if(npuIsActive()){notify('Stop the NPU speed test before sending a chat.');return}return __npuGenerate(...args)};
const __npuSubmit=$('chat-form').onsubmit;
$('chat-form').onsubmit=function(event){if(npuIsActive()){event.preventDefault();notify('Stop the NPU speed test before sending a chat.');return}return __npuSubmit.call(this,event)};
$('test-npu').textContent='NPU speed test';
$('test-npu').onclick=()=>{route('settings');startNpuSpeedTest()};
updateNpuControls();
