/* Router-wide MTP settings; never added to per-chat sampling options. */
const MTP_FIELDS={enabled:'mtp-enabled',draft_max:'mtp-draft-max',draft_min:'mtp-draft-min',probability_min:'mtp-probability-min',sampling:'mtp-sampling'};
let mtpState=null,mtpLoaded=false,mtpDirty=false,mtpLoading=false,mtpSaving=false,mtpFailure='',mtpRequestVersion=0;

function populateMtpSettings(settings){
  for(const [key,id] of Object.entries(MTP_FIELDS)){
    const el=$(id);if(el.type==='checkbox')el.checked=settings[key];else el.value=settings[key];
  }
}

function mtpIsBusy(){return busy||!!mtpState?.starting||Number(mtpState?.active_requests||0)>0}

function updateMtpControls(){
  const locked=!mtpLoaded||mtpLoading||mtpSaving;
  for(const [key,id] of Object.entries(MTP_FIELDS))$(id).disabled=locked||(key!=='enabled'&&!$('mtp-enabled').checked);
  const maximum=Number($('mtp-draft-max').value);
  $('mtp-draft-min').max=Number.isInteger(maximum)&&maximum>=1&&maximum<=64?String(maximum):'64';
  $('mtp-save').disabled=locked||!mtpDirty||mtpIsBusy();
  $('mtp-defaults').disabled=locked;
  $('mtp-reload').disabled=mtpLoading||mtpSaving;
  $('mtp-reload').textContent=mtpDirty?'Discard edits and reload':'Reload saved';
  $('mtp-save').textContent=mtpSaving?'Saving…':'Save MTP settings';
  let message;
  if(mtpSaving)message='Saving MTP settings…';
  else if(mtpLoading)message='Loading MTP settings…';
  else if(mtpFailure)message=mtpFailure;
  else if(mtpState?.error)message=mtpState.error;
  else if(mtpDirty)message=mtpIsBusy()?'Unsaved changes. Save after the current reply or model load finishes.':'Unsaved changes. Save to use them for the next chat.';
  else if(!mtpLoaded)message='MTP settings are unavailable. Use Reload saved to try again.';
  else if(mtpIsBusy())message='Settings saved. A reply or model load is in progress; changes can be saved when it finishes.';
  else message=mtpState?.running?'Saved settings are active in the loaded model.':'Saved settings will be used when the model next loads.';
  $('mtp-state').textContent=message;
}

function updateMtpSummary(status){
  const info=status?.mtp||status;
  if(!info?.settings)return;
  mtpState={...mtpState,...info,running:info.running??status.running,starting:info.starting??status.starting,active_requests:info.active_requests??status.active_requests};
  const settings=info.active||info.settings;
  const label=settings.enabled?`MTP on · up to ${settings.draft_max} draft tokens · ${settings.sampling}`:'MTP off';
  if($('mtp-summary'))$('mtp-summary').textContent=label+((mtpState.running||mtpState.starting)?'':' (next model load)');
  if($('mtp-chat-badge')){
    $('mtp-chat-badge').textContent=settings.enabled?`MTP on · draft ${settings.draft_max}`:'MTP off';
    $('mtp-chat-badge').title=(mtpState.running||mtpState.starting)?label:label+' on next model load';
  }
  if(mtpLoaded&&!mtpDirty&&!mtpSaving&&!mtpLoading)populateMtpSettings(info.settings);
  updateMtpControls();
}

function collectMtpSettings(){
  const settings={enabled:$('mtp-enabled').checked,sampling:$('mtp-sampling').value};
  for(const key of ['draft_max','draft_min','probability_min']){
    const raw=$(MTP_FIELDS[key]).value.trim();
    if(!raw)throw Error('Enter a value for every MTP number field.');
    settings[key]=Number(raw);
    if(!Number.isFinite(settings[key]))throw Error('MTP values must be finite numbers.');
  }
  if(!Number.isInteger(settings.draft_max)||settings.draft_max<1||settings.draft_max>64)throw Error('Maximum draft tokens must be a whole number from 1 to 64.');
  if(!Number.isInteger(settings.draft_min)||settings.draft_min<0||settings.draft_min>settings.draft_max)throw Error('Minimum draft tokens must be a whole number from 0 to the maximum draft count.');
  if(settings.probability_min<0||settings.probability_min>1)throw Error('Minimum draft confidence must be between 0 and 1.');
  if(!['greedy','probabilistic'].includes(settings.sampling))throw Error('Choose greedy or probabilistic draft sampling.');
  return settings;
}

async function refreshMtpSettings(discard=false){
  if(mtpSaving)return;
  const version=++mtpRequestVersion;
  mtpLoading=true;mtpFailure='';updateMtpControls();
  try{
    const data=await req('/api/mtp');
    if(version!==mtpRequestVersion)return;
    if(!data.settings||!data.defaults)throw Error('The router did not return its MTP settings.');
    if(discard)mtpDirty=false;
    if(!mtpDirty)populateMtpSettings(data.settings);
    mtpLoaded=true;updateMtpSummary(data);
  }catch(err){if(version===mtpRequestVersion)mtpFailure='Could not load MTP settings: '+err.message}
  finally{if(version===mtpRequestVersion){mtpLoading=false;updateMtpControls()}}
}

for(const id of Object.values(MTP_FIELDS))$(id).addEventListener('input',()=>{
  mtpDirty=true;mtpFailure='';updateMtpControls();
});
$('mtp-defaults').onclick=()=>{
  if(!mtpState?.defaults)return;
  populateMtpSettings(mtpState.defaults);mtpDirty=true;mtpFailure='';updateMtpControls();
};
$('mtp-reload').onclick=()=>refreshMtpSettings(true);
$('mtp-save').onclick=async()=>{
  if(mtpSaving||mtpLoading||!mtpLoaded)return;
  try{
    const settings=collectMtpSettings();
    if(mtpIsBusy())throw Error('Wait for the current reply or model load to finish before saving MTP settings.');
    ++mtpRequestVersion;mtpSaving=true;mtpFailure='';updateMtpControls();
    const data=await req('/api/mtp',{method:'POST',body:JSON.stringify(settings)});
    if(!data.settings)throw Error('The router did not confirm the saved MTP settings.');
    mtpDirty=false;populateMtpSettings(data.settings);updateMtpSummary(data);
    notify(data.changed===false?'MTP settings are unchanged.':data.model_unloaded?'MTP settings saved. The next chat reloads the model.':'MTP settings saved for the next chat.');
    refreshSystem();__mtpOriginalRefreshModel();
  }catch(err){mtpFailure=err.message;notify(err.message)}
  finally{mtpSaving=false;updateMtpControls()}
};

const __mtpOriginalRefreshModel=refreshModel;
refreshModel=async function(){await Promise.all([__mtpOriginalRefreshModel(),refreshMtpSettings()])};
updateMtpControls();
