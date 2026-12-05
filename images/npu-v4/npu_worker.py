#!/usr/bin/env python3
"""Actual SL1680 SyNAP MiniLM inference for Bonsai retrieval.

There is NO CPU-embedding fallback. Every successful /embed or /retrieve response
means a real synap.Network.predict() call completed using the compiled NPU model.
Model access can fail if ASUS's AI Board SDK differs from Synaptics' reference SDK.
"""
from __future__ import annotations
import gc
import hmac
import json
import math
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODEL = Path('/opt/npu/model_quantized.synap')
TOKENIZER = Path('/opt/npu/tokenizer.json')
DATA = Path('/data')
KEY = os.getenv('NPU_SHARED_TOKEN', '')
MIN_FREE_MB = int(os.getenv('NPU_MIN_AVAILABLE_MB', '300'))
IDLE = int(os.getenv('NPU_IDLE_SECONDS', '10'))
RELEASE_AFTER_RETRIEVAL = os.getenv('NPU_RELEASE_AFTER_RETRIEVAL','true').lower()=='true'
MAX_ITEMS = int(os.getenv('NPU_MAX_ITEMS', '128'))
LOCK = threading.RLock()
STATE = {'net': None, 'tokenizer': None, 'token_len': 0, 'calls': 0, 'last_ms': 0.0,
         'last_error': '', 'last_used': 0.0, 'index': [], 'source_stamp': None,
         'last_real_npu_at': None}


def mem_avail_mb():
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) // 1024
    return 0


def load():
    """Load only on first inference. All exceptions are returned as NPU unavailable."""
    with LOCK:
        if STATE['net'] is not None:
            return
        if not Path('/dev/synap').exists():
            raise RuntimeError('/dev/synap is missing: map real SL1680 device; no CPU substitute')
        if mem_avail_mb() < MIN_FREE_MB:
            raise RuntimeError('NPU declined to load: available RAM below safety minimum')
        import numpy as np  # noqa: F401  -- loaded when required
        from tokenizers import Tokenizer
        from synap import Network
        if not MODEL.is_file() or not TOKENIZER.is_file():
            raise RuntimeError('MiniLM compiled SyNAP model or tokenizer missing')
        net = Network(str(MODEL))
        dims = sorted(set(int(t.shape[1]) for t in net.inputs))
        if not dims:
            raise RuntimeError('NPU model has no token dimension')
        tokenizer = Tokenizer.from_file(str(TOKENIZER))
        tokenizer.enable_truncation(max_length=dims[-1])
        tokenizer.enable_padding(length=dims[-1])
        STATE.update(net=net, tokenizer=tokenizer, token_len=dims[-1], last_error='')


def unload_if_idle():
    with LOCK:
        if STATE['net'] is not None and time.monotonic() - STATE['last_used'] >= IDLE:
            STATE['net'] = None
            STATE['tokenizer'] = None
            STATE['token_len'] = 0
            gc.collect()


def embed(text):
    if not isinstance(text, str) or len(text) > 4000:
        raise ValueError('Text must be a string of at most 4000 characters')
    if not text.strip():
        raise ValueError('Empty text')
    with LOCK:
        load()
        import numpy as np
        tokens = STATE['tokenizer'].encode(text, add_special_tokens=True)
        inputs = {
            'input_ids': np.array(tokens.ids, dtype=np.int32)[None, :],
            'attention_mask': np.array(tokens.attention_mask, dtype=np.int32)[None, :],
            'token_type_ids': np.array(tokens.type_ids, dtype=np.int32)[None, :],
        }
        net = STATE['net']
        for tensor in net.inputs:
            if tensor.name not in inputs:
                raise RuntimeError('Unexpected SyNAP input tensor: ' + tensor.name)
            tensor.assign(inputs[tensor.name].astype(tensor.data_type.np_type()))
        t0 = time.monotonic()
        # This is the real NPU inference call; no CPU-based embedding fallback.
        result = net.predict()
        if result is False:
            raise RuntimeError('Synaptics NPU predict() returned False')
        ms = round((time.monotonic() - t0) * 1000, 2)
        outputs = [o.to_numpy() for o in net.outputs]
        if not outputs:
            raise RuntimeError('SyNAP model returned no output')
        hidden = outputs[0]
        mask = inputs['attention_mask'][:, :, None]
        if hidden.ndim != 3 or hidden.shape[1] != mask.shape[1]:
            raise RuntimeError('Unexpected NPU output tensor shape for MiniLM')
        vector = (hidden * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1e-9)
        vector = vector.flatten().astype(np.float32)
        vector /= max(float(np.linalg.norm(vector)), 1e-9)
        STATE['calls'] += 1
        STATE['last_ms'] = ms
        STATE['last_used'] = time.monotonic()
        STATE['last_real_npu_at'] = time.strftime('%Y-%m-%dT%H:%M:%S%z')
        return vector.tolist()


def memory_records():
    """Records from local text documents and previously successful Bonsai answers."""
    records = []
    docs = DATA / 'notes'
    if docs.exists():
        for p in sorted(docs.glob('*.txt'))[:32]:
            if p.is_file() and p.stat().st_size <= 65536:
                text = p.read_text(encoding='utf-8', errors='replace')
                # Cap each chunk; avoid loading whole books or enormous prompts.
                for n in range(0, min(len(text), 24000), 750):
                    chunk = text[n:n+750].strip()
                    if len(chunk) >= 20:
                        records.append({'id': f'{p.name}:{n}', 'text': chunk,
                                        'source': 'note:' + p.name})
    path = DATA / 'memory.jsonl'
    if path.is_file():
        # bound the persistent memory to 100 recent conversations
        for line in path.read_text(encoding='utf-8', errors='replace').splitlines()[-100:]:
            try:
                record = json.loads(line)
                q = str(record.get('q', ''))[:800]
                a = str(record.get('a', ''))[:700]
                if q and a:
                    records.append({'id': 'history:' + str(len(records)),
                                    'text': f'Previous question: {q}\nPrevious answer: {a}',
                                    'source': 'prior local conversation'})
            except (ValueError, TypeError):
                continue
    return records[:MAX_ITEMS]


def retrieval(query, k=3):
    """Real NPU semantic retrieval, bounded candidate corpus and return size."""
    import numpy as np
    query_vec = np.asarray(embed(query), dtype=np.float32)
    records = memory_records()
    if not records:
        if RELEASE_AFTER_RETRIEVAL:
            with LOCK:
                STATE['net']=None
                STATE['tokenizer']=None
                STATE['token_len']=0
            gc.collect()
        return {'backend': 'synap-npu', 'npu_executed': True, 'items': [],
                'note': 'NPU embedded the query; no local knowledge has been added yet',
                'predict_calls': STATE['calls']}
    out = []
    # Cache vectors in-process, rebuilt only when records change.
    # Indexing uses true SyNAP model calls and can take a while initially.
    stamp = [(r['id'], len(r['text']), hash(r['text'])) for r in records]
    with LOCK:
        if STATE['source_stamp'] != stamp:
            STATE['index'] = [(r, np.asarray(embed(r['text'][:4000]), dtype=np.float32)) for r in records]
            STATE['source_stamp'] = stamp
        for record, vec in STATE['index']:
            score = float(np.dot(query_vec, vec))
            if score >= 0.55:
                out.append({'score': round(score, 4), 'text': record['text'][:800],
                            'source': record['source']})
    out.sort(key=lambda r: r['score'], reverse=True)
    result={'backend': 'synap-npu', 'npu_executed': True, 'items': out[:max(1,min(k,4))],
            'predict_calls': STATE['calls'], 'last_predict_ms': STATE['last_ms']}
    # Reclaim NPU model resources before the much bigger Bonsai worker launches.
    if RELEASE_AFTER_RETRIEVAL:
        with LOCK:
            STATE['net']=None
            STATE['tokenizer']=None
            STATE['token_len']=0
        gc.collect()
    return result


def remember(question, answer):
    if not isinstance(question, str) or not isinstance(answer, str):
        raise ValueError('Question and answer must be text')
    if len(question) > 8000 or len(answer) > 10000:
        raise ValueError('Memory too large')
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / 'memory.jsonl'
    with LOCK:
        records = path.read_text(encoding='utf-8').splitlines()[-99:] if path.exists() else []
        records.append(json.dumps({'q': question[:800], 'a': answer[:1000]}, ensure_ascii=False))
        tmp = DATA / 'memory.jsonl.tmp'
        tmp.write_text('\n'.join(records)+'\n', encoding='utf-8')
        os.replace(tmp,path)
        STATE['source_stamp'] = None
    return {'saved': True, 'count': len(records)}


def add_note(text):
    if not isinstance(text, str) or not 1 <= len(text) <= 8192:
        raise ValueError('Note must be 1-8192 characters')
    notes = DATA / 'notes'; notes.mkdir(parents=True, exist_ok=True)
    path = notes / ('note-'+time.strftime('%Y%m%d-%H%M%S')+'.txt')
    if path.exists():
        path = notes / ('note-'+str(time.time_ns())+'.txt')
    path.write_text(text, encoding='utf-8')
    STATE['source_stamp'] = None
    return {'saved': True, 'filename': path.name}


def status():
    with LOCK:
        return {'backend': 'synap-npu', 'device_present': Path('/dev/synap').exists(),
                'model_file_present': MODEL.is_file(), 'loaded': STATE['net'] is not None,
                'real_inference_calls': STATE['calls'], 'last_predict_ms': STATE['last_ms'],
                'last_real_npu_at': STATE['last_real_npu_at'],
                'available_ram_mib': mem_avail_mb(), 'last_error': STATE['last_error'],
                'notes_count': len(memory_records())}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # No prompts, tokens, or credentials in logs.
        print('NPU request from', self.client_address[0], flush=True)

    def send_json(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self):
        return len(KEY) >= 24 and hmac.compare_digest(self.headers.get('X-NPU-Token',''), KEY)

    def do_GET(self):
        if self.path == '/healthz':
            self.send_json(200, {'alive': True, 'device_present': Path('/dev/synap').exists()})
        elif self.path == '/status' and self.authorized():
            self.send_json(200, status())
        else:
            self.send_json(403, {'error': 'Forbidden'})

    def do_POST(self):
        if not self.authorized():
            self.send_json(403, {'error':'Forbidden'}); return
        try:
            length = int(self.headers.get('Content-Length','0'))
            if length < 2 or length > 90000:
                self.send_json(413, {'error':'Invalid payload size'});return
            data = json.loads(self.rfile.read(length))
            if self.path == '/embed':
                result={'backend':'synap-npu', 'npu_executed':True,
                        'vector':embed(data.get('text','')),
                        'last_predict_ms': STATE['last_ms']}
            elif self.path == '/retrieve':
                result = retrieval(data.get('query',''), k=int(data.get('k',3)))
            elif self.path == '/remember':
                result = remember(data.get('question',''),data.get('answer',''))
            elif self.path == '/note':
                result = add_note(data.get('text',''))
            else:
                self.send_json(404, {'error':'Unknown path'});return
            self.send_json(200, result)
        except Exception as exc:
            with LOCK: STATE['last_error'] = str(exc)[:500]
            self.send_json(503, {'backend':'synap-npu', 'npu_executed':False,
                                 'error':str(exc)[:500]})


def watcher():
    while True:
        try:
            with LOCK:
                if STATE['net'] is not None:
                    lines=Path('/proc/meminfo').read_text().splitlines()
                    values={line.split(':',1)[0]:int(line.split(':',1)[1].split()[0])
                            for line in lines if ':' in line}
                    total=values.get('MemTotal',1)
                    avail=values.get('MemAvailable',0)
                    if avail < 300*1024 or (total-avail)*100/max(total,1)>=95:
                        print('NPU memory emergency: unloading Synap Network only',flush=True)
                        STATE['net']=None; STATE['tokenizer']=None;STATE['token_len']=0
                        gc.collect()
            unload_if_idle()
        except Exception as exc: print('NPU watchdog warning:', type(exc).__name__,flush=True)
        time.sleep(3)


if __name__ == '__main__':
    if len(KEY) < 24:
        raise SystemExit('NPU_SHARED_TOKEN is required (24+ characters)')
    DATA.mkdir(exist_ok=True)
    threading.Thread(target=watcher, daemon=True).start()
    print('MiniLM SyNAP NPU worker ready for first on-demand inference; no CPU fallback',flush=True)
    ThreadingHTTPServer(('0.0.0.0',8090), Handler).serve_forever()
