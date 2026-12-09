"""Private read-only fallback. Only the child process imports the native CPU runtime."""
import hashlib
import hmac
import json
import math
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
# Copied in the image directly from the native worker, sharing its *original text*
# format and corpus selection. No SyNAP runtime is imported by memory_records().
from notes_reader import memory_records

HERE = Path(__file__).resolve().parent
MODEL_DIR = Path(os.getenv('CPU_MODEL_DIR', '/opt/minilm'))
KEY = os.getenv('NPU_SHARED_TOKEN', '')
LOCK = threading.BoundedSemaphore(1)
CACHE = {}
MAX_RECORDS = 128
LIMIT = max(2, min(int(os.getenv('CPU_EMBED_SECONDS', '12')), 30))
MIN_RAM = max(25, int(os.getenv('CPU_EMBED_MIN_PHYSICAL_MB', '96')))
BACKEND = 'onnx-cpu'


def physical_ram_mib():
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) // 1024
    return 0


def retrieve(query, k):
    if not isinstance(query, str) or not query.strip() or len(query) > 4000:
        raise ValueError('Invalid query (1–4000 characters)')
    if type(k) is not int or not 1 <= k <= 4:
        raise ValueError('k must be 1–4')
    if not LOCK.acquire(blocking=False):
        raise RuntimeError('CPU fallback already busy')
    try:
        records = memory_records()[:MAX_RECORDS]
        entries = [(hashlib.sha256(r['text'].encode()).hexdigest(), r) for r in records]
        current = {key for key, _ in entries}
        for key in set(CACHE) - current:
            del CACHE[key]
        if not entries:
            return {'backend': 'none', 'npu_executed': False, 'cpu_executed': False, 'items': [],
                    'indexed_records': 0, 'total_records': 0}
        if physical_ram_mib() < MIN_RAM:
            raise RuntimeError('Too little available physical RAM for CPU embeddings')
        pending = dict((key, r['text']) for key, r in entries if key not in CACHE)
        # Incremental batches: repeated lookups fill larger indexes instead of repeatedly
        # timing out rebuilding the entire corpus. Only completed vectors enter the cache.
        payload = {'query': query, 'pending': list(pending.items())[:16]}
        start = time.monotonic()
        try:
            done = subprocess.run([sys.executable, str(HERE / 'infer.py'), str(MODEL_DIR),
                                   str(start + LIMIT - 1)], input=json.dumps(payload), text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=LIMIT, check=True)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError('CPU embedding time budget exceeded') from exc
        except subprocess.CalledProcessError as exc:
            raise RuntimeError('Local CPU embedding process failed (exit %d)' % exc.returncode) from exc
        result = json.loads(done.stdout)
        vec = result['query']
        if len(vec) != 384 or any(not math.isfinite(v) for v in vec):
            raise RuntimeError('Invalid CPU query vector')
        for key, v in result['vectors'].items():
            if key in pending and len(v) == 384 and all(math.isfinite(x) for x in v):
                CACHE[key] = v
        matches = []
        indexed = 0
        for key, r in entries:
            if key not in CACHE:
                continue
            indexed += 1
            score = sum(x*y for x, y in zip(vec, CACHE[key]))
            if score >= .55:
                matches.append({'score': round(score, 4), 'text': r['text'][:800], 'source': r['source']})
        matches.sort(key=lambda r: r['score'], reverse=True)
        return {'backend': BACKEND, 'npu_executed': False, 'cpu_executed': True, 'items': matches[:k],
                'indexed_records': indexed, 'total_records': len(entries),
                'elapsed_ms': round(1000*(time.monotonic()-start))}
    finally:
        LOCK.release()


class Handler(BaseHTTPRequestHandler):
    timeout = 5
    def log_message(self, *args):
        pass  # do not log text, notes or auth
    def reply(self, code, data):
        body = json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        self.reply(200, {'alive': True, 'backend': BACKEND}) if self.path == '/healthz' else self.reply(404, {})
    def do_POST(self):
        if self.path != '/retrieve':
            self.reply(404, {}); return
        if len(KEY) < 24 or not hmac.compare_digest(self.headers.get('X-NPU-Token', '').encode(), KEY.encode()):
            self.reply(403, {'error': 'Forbidden'}); return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 2 <= size <= 65536:
                self.reply(413, {}); return
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError('Expected an object')
            result = retrieve(data.get('query'), data.get('k', 3))
        except (ValueError, TypeError, UnicodeError):
            self.reply(400, {'error': 'Invalid request'}); return
        except (RuntimeError, OSError) as exc:
            self.reply(503, {'error': str(exc)[:250], 'cpu_executed': False, 'npu_executed': False}); return
        self.reply(200, result)


if __name__ == '__main__':
    if len(KEY) < 24:
        raise SystemExit('Existing internal key required')
    ThreadingHTTPServer(('0.0.0.0', 8091), Handler).serve_forever()
