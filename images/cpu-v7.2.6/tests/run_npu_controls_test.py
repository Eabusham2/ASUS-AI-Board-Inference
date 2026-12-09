"""Persistent NPU switch and real HTTP timing, failure and cancellation paths."""
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import npu_settings
from emergency import EmergencyControl
from npu_settings import NPUControl, TEXTS


def rejected(fn, kind=ValueError):
    try:
        fn()
    except kind:
        return
    raise AssertionError('Expected ' + kind.__name__)


class Worker(BaseHTTPRequestHandler):
    mode = 'ok'
    requests = []
    entered = threading.Event()
    release = threading.Event()

    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.requests.append((self.path, data, self.headers.get('X-NPU-Token')))
        self.entered.set()
        code = 200
        result = {'backend': 'synap-npu', 'npu_executed': True, 'vector': [0.25] * 32, 'last_predict_ms': 0.2}
        if self.mode == 'hang':
            self.release.wait(timeout=5)
        elif self.mode == 'fake':
            result['npu_executed'] = False
        elif self.mode == 'nan':
            result['vector'][0] = float('nan')
        elif self.mode == 'unavailable' or (self.mode == 'partial' and len(self.requests) > 2):
            code, result = 503, {'backend': 'synap-npu', 'npu_executed': False, 'error': 'NPU device unavailable'}
        body = json.dumps(result).encode()
        try:
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    core = SimpleNamespace(LOCK=threading.RLock(), log=Mock(),
                           STATE=dict(proc=None, requests=0, starting=False, last_used=0, last_stop_reason='', last_error=''),
                           host_mem=lambda: {'available_mib': 1000}, is_ready=lambda: True,
                           NPU_KEY='test-token', MTP_BENCHMARK=Mock())
    with patch.dict(os.environ, {'BONSAI_NPU_ENABLED': 'false'}):
        assert not NPUControl(core, root / 'env').enabled
    with patch.dict(os.environ, {'BONSAI_NPU_ENABLED': 'true'}):
        control = NPUControl(core, root / 'state')
    assert control.enabled and control.defaults == {'enabled': True}
    core.NPU_CONTROL = control
    core.EMERGENCY = EmergencyControl(core, root / 'state')
    control.configure({'enabled': False})
    assert not NPUControl(core, root / 'state').enabled
    before = control.path.read_bytes()
    for invalid in (None, [], {}, {'enabled': 1}, {'enabled': 'false'}, {'enabled': True, 'other': 1}):
        rejected(lambda invalid=invalid: control.configure(invalid))
    with patch('npu_settings.os.replace', side_effect=OSError('full storage')):
        rejected(lambda: control.configure({'enabled': True}), OSError)
    assert control.path.read_bytes() == before and not control.enabled
    control.path.write_text('{bad json')
    assert NPUControl(core, root / 'state').error
    control.configure({'enabled': True})
    for field in ('requests', 'starting', 'benchmark_active', 'npu_benchmark_active', 'settings_changing', 'stopping'):
        core.STATE[field] = True if field != 'requests' else 1
        rejected(control.start_benchmark, RuntimeError)
        core.STATE[field] = False if field != 'requests' else 0
    core.STATE['proc'] = Mock()
    core.STATE['proc'].poll.return_value = None
    core.is_ready = lambda: False
    rejected(control.start_benchmark, RuntimeError)
    assert core.STATE['requests'] == 0 and not core.STATE['npu_benchmark_active']
    def direct_call():
        with control.direct_request():
            raise AssertionError('must not enter while the model is loading')
    rejected(direct_call, RuntimeError)
    assert core.STATE['requests'] == 0
    core.STATE['proc'] = None
    core.is_ready = lambda: True
    with control.direct_request():
        assert core.STATE['requests'] == 1
        rejected(control.start_benchmark, RuntimeError)
    assert core.STATE['requests'] == 0
    control.configure({'enabled': False})

    server = ThreadingHTTPServer(('127.0.0.1', 0), Worker)
    server.daemon_threads = True
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    core.NPU_URL = 'http://127.0.0.1:' + str(server.server_port)

    def start(mode):
        Worker.mode = mode
        Worker.requests = []
        Worker.entered.clear()
        Worker.release.clear()
        control.start_benchmark()

    def finish(phase):
        control._thread.join(timeout=3)
        assert not control._thread.is_alive(), 'benchmark did not finish promptly'
        status = control.benchmark_status()
        assert status['phase'] == phase, status
        assert not status['running'] and not core.STATE['npu_benchmark_active'] and core.STATE['requests'] == 0
        return status

    try:
        start('ok')
        result = finish('complete')['results']
        assert result['samples'] == len(TEXTS) == 8
        assert result['mean_ms'] >= 0 and result['embeddings_per_second'] > 0
        assert result['mean_predict_ms'] == 0.2 and result['warmup_ms'] >= 0
        assert len(Worker.requests) == 9 and all(path == '/embed' for path, _, _ in Worker.requests)
        assert [body['text'] for _, body, _ in Worker.requests][1:] == list(TEXTS)
        assert all(token == core.NPU_KEY for _, _, token in Worker.requests)
        assert not control.enabled, 'an explicit speed test must not enable chat retrieval'
        for mode in ('fake', 'nan', 'unavailable'):
            start(mode)
            result = finish('unavailable')
            assert result['results'] is None and result['completed'] == 0 and result['error']
        start('partial')
        result = finish('error')
        assert result['completed'] == 1 and result['results'] is None, 'partial failures are not successful benchmarks'

        start('hang')
        assert Worker.entered.wait(timeout=2)
        with patch('npu_settings.time.monotonic', return_value=control._started_at + 1.25):
            assert control.benchmark_status()['elapsed_seconds'] == 1.25, 'warmup elapsed time must advance before the first sample'
        rejected(lambda: control.configure({'enabled': True}), RuntimeError)
        beginning = time.monotonic()
        control.cancel_benchmark()
        assert time.monotonic() - beginning < 0.5, 'cancel must return without joining the worker'
        finish('cancelled')
        Worker.release.set()

        start('hang')
        assert Worker.entered.wait(timeout=2)
        core.EMERGENCY.kill('Test emergency stop')
        result = finish('cancelled')
        assert result['error'] == 'Test emergency stop'
        Worker.release.set()

        with patch.object(npu_settings, 'BUDGET_SECONDS', 0.2):
            start('hang')
            assert Worker.entered.wait(timeout=2)
            result = finish('error')
            assert result['elapsed_seconds'] < 2 and result['results'] is None
            Worker.release.set()
    finally:
        Worker.release.set()
        control.cancel_benchmark()
        if control._thread is not None:
            control._thread.join(timeout=3)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)

if shutil.which('node'):
    harness = r'''
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const elements=new Map();
global.$=id=>{if(!elements.has(id))elements.set(id,{disabled:false,checked:true,value:0,textContent:'',onsubmit(){},classList:{toggle(){},contains(){return false}},replaceChildren(){},append(){},removeAttribute(name){this.removed=name}});return elements.get(id)};
global.document={createElement(){return{append(){},textContent:''}}};
global.busy=false;global.notify=()=>{};global.refreshSystem=()=>{};global.refreshModel=async()=>{};global.generate=async()=>{};global.route=()=>{};global.benchmarkIsActive=()=>false;
global.setTimeout=()=>42;global.clearTimeout=()=>{};
const idle={settings:{enabled:true},defaults:{enabled:true},busy:false,error:'',benchmark:{running:false,phase:'idle',completed:0,total:8,job_id:0}};
global.req=async()=>idle;
const checks=`
(async()=>{
  await refreshNpuSettings();
  let releaseOldGet;
  req=(path,options)=>options?Promise.reject(Error('response lost')):new Promise(resolve=>{releaseOldGet=resolve});
  const oldGet=refreshNpuSettings();
  await startNpuSpeedTest();
  assert(npuUncertain&&npuIsActive());
  assert.strictEqual($('npu-benchmark-cancel').disabled,false);
  assert.notStrictEqual(npuPollTimer,null);
  releaseOldGet(${JSON.stringify(idle)});await oldGet;
  assert(npuUncertain&&npuIsActive(),'stale pre-start GET must not unlock unknown job');
  updateNpuSummary(${JSON.stringify(idle)});
  assert(npuUncertain,'stale dashboard status must not resolve an unknown start');
  req=async()=>({...${JSON.stringify(idle)},busy:true,benchmark:{running:true,phase:'warmup',completed:0,total:8,job_id:1,elapsed_seconds:1.2}});
  await refreshNpuSettings();
  assert(!npuUncertain&&npuIsActive());
  assert.strictEqual($('npu-benchmark-progress').removed,'value');
  req=async()=>({...${JSON.stringify(idle)},benchmark:{running:false,phase:'complete',completed:8,total:8,job_id:1}});
  await refreshNpuSettings();
  assert(!npuIsActive());
  updateNpuSummary(${JSON.stringify(idle)});
  assert.strictEqual(npuState.benchmark.phase,'complete','older job status must not replace current result');
  busy=true;await startNpuSpeedTest();assert(!npuUncertain,'local busy checks must not create an uncertain job');
  console.log('PASS: NPU UI lost-start reconciliation, stale-read protection and live warmup display');
})().catch(error=>{console.error(error);process.exitCode=1});`;
vm.runInThisContext(fs.readFileSync(process.argv[1],'utf8')+'\n'+checks);
'''
    subprocess.run(['node', '-e', harness, str(HERE / 'npu_ui.js')], check=True)

print('PASS: NPU defaults/persistence, exclusive reservations, real embedding timing, unavailable/partial errors, cancellation and hard budget')
