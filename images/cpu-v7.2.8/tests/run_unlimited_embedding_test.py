"""Test the new embedding controller with virtual time and fake HTTP transport."""
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parents[1]
LEGACY = HERE.parent / 'cpu-v7.2.6'
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
from embedding_patch import patch as patch_embedding

SOURCE = (LEGACY / 'npu_settings.py').read_text()
JS = (LEGACY / 'npu_ui.js').read_text()
HTML = (LEGACY / 'npu_ui.html').read_text()
PATCHED = patch_embedding(SOURCE, JS, HTML)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Emergency:
    generation = 1

    def check_start(self, generation=None):
        if generation is not None and generation != self.generation:
            raise RuntimeError('Emergency generation changed')
        return self.generation


class FakeTransport:
    def __init__(self, clock):
        self.clock = clock
        self.connections = []
        self.requests = []
        self.plan = []
        self.entered = threading.Event()
        self.on_read = lambda: None

    def __call__(self, host, port, timeout):
        index = len(self.connections)
        mode = self.plan[index] if index < len(self.plan) else {}
        connection = FakeConnection(self, mode, host, port, timeout)
        self.connections.append(connection)
        return connection


class FakeConnection:
    def __init__(self, transport, mode, host, port, timeout):
        self.transport, self.mode = transport, mode
        self.host, self.port, self.timeout = host, port, timeout
        self.closed = False
        self.release = threading.Event()
        self.sock = SimpleNamespace(shutdown=Mock(side_effect=lambda _: self.release.set()))

    def connect(self):
        if 'connect_error' in self.mode:
            raise self.mode['connect_error']

    def request(self, method, path, body, headers):
        self.transport.requests.append((method, path, json.loads(body), headers))

    def getresponse(self):
        return SimpleNamespace(status=self.mode.get('status', 200), read=self.read)

    def read(self, limit):
        if self.mode.get('block'):
            self.transport.entered.set()
            if not self.release.wait(2):
                raise AssertionError('Cancellation did not shut down the blocked socket')
            # Cancellation must win even if an interrupted operation times out.
            raise TimeoutError('socket operation interrupted')
        if 'read_error' in self.mode:
            raise self.mode['read_error']
        self.transport.clock.advance(9)
        self.transport.on_read()
        result = self.mode.get('body', {'backend': 'synap-npu', 'npu_executed': True,
                                      'vector': [0.25] * 32, 'last_predict_ms': 12.5})
        return json.dumps(result).encode()[:limit]

    def close(self):
        self.closed = True
        self.release.set()


class UnlimitedEmbeddingTests(unittest.TestCase):
    def setUp(self):
        self.module = ModuleType('unlimited_npu_settings')
        exec(compile(PATCHED[0], 'npu_settings.py', 'exec'), self.module.__dict__)
        self.clock = Clock()
        self.module.time = self.clock
        self.timer = Mock(side_effect=AssertionError('An overall test timer must not be created'))
        self.module.threading = SimpleNamespace(Event=threading.Event, Lock=threading.Lock,
                                                Thread=threading.Thread, Timer=self.timer)
        self.core = SimpleNamespace(LOCK=threading.RLock(),
                                    STATE=dict(proc=None, requests=0, starting=False, last_used=0),
                                    EMERGENCY=Emergency(), NPU_ENABLED=False,
                                    NPU_URL='http://npu.invalid:8090', NPU_KEY='test-key')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.control = self.module.NPUControl(self.core, self.tmp.name)
        self.transport = FakeTransport(self.clock)
        connection_patch = patch.object(self.module.http.client, 'HTTPConnection', self.transport)
        connection_patch.start()
        self.addCleanup(connection_patch.stop)
        self.addCleanup(self.stop_thread)

    def stop_thread(self):
        self.control.cancel_benchmark()
        if self.control._thread is not None:
            self.control._thread.join(timeout=3)

    def finish(self, phase):
        self.control._thread.join(timeout=3)
        self.assertFalse(self.control._thread.is_alive(), 'Worker did not finish')
        result = self.control.benchmark_status()
        self.assertEqual(result['phase'], phase, result)
        self.assertFalse(result['running'])
        self.assertEqual(self.core.STATE['requests'], 0)
        self.assertFalse(self.core.STATE['npu_benchmark_active'])
        self.timer.assert_not_called()
        return result

    def test_all_eight_samples_complete_after_sixty_seconds_without_timer(self):
        self.control.start_benchmark()
        result = self.finish('complete')
        self.assertEqual(result['elapsed_seconds'], 81.0)
        self.assertEqual(result['completed'], 8)
        self.assertEqual(result['results']['samples'], 8)
        self.assertEqual(result['results']['mean_ms'], 9000.0)
        self.assertEqual(result['results']['warmup_ms'], 9000.0)
        self.assertEqual(result['results']['mean_predict_ms'], 12.5)
        self.assertEqual(len(self.transport.requests), 9)
        self.assertEqual([call[2]['text'] for call in self.transport.requests[1:]], list(self.module.TEXTS))
        self.assertTrue(all(method == 'POST' and path == '/embed' and headers['X-NPU-Token'] == 'test-key'
                            for method, path, _, headers in self.transport.requests))
        self.assertTrue(all(connection.timeout == 30 and connection.closed for connection in self.transport.connections))
        self.assertFalse(self.control.enabled, 'Testing must not enable retrieval')
        self.assertNotIn('BUDGET_SECONDS', self.module.__dict__)

    def test_cancel_still_shuts_down_socket_and_preserves_true_elapsed_time(self):
        self.transport.plan = [{'block': True}]
        self.control.start_benchmark()
        self.assertTrue(self.transport.entered.wait(1))
        self.clock.advance(67.25)
        status = self.control.benchmark_status()
        self.assertTrue(status['running'])
        self.assertEqual(status['elapsed_seconds'], 67.25)
        self.control.cancel_benchmark(job=self.control._job - 1)
        self.assertFalse(self.control._event.is_set(), 'A stale cancellation must not stop the current job')
        self.control.cancel_benchmark(reason='Stopped by user')
        self.transport.connections[0].sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        result = self.finish('cancelled')
        self.assertEqual(result['error'], 'Stopped by user')
        self.assertEqual(result['elapsed_seconds'], 67.25)
        self.assertIsNone(result['results'])

    def test_emergency_generation_stops_without_reporting_success(self):
        def emergency_after_second_sample():
            if len(self.transport.requests) == 4:
                self.core.EMERGENCY.generation += 1
        self.transport.on_read = emergency_after_second_sample
        self.control.start_benchmark()
        result = self.finish('cancelled')
        self.assertEqual(result['error'], 'Emergency generation changed')
        self.assertEqual(result['completed'], 2)
        self.assertIsNone(result['results'])

    def test_socket_timeout_is_a_network_error_not_an_overall_time_limit(self):
        self.transport.plan = [{'read_error': TimeoutError('no response')}]
        self.control.start_benchmark()
        result = self.finish('error')
        self.assertIn('network operation timed out', result['error'])
        self.assertIn('30-second socket timeout', result['error'])
        self.assertNotIn('60', result['error'])
        self.assertEqual(result['completed'], 0)
        self.assertIsNone(result['results'])

    def test_unavailable_service_and_partial_failure_remain_distinct(self):
        self.transport.plan = [{'connect_error': ConnectionRefusedError('NPU service refused connection')}]
        self.control.start_benchmark()
        result = self.finish('unavailable')
        self.assertEqual(result['error'], 'NPU service refused connection')
        self.transport.connections.clear()
        self.transport.requests.clear()
        self.transport.plan = [{}, {}, {'status': 503, 'body': {'error': 'NPU device unavailable'}}]
        self.control.start_benchmark()
        result = self.finish('error')
        self.assertEqual(result['error'], 'NPU device unavailable')
        self.assertEqual(result['completed'], 1)
        self.assertIsNone(result['results'])


class PatchTests(unittest.TestCase):
    def test_strict_anchors_and_no_client_timer_change(self):
        self.assertEqual(PATCHED[1], JS)
        self.assertIn('No overall time limit; Stop test cancels it.', PATCHED[2])
        self.assertNotIn('60-second', PATCHED[2])
        self.assertNotIn('threading.Timer', PATCHED[0])
        self.assertNotIn('deadline', PATCHED[0])
        self.assertNotIn('timed_out', PATCHED[0])
        for args in (PATCHED, (SOURCE.replace('BUDGET_SECONDS = 60', 'BUDGET_SECONDS = 61'), JS, HTML),
                     (SOURCE, JS, HTML.replace('with a 60-second limit', 'changed'))):
            with self.subTest(base=args[0][:50]):
                with self.assertRaises(ValueError):
                    patch_embedding(*args)


if __name__ == '__main__':
    unittest.main()
