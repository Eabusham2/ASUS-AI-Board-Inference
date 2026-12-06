"""Real llama-server test of lazy_kv_clear.c.

Usage: python3 run_lazy_kv_test.py <dir with llama-server + libs> <model.gguf> <liblazykv.so>

Starts PrismML's llama-server at 65,536 context with Q4 KV twice, without and with
the shim, and checks that (1) the shim actually releases the KV cache's RAM right
after loading, (2) RAM grows as a conversation fills the cache, and (3) replies are
identical (temperature 0), i.e. the cache contents are unchanged.
"""
import json, os, subprocess, sys, time, urllib.request
from pathlib import Path

BIN, MODEL, SHIM = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
MIB = 1024 * 1024


def anon_mib(pid):
    for line in Path(f'/proc/{pid}/status').read_text().splitlines():
        if line.startswith('RssAnon:'):
            return int(line.split()[1]) // 1024
    raise RuntimeError('no RssAnon')


def chat(port, text, max_tokens):
    body = json.dumps({'messages': [{'role': 'user', 'content': text}], 'max_tokens': max_tokens,
                       'temperature': 0, 'seed': 1}).encode()
    req = urllib.request.Request(f'http://127.0.0.1:{port}/v1/chat/completions', data=body,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)['choices'][0]['message']['content']


def run(port, shim):
    env = dict(os.environ, LD_LIBRARY_PATH=str(BIN))
    if shim:
        env.update(LD_PRELOAD=shim, LAZY_KV_DEBUG='1')
    log = open(f'/tmp/lazykv_server_{port}.log', 'w')
    proc = subprocess.Popen([str(BIN / 'llama-server'), '-m', MODEL, '-ngl', '0', '-fa', 'on', '-c', '65536',
                             '-np', '1', '--cache-type-k', 'q4_0', '--cache-type-v', 'q4_0', '-t', '2',
                             '-b', '128', '-ub', '64', '--host', '127.0.0.1', '--port', str(port)],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(240):
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=2).read(); break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError('llama-server did not become healthy; see ' + log.name)
        time.sleep(1)
        loaded = anon_mib(proc.pid)
        reply = chat(port, 'Name three colors.', 24)
        chat(port, ' '.join(['The quick brown fox jumps over the lazy dog.'] * 600) + ' Summarize in 3 words.', 8)
        grown = anon_mib(proc.pid)
        return loaded, grown, reply
    finally:
        proc.terminate(); proc.wait(timeout=30)


base_loaded, base_grown, base_reply = run(18191, None)
lazy_loaded, lazy_grown, lazy_reply = run(18192, SHIM)
released = Path('/tmp/lazykv_server_18192.log').read_text().count('lazy_kv_clear: released')
print(f'without shim: {base_loaded} MiB after load, {base_grown} MiB after ~6k tokens')
print(f'with shim:    {lazy_loaded} MiB after load, {lazy_grown} MiB after ~6k tokens ({released} clears released)')
assert released >= 1, 'shim never released a buffer'
assert base_loaded - lazy_loaded >= 200, 'KV cache RAM was not released after load'
assert lazy_grown > lazy_loaded + 10, 'RAM did not grow as the conversation filled the cache'
assert lazy_grown < base_grown - 150, 'lazy cache used as much RAM as the full cache'
assert lazy_reply == base_reply, f'replies differ:\n{base_reply!r}\n{lazy_reply!r}'
print('PASS: KV cache grows with use; replies identical')
