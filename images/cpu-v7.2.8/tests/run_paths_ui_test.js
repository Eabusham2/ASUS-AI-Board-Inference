/* Exercise the native-path UI without a browser or hardware. */
'use strict';
const assert=require('assert');
const fs=require('fs');
const path=require('path');
const vm=require('vm');
const root=path.resolve(__dirname,'..');
const html=fs.readFileSync(path.join(root,'paths_ui.html'),'utf8');
const source=fs.readFileSync(path.join(root,'paths_ui.js'),'utf8');
const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(match=>match[1]);
assert.equal(new Set(ids).size,ids.length,'new controls need unique IDs');
const keys=['prefill','unpack','scale','sign','activation','kv','sampling'];
const defaults=Object.fromEntries(keys.map(key=>[key,false]));
const clone=value=>JSON.parse(JSON.stringify(value));

class Element{
  constructor(id=''){
    this.id=id;this.type='';this.checked=false;this.disabled=false;this._value='';this._text='';this.children=[];this.events={};
    const classes=new Set();
    this.classList={add:key=>classes.add(key),remove:key=>classes.delete(key),contains:key=>classes.has(key),
      toggle:(key,on)=>{if(on===undefined)on=!classes.has(key);on?classes.add(key):classes.delete(key)}};
  }
  get value(){return this._value}set value(value){this._value=String(value)}
  get textContent(){return this._text+this.children.map(child=>child.textContent||'').join('')}
  set textContent(value){this._text=String(value);this.children=[]}
  set innerHTML(value){throw Error('Backend data must never become HTML: '+value)}
  get childElementCount(){return this.children.length}get lastElementChild(){return this.children.at(-1)}
  append(...children){this.children.push(...children)}replaceChildren(...children){this._text='';this.children=children}
  addEventListener(event,handler){this.events[event]=handler}
  removeAttribute(name){if(name==='value')this._value=''}
}

const elements={};
for(const id of [...ids,'app','send','chat-hint','chat-form','emergency-kill','mtp-enabled','mtp-draft-max','mtp-draft-min',
  'mtp-probability-min','mtp-sampling','mtp-save','mtp-defaults','mtp-reload','benchmark-start','npu-enabled','npu-save','npu-reload','npu-benchmark-start','test-npu'])elements[id]=new Element(id);
const $=id=>elements[id];
const timers=new Map();let nextTimer=0;
let state={settings:{...defaults},defaults:{...defaults},paths:keys.map(id=>({id,label:id+' label',description:id+' description'})),
  busy:false,error:'',native:{installed:true,device_available:true,capabilities:{paths:keys.map(key=>({key,label:key+' native label',available:true}))},error:''},telemetry:{pid:null,live:false,paths:{}},
  test:{running:false,job_id:0,phase:'idle',progress:0,elapsed_seconds:0,current_path:null,current_message:'',completed:0,total:0,results:{},error:''}};
const calls=[];let nextRead=null,failRead=false,loseStart=false;
const context=vm.createContext({console,AbortController,$,busy:false,screen:'settings',mtpState:{starting:false,active_requests:0},mtpSaving:false,otherMtp:false,otherNpu:false,
  MTP_FIELDS:{enabled:'mtp-enabled',draft_max:'mtp-draft-max',draft_min:'mtp-draft-min',probability_min:'mtp-probability-min',sampling:'mtp-sampling'},
  document:{visibilityState:'visible',createElement:()=>new Element(),addEventListener(){}},
  setTimeout:(fn,delay)=>{const id=++nextTimer;timers.set(id,{fn,delay});return id},clearTimeout:id=>timers.delete(id),
  notices:[],submits:0,generations:0,systemRefreshes:0,
  async req(url,options={}){
    calls.push({url,...options});
    const write=options.method==='POST';
    if(!write&&nextRead){const reader=nextRead;nextRead=null;return reader(options)}
    if(!write&&failRead)throw Error('Connection failed');
    if(url==='/api/npu/paths'&&!write)return clone(state);
    if(url==='/api/npu/paths/test'&&!write)return clone(state.test);
    if(url==='/api/npu/paths'&&write){state.settings=JSON.parse(options.body);return clone(state)}
    if(url==='/api/npu/paths/test'&&write){
      const selected=JSON.parse(options.body).paths;
      state.busy=true;state.test={...state.test,running:true,job_id:state.test.job_id+1,phase:'testing',progress:37.2,
        elapsed_seconds:11.5,current_path:selected[0],current_message:'Running native tensors',completed:0,total:selected.length,results:{},error:''};
      if(loseStart)throw Error('Start response lost');
      return clone(state);
    }
    if(url==='/api/npu/paths/test/cancel'&&write){state.test={...state.test,phase:'cancelling'};return clone(state.test)}
    throw Error('Unexpected request '+url);
  }
});
vm.runInContext(`
function notify(message){notices.push(message)}
function benchmarkIsActive(){return otherMtp}
function npuIsActive(){return otherNpu}
function updateBenchmarkControls(){ $('benchmark-start').disabled=busy||otherMtp||otherNpu; }
function updateMtpControls(){for(const id of [...Object.values(MTP_FIELDS),'mtp-save','mtp-defaults','mtp-reload'])$(id).disabled=busy;updateBenchmarkControls()}
function updateNpuControls(){for(const id of ['npu-enabled','npu-save','npu-reload','npu-benchmark-start','test-npu'])$(id).disabled=busy||otherNpu}
async function refreshSystem(){systemRefreshes++}
async function refreshModel(){}
async function enter(){}
async function generate(){generations++}
$('chat-form').onsubmit=async function(){submits++};
`,context);
vm.runInContext(source,context,{filename:'paths_ui.js'});

async function flush(){for(let i=0;i<8;i++)await Promise.resolve()}
function finishTest(results={}){state.busy=false;state.test={...state.test,running:false,phase:'complete',progress:100,completed:state.test.total,current_path:null,results}}
function countWrites(url){return calls.filter(call=>call.url===url&&call.method==='POST').length}
function fireTimer(delay){const entry=[...timers.entries()].find(([,value])=>value.delay===delay);assert(entry,'missing '+delay+' ms timer');timers.delete(entry[0]);entry[1].fn()}

(async()=>{
  assert($('npu-path-prefill').disabled);
  await context.refreshNpuPaths();
  assert(!$('npu-path-prefill').disabled);
  assert(keys.every(id=>!$('npu-path-'+id).checked),'default preferences are off');
  assert(!$('npu-path-prefill-test').disabled,'paths can be tested while switched off');
  assert($('npu-paths-native').textContent.includes('still require measurement'));
  assert($('npu-paths-capabilities').textContent.includes('Prefill matrix operations'),'native capability objects are shown');

  $('npu-path-prefill').checked=true;$('npu-path-prefill').events.change();
  await context.refreshNpuPaths();
  assert($('npu-path-prefill').checked,'status refresh preserves unsaved preferences');
  assert(!$('npu-path-prefill-test').disabled,'synthetic tests do not require saving draft preferences');
  await $('npu-path-prefill-test').onclick();
  assert.equal(JSON.parse(calls.find(call=>call.url==='/api/npu/paths/test'&&call.method==='POST').body).paths.join(','),'prefill');
  assert.equal(state.settings.prefill,false,'testing must not enable a saved preference');
  assert($('npu-path-prefill').checked,'testing preserves unsaved edits');
  assert(context.npuPathsIsActive());
  assert.equal($('npu-paths-progress').value,'37.2','progress is supplied by the backend');
  assert.equal($('npu-paths-elapsed').textContent,'Elapsed: 0:11 · no overall time limit');
  for(const id of ['send','mtp-enabled','mtp-save','benchmark-start','npu-benchmark-start'])assert($(id).disabled,id);
  context.updateMtpControls();context.updateBenchmarkControls();context.updateNpuControls();
  assert($('send').disabled&&$('benchmark-start').disabled,'other refreshes must not remove path-test locks');
  assert(!$('emergency-kill').disabled,'emergency kill is independent');
  await $('chat-form').onsubmit({preventDefault(){}});await context.generate();
  assert.equal(context.submits,0);assert.equal(context.generations,0);

  failRead=true;await context.readNpuPaths(false);
  assert.equal($('npu-paths-progress').value,'37.2');assert(!$('npu-paths-cancel').disabled,'cancel stays available after a failed poll');
  assert($('npu-paths-error').textContent.includes('last confirmed results'));
  failRead=false;await $('npu-paths-cancel').onclick();
  assert.equal($('npu-paths-cancel').textContent,'Stopping…');
  const oldRunning=clone(state);oldRunning.test.phase='testing';oldRunning.test.progress=20;
  context.updateNpuPathsSummary(oldRunning);
  assert.equal($('npu-paths-cancel').textContent,'Stopping…','stale root snapshots cannot undo cancellation');
  finishTest({
    prefill:{npu_executed:true,correct:true,passed:true,cpu_ms:2,npu_ms:1,speedup:999},
    unpack:{npu_executed:true,correct:true,passed:true,cpu_ms:1,npu_ms:2},
    scale:{npu_executed:false,correct:true,passed:false,cpu_ms:2,npu_ms:1},
    sign:{npu_executed:true,correct:false,passed:false,cpu_ms:2,npu_ms:1},
    activation:{npu_executed:true,correct:true,passed:false,cpu_ms:2,npu_ms:1,error:'<script>untrusted()</script>'}
  });
  await context.readNpuPaths(false);await context.refreshNpuPaths();
  assert(!context.npuPathsIsActive());assert(!$('send').disabled);assert($('npu-path-prefill').checked);
  context.updateNpuPathsSummary(oldRunning);
  assert(!context.npuPathsIsActive(),'an old snapshot of the same job cannot revive a completed test');
  const rows=$('npu-paths-results').children;
  assert.equal(rows[0].children[5].textContent,'2.00× (+100.0%)','ratio must use transfer-inclusive times');
  assert(rows[0].children[6].textContent.includes('Faster in reference test'));
  assert(rows[0].children[6].textContent.includes('optimized CPU kernel'));
  assert(rows[1].children[6].textContent.includes('no reference-test speedup'));
  assert.equal(rows[2].children[2].textContent,'Not tested');assert.equal(rows[2].children[5].textContent,'Not established');
  assert.equal(rows[3].children[2].textContent,'Failed');assert.equal(rows[3].children[5].textContent,'Not established');
  assert(rows[4].children[6].textContent.includes('native test did not pass'));
  assert(rows[4].children[6].textContent.includes('<script>untrusted()</script>'),'untrusted error stays plain text');

  state.telemetry={pid:4242,live:true,paths:{prefill:{eligible:50,device_calls:10,used:4,fallback:46,failures:0,calibration_samples:6,profitable_shapes:1,reason:'Three correct, faster comparisons'}}};
  await context.refreshNpuPaths();
  assert($('npu-path-prefill-live').textContent.includes('NPU device calls: 10'));
  assert($('npu-path-prefill-live').textContent.includes('Accelerated outputs used: 4'));
  assert($('npu-path-prefill-live').textContent.includes('CPU fallbacks: 46'));
  assert($('npu-paths-telemetry').textContent.includes('Live model routing counters (PID 4242)'));
  await $('npu-paths-save').onclick();assert.equal(state.settings.prefill,true);
  $('npu-paths-defaults').onclick();assert.equal(state.settings.prefill,true,'reset is unsaved until Save');assert(!$('npu-path-prefill').checked);
  await context.refreshNpuPaths(true);assert($('npu-path-prefill').checked,'explicit reload discards local edits');

  let resolveOld;const old=clone(state);
  nextRead=()=>new Promise(resolve=>{resolveOld=resolve});
  const first=context.refreshNpuPaths(),second=context.refreshNpuPaths();
  assert.strictEqual(first,second,'only one status read may be in flight');
  await $('npu-paths-test-all').onclick();
  resolveOld(old);await first;
  assert(context.npuPathsIsActive(),'an old GET cannot overwrite an accepted new start');
  assert.equal($('npu-paths-progress').value,'37.2');
  state.test={...state.test,current_path:'unpack_scale',completed:7,total:8,progress:87.5};
  await context.readNpuPaths(false);
  assert($('npu-paths-test-state').textContent.includes('Fused PQ2 unpack + scale'));
  assert($('npu-paths-test-state').textContent.includes('7 / 8 tests'));
  state.test.progress=99.9;await context.readNpuPaths(false);
  assert.notEqual($('npu-paths-percent').textContent,'100%','do not round an unfinished test up to 100%');
  finishTest({unpack_scale:{npu_executed:false,correct:false,passed:false,error:'No device'}});
  await context.refreshNpuPaths();
  const fusedRow=$('npu-paths-results').children[0];
  assert.equal(fusedRow.children[0].textContent,'Fused PQ2 unpack + scale');
  assert.equal(fusedRow.children[2].textContent,'Not tested');
  assert(fusedRow.children[6].textContent.includes('No device'));

  loseStart=true;await $('npu-path-sign-test').onclick();
  assert(context.npuPathsIsActive(),'lost start responses retain the exclusive lock');
  assert(!$('npu-paths-cancel').disabled,'lost start still permits cancellation');
  context.updateNpuPathsSummary(old);
  assert(context.npuPathsIsActive(),'unversioned background status cannot clear an uncertain start');
  loseStart=false;await context.readNpuPaths(false);assert(context.npuPathsIsActive());
  await $('npu-paths-cancel').onclick();finishTest();await context.refreshNpuPaths();

  nextRead=options=>new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>{const error=Error('aborted');error.name='AbortError';reject(error)}));
  const hanging=context.refreshNpuPaths();fireTimer(10000);await hanging;
  assert($('npu-paths-error').textContent.includes('within 10 seconds'),'network reads must not hang indefinitely');
  await context.refreshNpuPaths();
  context.otherMtp=true;context.updateNpuPathsControls();
  assert($('npu-paths-test-all').disabled);
  const before=countWrites('/api/npu/paths/test');await context.startNpuPathsTest(['sampling']);assert.equal(countWrites('/api/npu/paths/test'),before);
  context.otherMtp=false;await context.refreshNpuPaths();

  state.native={installed:false,device_available:false,capabilities:{},error:'Native binary missing'};
  await context.refreshNpuPaths();
  assert($('npu-paths-native').textContent.includes('Native bridge unavailable'));
  assert($('npu-paths-native').textContent.includes('CPU fallback'));
  assert(!source.includes('innerHTML'));
  console.log('PASS: native-path preferences, reference-only speed claims, live counters, unchanged test settings, real progress, mutual exclusion, safe results, cancellation, stale reads, timeouts, and lost starts');
})().catch(error=>{console.error(error);process.exitCode=1});
