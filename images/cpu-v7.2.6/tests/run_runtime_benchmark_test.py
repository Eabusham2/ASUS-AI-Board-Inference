"""Exercise the real benchmark transport against the pinned ARM64 runtime.

Usage: python3 run_runtime_benchmark_test.py <runtime bin dir> <small model.gguf>
The small model has no MTP head, so this verifies the off candidate's actual
template, SSE progress, complete token budget and decode timing contract.
"""
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import urllib.request

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE.parent / 'cpu-v7.2.5'))
sys.path.insert(0, str(HERE))
from mtp_benchmark import MTPBenchmark, aggregate_tps, validate_profile

BIN, MODEL = Path(sys.argv[1]), Path(sys.argv[2])
with socket.socket() as reservation:
    reservation.bind(('127.0.0.1', 0))
    port = reservation.getsockname()[1]
key = 'benchmark-ci-only-not-a-deployed-secret'
env = dict(os.environ, LD_LIBRARY_PATH=str(BIN))

with tempfile.TemporaryDirectory(prefix='bonsai-runtime-benchmark-') as directory:
    log_path = Path(directory) / 'server.log'
    with log_path.open('w') as output:
        process = subprocess.Popen([
            str(BIN / 'llama-server'), '-m', str(MODEL), '-ngl', '0',
            '-fa', 'on', '-c', '2048', '-np', '1', '--cache-type-k', 'q4_0',
            '--cache-type-v', 'q4_0', '--spec-type', 'none', '-t', '2',
            '-b', '128', '-ub', '64', '--host', '127.0.0.1', '--port', str(port),
            '--api-key', key,
        ], env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError('The real runtime exited during startup')
                try:
                    with urllib.request.urlopen('http://127.0.0.1:%d/health' % port, timeout=2) as response:
                        if response.status == 200:
                            break
                except OSError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError('The real runtime never became ready')

            core = SimpleNamespace(
                LOCK=threading.RLock(), STATE={'proc': process, 'benchmark_active': True},
                EMERGENCY=SimpleNamespace(check_start=lambda generation=None: 0),
                INFER_PORT=port, API_KEY=key,
            )
            benchmark = MTPBenchmark(core)
            benchmark._epoch = 0
            benchmark._deadline = time.monotonic() + 90
            benchmark._data['profile'] = validate_profile({'temperature': 0, 'thinking': False})
            result = {'label': 'Real runtime MTP off',
                      'settings': {'enabled': False, 'draft_max': 2, 'draft_min': 0,
                                   'probability_min': 0, 'sampling': 'greedy'}, 'samples': []}
            observed = []
            update = benchmark._update

            def observe(**values):
                current = values.get('current')
                if current:
                    observed.append(current['tokens_done'])
                update(**values)

            benchmark._update = observe
            benchmark._completion(result, 8, 'warmup', 0)
            samples = [benchmark._completion(result, 64, 'confirmation', prompt)
                       for prompt in (1, 2)]
            assert all(sample['predicted_n'] >= 64 for sample in samples)
            assert all(sample['draft_n'] == 0 and sample['tps'] > 0 for sample in samples)
            assert any(0 < count < 64 for count in observed), 'No native partial token progress was observed'
            expected = sum(sample['predicted_n'] - 1 for sample in samples) * 1000 / sum(
                sample['predicted_ms'] for sample in samples)
            assert math.isclose(aggregate_tps(samples), expected), 'Incorrect cumulative decode throughput'
            assert benchmark._data['current']['tokens_done'] >= 64
            print('PASS: real PrismML template, streamed progress, full samples, MTP off and decode timings')
        except Exception:
            print(log_path.read_text()[-12000:], file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
