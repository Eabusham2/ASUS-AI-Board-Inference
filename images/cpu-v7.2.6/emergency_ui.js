/* Physical RAM protection is shared by all clients. Manual kill always stays available. */
let emergencyState=null,emergencyLoaded=false,emergencyDirty=false,emergencyLoading=false;
let emergencySaving=false,emergencyKilling=false,emergencyFailure='',emergencyReadVersion=0;

function populateEmergencySettings(settings){
  $('emergency-enabled').checked=settings.enabled;
  $('emergency-min-ram').value=settings.min_available_mib;
}

function updateEmergencyControls(){
  const locked=!emergencyLoaded||emergencyLoading||emergencySaving;
  $('emergency-enabled').disabled=locked;
  $('emergency-min-ram').disabled=locked||!$('emergency-enabled').checked;
  $('emergency-save').disabled=locked||!emergencyDirty;
  $('emergency-defaults').disabled=locked;
  $('emergency-reload').disabled=emergencyLoading||emergencySaving;
  $('emergency-reload').textContent=emergencyDirty?'Discard edits and reload':'Reload saved';
  $('emergency-save').textContent=emergencySaving?'Saving…':'Save emergency settings';
  // Never tie emergency stop to chat, benchmark, startup, or settings-fetch state.
  $('emergency-kill').disabled=emergencyKilling;
  $('emergency-kill').textContent=emergencyKilling?'Killing model…':'Kill model now';
  let message;
  if(emergencyKilling)message='Stopping Bonsai immediately…';
  else if(emergencyFailure)message=emergencyFailure;
  else if(emergencySaving)message='Saving emergency settings…';
  else if(emergencyLoading)message='Loading emergency settings…';
  else if(emergencyState?.error)message=emergencyState.error;
  else if(emergencyDirty)message='Unsaved changes. Save to apply this RAM limit.';
  else if(!emergencyLoaded)message='Emergency settings are unavailable. You can still use Kill model now.';
  else message=emergencyState.settings.enabled?`Automatic stop enabled below ${emergencyState.settings.min_available_mib} MiB available physical RAM.`:'Automatic RAM protection is off. Kill model now is still available.';
  $('emergency-state').textContent=message;
}

function updateEmergencySummary(status){
  const info=status?.emergency||status;
  if(!info?.settings)return;
  emergencyState={...emergencyState,...info};
  if(emergencyLoaded&&!emergencyDirty&&!emergencyLoading&&!emergencySaving)populateEmergencySettings(info.settings);
  $('emergency-available').textContent=Number.isFinite(info.available_mib)?`Available physical RAM: ${info.available_mib} MiB (swap excluded).`:'Available physical RAM: unavailable.';
  $('emergency-last-kill').textContent=info.last_kill_reason?'Last emergency stop: '+info.last_kill_reason:'';
  updateEmergencyControls();
}

async function refreshEmergencySettings(discard=false){
  if(emergencySaving)return;
  const version=++emergencyReadVersion;
  emergencyLoading=true;emergencyFailure='';updateEmergencyControls();
  try{
    const data=await req('/api/emergency');
    if(version!==emergencyReadVersion)return;
    if(!data.settings||!data.defaults)throw Error('The router did not return its emergency settings.');
    if(discard)emergencyDirty=false;
    if(!emergencyDirty)populateEmergencySettings(data.settings);
    emergencyLoaded=true;updateEmergencySummary(data);
  }catch(err){if(version===emergencyReadVersion)emergencyFailure='Could not load emergency settings: '+err.message}
  finally{if(version===emergencyReadVersion){emergencyLoading=false;updateEmergencyControls()}}
}

for(const id of ['emergency-enabled','emergency-min-ram'])$(id).addEventListener('input',()=>{
  emergencyDirty=true;emergencyFailure='';updateEmergencyControls();
});
$('emergency-defaults').onclick=()=>{
  if(!emergencyState?.defaults)return;
  populateEmergencySettings(emergencyState.defaults);emergencyDirty=true;emergencyFailure='';updateEmergencyControls();
};
$('emergency-reload').onclick=()=>refreshEmergencySettings(true);
$('emergency-save').onclick=async()=>{
  if(emergencySaving||emergencyLoading||!emergencyLoaded)return;
  try{
    const raw=$('emergency-min-ram').value.trim(),minimum=Number(raw);
    if(!raw||!Number.isInteger(minimum)||minimum<1||minimum>65536)throw Error('Minimum available RAM must be a whole number from 1 to 65,536 MiB.');
    const settings={enabled:$('emergency-enabled').checked,min_available_mib:minimum};
    ++emergencyReadVersion;emergencySaving=true;emergencyFailure='';updateEmergencyControls();
    const data=await req('/api/emergency',{method:'POST',body:JSON.stringify(settings)});
    if(!data.settings)throw Error('The router did not confirm the saved emergency settings.');
    emergencyDirty=false;populateEmergencySettings(data.settings);updateEmergencySummary(data);
    notify('Emergency settings saved.');refreshSystem();
  }catch(err){emergencyFailure=err.message;notify(err.message)}
  finally{emergencySaving=false;updateEmergencyControls()}
};
$('emergency-kill').onclick=async()=>{
  if(emergencyKilling)return;
  emergencyKilling=true;emergencyFailure='';updateEmergencyControls();
  try{
    const data=await req('/api/emergency/kill',{method:'POST',body:'{}'});
    controller?.abort();
    updateEmergencySummary(data);
    notify(data.killed?'Bonsai killed and unloaded.':data.cancelled_start?'Model startup cancelled.':'Emergency stop sent. No model was running.');
    refreshSystem();refreshModel();
  }catch(err){emergencyFailure='Emergency stop failed: '+err.message;notify(emergencyFailure)}
  finally{emergencyKilling=false;updateEmergencyControls()}
};

const __emergencyOriginalRefreshModel=refreshModel;
refreshModel=async function(){await Promise.all([__emergencyOriginalRefreshModel(),refreshEmergencySettings()])};
updateEmergencyControls();
