"""Test shipped MiniLM via the real CPU HTTP worker, with only disposable notes."""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
import worker
import notes_reader
worker.KEY = 'test-token-local-only-not-personal'
before = lambda p: {f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in p.rglob('*') if f.is_file()}
with tempfile.TemporaryDirectory() as tmp:
    notes_reader.DATA = Path(tmp)
    folder = Path(tmp)/'notes'; folder.mkdir()
    server = ThreadingHTTPServer(('127.0.0.1', 0), worker.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(key=worker.KEY):
        client = HTTPConnection(*server.server_address, timeout=25)
        try:
            client.request('POST', '/retrieve', json.dumps({'query':'When does the library close on Saturdays?', 'k':3}),
                           {'X-NPU-Token':key,'Content-Type':'application/json'})
            r = client.getresponse()
            return r.status, json.loads(r.read())
        finally:
            client.close()
    try:
        assert post('not-the-key')[0] == 403
        code, empty = post()
        assert code == 200 and empty['backend'] == 'none' and empty['cpu_executed'] is False
        library = folder/'library.txt'
        library.write_text('The public library closes at 5 pm on Saturdays.')
        (folder/'fruit.txt').write_text('Bananas have yellow peels, while ripe strawberries are red.')
        (Path(tmp)/'memory.jsonl').write_text(json.dumps({'q':'What music is playing?', 'a':'The band is playing drums.'})+'\n')
        original = before(Path(tmp))
        code, d = post()
        assert code == 200 and d['backend'] == 'onnx-cpu' and d['cpu_executed'] is True and d['npu_executed'] is False, d
        assert d['total_records'] == d['indexed_records'] == 3 and d['items'][0]['source'] == 'note:library.txt'
        assert d['items'][0]['score'] > .7 and len(d['items']) == 1, d['items']
        assert before(Path(tmp)) == original, 'CPU must not write notes or native vectors'
        lengths = [len(v) for v in worker.CACHE.values()]
        assert lengths == [384, 384, 384]
        library.write_text('The public library closes at 6 pm on Saturdays.')
        code, second = post()
        assert code == 200 and '6 pm' in second['items'][0]['text'] and len(worker.CACHE)==3
        library.unlink()
        assert post()[1]['items'] == [] and len(worker.CACHE)==2
        with patch.object(worker, 'physical_ram_mib', return_value=20):
            code, error = post()
            assert code == 503 and not error['cpu_executed'] and not error['npu_executed']
        with patch.object(worker.subprocess, 'run', side_effect=worker.subprocess.TimeoutExpired('inference', worker.LIMIT)):
            assert post()[0] == 503
        assert worker.LOCK.acquire(blocking=False)
        try: assert post()[0] == 503
        finally: worker.LOCK.release()
        print('Real CPU-only MiniLM HTTP retrieval PASS: 384 dimensions, score %.4f; bounded exit, note edits/deletes, auth and RAM guards verified.' % d['items'][0]['score'])
    finally:
        server.shutdown(); server.server_close()
