/* The router owns the benchmark, its progress, and all measured results. */
let benchmarkState=null,benchmarkKnown=false,benchmarkFailure='',benchmarkAction='',benchmarkRequest=null,benchmarkTimer=null,benchmarkEpoch=0,benchmarkChatLocked=false,benchmarkUncertain=false;

function benchmarkIsActive(){return !!benchmarkState?.active||!!mtpState?.benchmark_active||benchmarkAction==='start'||benchmarkUncertain}
function benchmarkAppVisible(){return !$('app').classList.contains('hidden')}
function benchmarkNumber(value){return typeof value==='number'&&Number.isFinite(value)?value:null}
function benchmarkSpeed(value){const n=benchmarkNumber(value);return n===null?'—':n.toFixed(2)}
function benchmarkTime(value){const n=benchmarkNumber(value);if(n===null)return '—';const seconds=Math.max(0,Math.floor(n));return Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0')}
function benchmarkSettingsLabel(settings){
  if(!settings)return '';
  return settings.enabled?`MTP on · draft ${settings.draft_max} · min ${settings.draft_min} · confidence ${settings.probability_min} · ${settings.sampling}`:'MTP off';
}
function benchmarkSameSettings(a,b){return !!a&&!!b&&['enabled','draft_max','draft_min','probability_min','sampling'].every(key=>a[key]===b[key])}

function updateBenchmarkControls(){
  const active=benchmarkIsActive(),pending=!!benchmarkAction;
  const modelBusy=busy||mtpSaving||mtpLoading||!!mtpState?.starting||Number(mtpState?.active_requests||0)>0;
  $('benchmark-start').disabled=active||pending||!benchmarkKnown||!!benchmarkFailure||!mtpLoaded||mtpDirty||modelBusy;
  const stopping=!!benchmarkState?.active&&/cancel|stopp/i.test(benchmarkState?.phase||'');
  $('benchmark-cancel').disabled=!active||pending||stopping;
  $('benchmark-start').textContent=benchmarkAction==='start'?'Starting…':'Start test & apply fastest';
  $('benchmark-cancel').textContent=benchmarkAction==='cancel'?'Requesting stop…':stopping?'Stopping…':'Cancel test';
  $('benchmark-refresh').disabled=!!benchmarkRequest||pending;
  let help='Uses your saved MTP settings. The fastest tested settings are saved only after the test completes.';
  if(active)help='Speed test running. Chat and manual MTP changes are unavailable until it finishes or is canceled.';
  else if(mtpDirty)help='Save or discard your manual MTP edits before starting the speed test.';
  else if(benchmarkFailure)help='Refresh status before starting another test.';
  else if(!benchmarkKnown||!mtpLoaded)help='Loading saved settings and speed test status…';
  else if(modelBusy)help='Wait for the current reply or model load to finish before starting the speed test.';
  $('benchmark-start-help').textContent=help;
  if(active){
    benchmarkChatLocked=true;
    $('send').disabled=true;
    if(!busy){$('send').textContent='Speed test running';$('chat-hint').textContent='Automatic speed test running · cancel it in Settings to resume chat'}
  }else if(benchmarkChatLocked){
    benchmarkChatLocked=false;$('send').disabled=busy;
    if(!busy){$('send').textContent='Send ↑';$('chat-hint').textContent='Enter to send · Shift+Enter for newline'}
  }
}

function renderBenchmarkStatus(){
  const data=benchmarkState;
  const error=benchmarkFailure||data?.error||'';
  $('benchmark-error').textContent=error;$('benchmark-error').classList.toggle('hidden',!error);
  if(data){
    const phase=String(data.phase|| (data.active?'Running':'Ready')).replace(/[_-]/g,' ');
    $('benchmark-phase').textContent=phase.charAt(0).toUpperCase()+phase.slice(1);
    $('benchmark-message').textContent=data.message||(data.active?'Test running.':'Ready to test the saved settings.');
    const progress=benchmarkNumber(data.progress);
    if(progress===null){$('benchmark-progress').removeAttribute('value');$('benchmark-percent').textContent='—'}
    else{const value=Math.max(0,Math.min(100,progress));$('benchmark-progress').value=value;$('benchmark-percent').textContent=Math.round(value)+'%'}
    $('benchmark-elapsed').textContent=benchmarkTime(data.elapsed_seconds);
    $('benchmark-budget').textContent=benchmarkTime(data.budget_seconds);
    const current=data.active?data.current:null;
    const done=benchmarkNumber(current?.tokens_done),target=benchmarkNumber(current?.target_tokens);
    $('benchmark-tokens').textContent=done===null?'—':Math.max(0,Math.floor(done))+(target!==null&&target>0?' / '+Math.floor(target):'')+' tokens';
    $('benchmark-tps').textContent=current&&benchmarkNumber(current.live_tps)!==null?benchmarkSpeed(current.live_tps)+' tokens/s':'—';
    $('benchmark-current').textContent=current?(current.label||'Current candidate')+' · '+benchmarkSettingsLabel(current.settings):'No candidate running.';
    $('benchmark-profile').textContent=data.profile?`Test profile: Thinking ${data.profile.thinking?'on':'off'} · temperature ${data.profile.temperature} · top P ${data.profile.top_p} · top K ${data.profile.top_k}`:'';
    const body=$('benchmark-results');body.replaceChildren();
    for(const result of Array.isArray(data.results)?data.results:[]){
      const row=document.createElement('tr'),candidate=document.createElement('td');
      candidate.textContent=result.label||'Candidate';
      const details=document.createElement('span');details.className='benchmark-candidate-settings';details.textContent=benchmarkSettingsLabel(result.settings);candidate.append(details);row.append(candidate);
      const winner=!data.active&&data.winner&&benchmarkSameSettings(result.settings,data.winner.settings);
      const samples=benchmarkNumber(result.samples);
      for(const value of [benchmarkSpeed(result.screen_tps),benchmarkSpeed(result.confirmation_tps),samples===null?'—':String(samples),result.error||(winner?(data.winner.applied?'Fastest tested':'Kept current'):benchmarkNumber(result.confirmation_tps)!==null?'Confirmed':benchmarkNumber(result.screen_tps)!==null?'Initial test':'Pending')]){
        const cell=document.createElement('td');cell.textContent=value;row.append(cell);
      }
      if(winner)row.classList.add('benchmark-winner-row');body.append(row);
    }
    if(!body.childElementCount){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=5;cell.className='muted';cell.textContent='Results appear as candidates finish.';row.append(cell);body.append(row)}
    let outcome='';
    if(!data.active&&data.winner){
      const winner=data.winner,gain=benchmarkNumber(winner.gain_percent);
      outcome=(winner.applied?'Saved the fastest tested settings: ':'Kept your previous settings: ')+(winner.label||benchmarkSettingsLabel(winner.settings));
      if(benchmarkNumber(winner.tps)!==null)outcome+=' · '+benchmarkSpeed(winner.tps)+' tokens/s';
      if(gain!==null)outcome+=' · '+(gain>=0?'+':'')+gain.toFixed(1)+'% compared with the previous settings';
      outcome+='.';
    }else if(!data.active&&data.started_at)outcome='Previous MTP settings kept. '+(data.message||'The test ended without applying a new configuration.');
    $('benchmark-outcome').textContent=outcome;$('benchmark-outcome').classList.toggle('hidden',!outcome);
  }
  if((benchmarkAction==='start'||benchmarkUncertain)&&!data?.active){
    $('benchmark-phase').textContent=benchmarkUncertain?'Checking test status':'Starting';$('benchmark-message').textContent='Waiting for the router to confirm the test status…';$('benchmark-progress').removeAttribute('value');$('benchmark-percent').textContent='—';$('benchmark-elapsed').textContent='—';$('benchmark-outcome').classList.add('hidden');
  }
  updateMtpControls();
}

function acceptBenchmarkStatus(data){
  if(!data||typeof data.active!=='boolean')throw Error('The router returned an invalid speed test status.');
  const wasActive=!!benchmarkState?.active||!!mtpState?.benchmark_active;
  benchmarkState=data;benchmarkKnown=true;benchmarkFailure='';benchmarkUncertain=false;
  if(mtpState)mtpState={...mtpState,benchmark_active:data.active};
  renderBenchmarkStatus();
  if(wasActive&&!data.active){
    // refreshMtpSettings preserves dirty manual edits, including edits from another tab.
    refreshMtpSettings();__mtpOriginalRefreshModel();refreshSystem();
  }
}

function scheduleBenchmarkPoll(){
  if(benchmarkTimer!==null){clearTimeout(benchmarkTimer);benchmarkTimer=null}
  if(!benchmarkAppVisible()||benchmarkAction||benchmarkRequest)return;
  const delay=benchmarkIsActive()?1000:screen==='settings'&&document.visibilityState==='visible'?8000:null;
  if(delay!==null)benchmarkTimer=setTimeout(()=>{benchmarkTimer=null;refreshBenchmarkStatus()},delay);
}

function refreshBenchmarkStatus(){
  if(benchmarkRequest)return benchmarkRequest;
  if(benchmarkAction||!benchmarkAppVisible())return Promise.resolve();
  const epoch=benchmarkEpoch;
  benchmarkRequest=(async()=>{
    try{const data=await req('/api/mtp/benchmark');if(epoch===benchmarkEpoch)acceptBenchmarkStatus(data)}
    catch(err){if(epoch===benchmarkEpoch){benchmarkFailure='Could not refresh speed test status: '+err.message+(benchmarkIsActive()?' The test may still be running; Cancel test remains available.':'');renderBenchmarkStatus()}}
  })().finally(()=>{benchmarkRequest=null;updateBenchmarkControls();scheduleBenchmarkPoll()});
  updateBenchmarkControls();return benchmarkRequest;
}

function benchmarkProfile(){
  const profile={thinking:!!opts.thinking};
  for(const key of ['temperature','top_p','top_k','min_p','repeat_penalty','presence_penalty','repeat_last_n']){
    if(opts[key]===undefined)continue;
    const value=Number(opts[key]);if(!Number.isFinite(value))throw Error('Save valid generation options before starting the speed test.');profile[key]=value;
  }
  return profile;
}

$('benchmark-start').onclick=async()=>{
  if(benchmarkAction||benchmarkIsActive())return;
  try{
    if(mtpDirty)throw Error('Save or discard your manual MTP edits before starting the speed test.');
    if(!benchmarkKnown||benchmarkFailure||!mtpLoaded)throw Error('Load the saved settings and refresh speed test status first.');
    if(busy||mtpSaving||mtpLoading||mtpState?.starting||Number(mtpState?.active_requests||0)>0)throw Error('Wait for the current reply or model load to finish.');
    const profile=benchmarkProfile();++benchmarkEpoch;benchmarkAction='start';benchmarkFailure='';renderBenchmarkStatus();scheduleBenchmarkPoll();
    const data=await req('/api/mtp/benchmark/start',{method:'POST',body:JSON.stringify({profile})});acceptBenchmarkStatus(data);
  }catch(err){if(benchmarkAction==='start')benchmarkUncertain=true;benchmarkFailure=err.message;notify(err.message)}
  finally{benchmarkAction='';renderBenchmarkStatus();scheduleBenchmarkPoll()}
};
$('benchmark-cancel').onclick=async()=>{
  if(benchmarkAction||!benchmarkIsActive())return;
  try{
    ++benchmarkEpoch;benchmarkAction='cancel';benchmarkFailure='';renderBenchmarkStatus();scheduleBenchmarkPoll();
    const data=await req('/api/mtp/benchmark/cancel',{method:'POST',body:JSON.stringify({})});acceptBenchmarkStatus(data);
  }catch(err){benchmarkFailure='Could not confirm cancellation: '+err.message;notify(benchmarkFailure)}
  finally{benchmarkAction='';renderBenchmarkStatus();scheduleBenchmarkPoll()}
};
$('benchmark-refresh').onclick=()=>refreshBenchmarkStatus();

const __benchmarkUpdateMtpControls=updateMtpControls;
updateMtpControls=function(){
  __benchmarkUpdateMtpControls();
  if(benchmarkIsActive()){
    for(const id of [...Object.values(MTP_FIELDS),'mtp-save','mtp-defaults','mtp-reload'])$(id).disabled=true;
    $('mtp-state').textContent='Speed test in progress. Manual MTP settings are locked; your saved settings stay in place until a completed test saves its winner.';
    if(benchmarkTimer===null&&!benchmarkRequest&&!benchmarkAction)scheduleBenchmarkPoll();
  }
  updateBenchmarkControls();
};
const __benchmarkRefreshModel=refreshModel;
refreshModel=async function(){await Promise.all([__benchmarkRefreshModel(),refreshBenchmarkStatus()])};
const __benchmarkEnter=enter;
enter=async function(){await __benchmarkEnter();if(benchmarkAppVisible())await refreshBenchmarkStatus()};
const __benchmarkSubmit=$('chat-form').onsubmit;
$('chat-form').onsubmit=async function(event){if(benchmarkIsActive()){event.preventDefault();notify('The speed test is running. Cancel it in Settings to resume chat.');return}return __benchmarkSubmit.call(this,event)};
const __benchmarkGenerate=generate;
generate=async function(...args){if(benchmarkIsActive()){notify('The speed test is running. Cancel it in Settings to resume chat.');return}return __benchmarkGenerate.apply(this,args)};
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&benchmarkAppVisible()&&(benchmarkIsActive()||screen==='settings'))refreshBenchmarkStatus();else scheduleBenchmarkPoll()});
updateBenchmarkControls();
