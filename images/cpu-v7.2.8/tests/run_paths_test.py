"""Controller integration with disposable JSONL child processes; no inference."""
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import npu_paths


CHILD = r'''
import json, os, sys, time
if len(sys.argv) != 5 or sys.argv[1] != '--path' or sys.argv[3] != '--iterations':
    raise SystemExit(9)
path, iterations = sys.argv[2], int(sys.argv[4])
mode = os.environ.get('TEST_MODE', 'ok')
def emit(value):
    print(json.dumps(value), flush=True)
if mode == 'hang' or (path == 'unpack_scale' and mode == 'hang-fused'):
    emit({'event':'progress', 'path':path, 'completed':1, 'total':iterations, 'message':'fixture ready'})
    while True:
        time.sleep(0.1)
if mode == 'bad-progress':
    emit({'event':'progress', 'path':path, 'completed':2, 'total':1})
elif mode == 'oversized-line':
    print('x' * 65537, flush=True)
elif mode == 'oversized-output':
    for _ in range(2200):
        print('x' * 1024, flush=True)
else:
    emit({'event':'progress', 'path':path, 'completed':iterations, 'total':iterations})
result = {'event':'result', 'path':path, 'backend':'synap-tim-vx',
          'npu_executed':True, 'correct':True, 'passed':True, 'cpu_ms':2.0, 'npu_ms':1.0,
          'iterations':iterations,
          'environment':{'path':os.environ.get('BONSAI_NPU_PATHS'),
                         'preload':'LD_PRELOAD' in os.environ,
                         'stats':'BONSAI_NPU_STATS_FILE' in os.environ,
                         'marker':os.environ.get('TEST_MARKER')}}
if mode == 'cpu-pretend':
    result['npu_executed'] = False
elif mode == 'wrong-backend':
    result['backend'] = 'cpu-reference'
elif mode == 'invalid-timing':
    result['npu_ms'] = float('nan')
elif mode == 'zero-timing':
    result['npu_ms'] = 0.0
elif mode == 'overflow-speedup':
    result.update(cpu_ms=1e308, npu_ms=1e-308)
elif mode == 'false-nan':
    result.update(npu_executed=False, correct=False, passed=False, cpu_ms=float('nan'))
elif mode == 'false-infinity':
    result.update(npu_executed=False, correct=False, passed=False, details={'values':[float('inf')]})
elif mode == 'failed-device' or (path == 'unpack_scale' and mode == 'fail-fused'):
    result.update(npu_executed=False, correct=False, passed=False, error='Device unavailable')
emit(result)
if mode == 'duplicate-result':
    emit(result)
if mode in ('nonzero-success', 'failed-device'):
    raise SystemExit(7)
'''


class Emergency:
    def __init__(self):
        self.generation = 1

    def check_start(self, generation=None):
        if generation is not None and generation != self.generation:
            raise RuntimeError('Emergency generation changed')
        return self.generation


class PathsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.binary = self.root / 'bonsai-npu-path-test'
        self.binary.write_text('#!' + sys.executable + '\n' + CHILD)
        self.binary.chmod(0o700)
        (self.root / 'capabilities.json').write_text(json.dumps({'backend': 'fixture only'}))
        self.mode = 'ok'
        self.core = SimpleNamespace(LOCK=threading.RLock(),
                                    STATE=dict(proc=None, requests=0, starting=False, last_used=0),
                                    EMERGENCY=Emergency(), is_ready=Mock(return_value=True))
        self.core.stop_model = Mock(side_effect=lambda reason: self.core.STATE.update(proc=None))
        self.core.prism_env = Mock(side_effect=lambda: dict(os.environ,
            TEST_MODE=self.mode, TEST_MARKER='kept', LD_PRELOAD='/invalid/test/preload.so',
            BONSAI_NPU_PATHS='old-value', BONSAI_NPU_STATS_FILE='/invalid/test/stats.json'))
        self.control = npu_paths.NPUPaths(self.core, self.root / 'state', self.binary)
        self.addCleanup(self.stop_worker)

    def stop_worker(self):
        self.control.cancel_test('Test cleanup')
        if self.control._thread is not None:
            self.control._thread.join(timeout=4)
        process = self.control._process
        if process is not None and process.poll() is None:
            # Only this test's child, which the controller started in its own group.
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=2)

    def wait_for(self, predicate, message, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail(message)

    def finish(self, expected='complete'):
        self.control._thread.join(timeout=5)
        self.assertFalse(self.control._thread.is_alive(), 'Controller worker did not finish')
        status = self.control.test_status()
        self.assertEqual(status['phase'], expected, status)
        self.assertFalse(status['running'])
        self.assertFalse(self.core.STATE.get('npu_benchmark_active'))
        self.assertEqual(self.core.STATE['requests'], 0)
        self.assertIsNone(self.control._process)
        return status

    def test_saved_switches_validation_and_stable_environment_selection(self):
        self.assertEqual(self.control.settings, {key: key == 'prefill' for key in npu_paths.KEYS})
        result = self.control.configure({'sampling': True, 'unpack': True, 'prefill': True})
        self.assertEqual(self.control.enabled_csv(), 'prefill,unpack,sampling')
        self.assertFalse(result['busy'])
        self.core.stop_model.assert_called_once()
        loaded = npu_paths.NPUPaths(self.core, self.root / 'state', self.binary)
        self.assertEqual(loaded.settings, self.control.settings)
        before = self.control.path.read_bytes()
        for change in (None, [], {'other': True}, {'kv': 1}, {'sign': 'true'}, {'scale': None}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.control.configure(change)
        self.assertEqual(self.control.path.read_bytes(), before)
        self.control.configure({})
        self.core.stop_model.assert_called_once()

    def test_existing_prefill_off_preference_is_preserved(self):
        self.control.configure({'prefill': False})
        loaded = npu_paths.NPUPaths(self.core, self.root / 'state', self.binary)
        self.assertEqual(loaded.enabled_csv(), '')
        self.assertTrue(loaded.defaults['prefill'])

    def test_invalid_saved_settings_use_safe_defaults_and_can_be_repaired(self):
        self.control.path.parent.mkdir(parents=True)
        self.control.path.write_text('{invalid')
        loaded = npu_paths.NPUPaths(self.core, self.root / 'state', self.binary)
        self.assertTrue(loaded.error)
        self.assertFalse(any(loaded.settings.values()))
        loaded.configure({})
        self.assertFalse(loaded.error)
        self.assertEqual(json.loads(loaded.path.read_text()), loaded.settings)

    def test_busy_start_stop_settings_and_previous_worker_are_exclusive(self):
        for key in ('requests', 'starting', 'stopping', 'settings_changing', 'benchmark_active', 'npu_benchmark_active'):
            with self.subTest(key=key):
                self.core.STATE[key] = 1 if key == 'requests' else True
                with self.assertRaises(RuntimeError):
                    self.control.configure({'kv': True})
                with self.assertRaises(RuntimeError):
                    self.control.start_test(['kv'])
                self.core.STATE[key] = 0 if key == 'requests' else False
        self.control._process = Mock()
        self.control._process.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, 'previous NPU test process'):
            self.control.start_test(['prefill'])
        self.control._process = None
        self.assertFalse(self.control.path.exists())
        self.core.stop_model.assert_not_called()

    def test_startup_health_and_emergency_epoch_prevent_launch(self):
        self.core.STATE['proc'] = Mock()
        self.core.STATE['proc'].poll.return_value = None
        self.core.is_ready.return_value = False
        with patch.object(npu_paths.subprocess, 'Popen') as spawn:
            with self.assertRaisesRegex(RuntimeError, 'model startup'):
                self.control.configure({'sign': True})
            with self.assertRaisesRegex(RuntimeError, 'model load'):
                self.control.start_test(['sign'])
            spawn.assert_not_called()
        self.assertEqual(self.core.STATE['requests'], 0)
        self.assertFalse(self.core.STATE['npu_benchmark_active'])
        def change_generation():
            self.core.EMERGENCY.generation += 1
            return True
        self.core.is_ready.side_effect = change_generation
        with patch.object(npu_paths.subprocess, 'Popen') as spawn:
            with self.assertRaisesRegex(RuntimeError, 'Emergency generation changed'):
                self.control.start_test(['sign'])
            spawn.assert_not_called()
        self.assertEqual(self.core.STATE['requests'], 0)
        self.assertFalse(self.control.test_status()['running'])

    def test_invalid_path_selections_never_start_a_child(self):
        for paths in (None, [], (), ['unknown'], ['kv', 'kv'], [True], list(npu_paths.KEYS) * 2):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                self.control.start_test(paths)
        self.assertIsNone(self.control._thread)
        self.assertEqual(self.core.STATE['requests'], 0)

    def test_write_failure_does_not_change_effective_settings_or_unload_model(self):
        npu_paths.atomic_json(self.control.path, self.control.settings)
        before = self.control.path.read_bytes()
        with patch.object(npu_paths, 'atomic_json', side_effect=OSError('storage full')):
            with self.assertRaisesRegex(OSError, 'storage full'):
                self.control.configure({'prefill': False})
        self.assertEqual(self.control.path.read_bytes(), before)
        self.assertTrue(self.control.settings['prefill'])
        self.core.stop_model.assert_not_called()
        self.assertEqual(self.core.STATE['requests'], 0)
        self.assertFalse(self.core.STATE['settings_changing'])

    def test_stop_failure_rolls_back_saved_and_effective_settings(self):
        npu_paths.atomic_json(self.control.path, self.control.settings)
        before = self.control.path.read_bytes()
        self.core.stop_model.side_effect = RuntimeError('model did not stop')
        with self.assertRaisesRegex(RuntimeError, 'model did not stop'):
            self.control.configure({'prefill': False})
        self.assertEqual(self.control.path.read_bytes(), before)
        self.assertTrue(self.control.settings['prefill'])
        self.assertEqual(self.core.STATE['requests'], 0)

    def test_rollback_write_failure_still_restores_memory_and_reports_disk_error(self):
        original = npu_paths.atomic_json
        original(self.control.path, self.control.settings)
        self.core.stop_model.side_effect = RuntimeError('model did not stop')
        writes = []
        def writer(path, value):
            writes.append(dict(value))
            if len(writes) == 2:
                raise OSError('rollback storage full')
            original(path, value)
        with patch.object(npu_paths, 'atomic_json', side_effect=writer):
            with self.assertRaises((OSError, RuntimeError)):
                self.control.configure({'prefill': False})
        self.assertTrue(self.control.settings['prefill'])
        self.assertIn('rollback storage full', self.control.error)
        self.assertEqual(self.core.STATE['requests'], 0)

    def test_real_child_protocol_and_test_environment_without_changing_switches(self):
        self.control.start_test(['prefill', 'sampling'])
        result = self.finish()
        self.assertEqual(result['completed'], 2)
        self.assertEqual(result['progress'], 100)
        self.assertIsNone(result['limit_seconds'])
        self.assertEqual(self.control.settings, npu_paths.DEFAULTS)
        for key in ('prefill', 'sampling'):
            measured = result['results'][key]
            self.assertTrue(measured['npu_executed'] and measured['correct'] and measured['passed'])
            self.assertEqual(measured['speedup'], 2.0)
            self.assertEqual(measured['iterations'], 12)
            self.assertEqual(measured['environment'], {'path': key, 'preload': False, 'stats': False, 'marker': 'kept'})
        self.assertEqual(json.loads(self.control.report_path.read_text())['results'], result['results'])
        loaded = npu_paths.NPUPaths(self.core, self.root / 'state', self.binary)
        self.assertEqual(loaded.test_status()['results'], result['results'])
        self.assertFalse(loaded.test_status()['running'])

    def test_all_measures_fused_graph_separately_from_individual_paths(self):
        self.mode = 'fail-fused'
        self.control.start_test(list(npu_paths.KEYS))
        status = self.finish()
        self.assertEqual(status['completed'], 8)
        self.assertEqual(status['total'], 8)
        self.assertIn('7 of 8 tests passed; 1 failed', status['current_message'])
        self.assertEqual(set(status['results']), {*npu_paths.KEYS, 'unpack_scale'})
        self.assertTrue(all(status['results'][key]['passed'] for key in npu_paths.KEYS))
        fused = status['results']['unpack_scale']
        self.assertEqual(fused['environment']['path'], 'unpack,scale')
        self.assertFalse(fused['passed'])
        self.assertFalse(fused['npu_executed'])
        self.assertIn('Device unavailable', fused['error'])
        self.assertEqual(self.control.settings, npu_paths.DEFAULTS)
        self.assertNotIn('unpack_scale', self.control.settings)

    def test_combined_progress_counts_real_work_and_supports_cancellation(self):
        self.mode = 'hang-fused'
        self.control.start_test(['unpack', 'scale'])
        self.wait_for(lambda: self.control.test_status()['current_message'] == 'fixture ready',
                      'Fused check never started')
        status = self.control.test_status()
        self.assertEqual((status['current_path'], status['completed'], status['total']),
                         ('unpack_scale', 2, 3))
        self.assertAlmostEqual(status['progress'], 100 * (2 + 1/npu_paths.ITERATIONS) / 3)
        self.control.cancel_test()
        status = self.finish('cancelled')
        self.assertEqual(set(status['results']), {'unpack', 'scale'})

    def test_cpu_pretend_bad_events_and_failed_native_results_cannot_pass(self):
        cases = {'cpu-pretend': 'CPU fallback cannot pass', 'wrong-backend': 'identify the SyNAP backend',
                 'invalid-timing': 'nonfinite', 'zero-timing': 'invalid timing',
                 'false-nan': 'nonfinite', 'false-infinity': 'nonfinite',
                 'overflow-speedup': 'invalid', 'bad-progress': 'invalid progress',
                 'oversized-line': 'oversized', 'oversized-output': 'output exceeded',
                 'duplicate-result': 'more than one final result',
                 'nonzero-success': 'exited unsuccessfully', 'failed-device': 'Device unavailable'}
        for mode, message in cases.items():
            with self.subTest(mode=mode):
                self.mode = mode
                self.control.start_test(['activation'])
                result = self.finish()['results']['activation']
                self.assertFalse(result['passed'])
                self.assertIn(message, result['error'])
                self.assertFalse(result['npu_executed'])

    def test_no_overall_timeout_after_more_than_sixty_virtual_seconds(self):
        clock = SimpleNamespace(now=1000.0)
        fake_time = SimpleNamespace(monotonic=lambda: clock.now, time_ns=time.time_ns, sleep=time.sleep)
        consume = self.control._consume_event
        def advance_after_result(path, value):
            if value.get('event') == 'result':
                clock.now += 31
                self.assertEqual(self.core.STATE['requests'], 1)
                with self.assertRaises(RuntimeError):
                    self.control.configure({'kv': True})
            return consume(path, value)
        with patch.object(npu_paths, 'time', fake_time), patch.object(self.control, '_consume_event', side_effect=advance_after_result), \
                patch.object(npu_paths.threading, 'Timer', side_effect=AssertionError('No overall timer is permitted')):
            self.control.start_test(['prefill', 'scale', 'sampling'])
            result = self.finish()
        self.assertEqual(result['elapsed_seconds'], 93.0)
        self.assertEqual(result['completed'], 3)
        self.assertTrue(all(value['passed'] for value in result['results'].values()))

    def test_cancellation_kills_only_the_owned_process_group_and_reaps_child(self):
        self.mode = 'hang'
        self.control.start_test(['kv'])
        self.wait_for(lambda: self.control.test_status()['current_message'] == 'fixture ready', 'Child did not become ready')
        process = self.control._process
        self.assertIsNotNone(process)
        self.assertEqual(os.getpgid(process.pid), process.pid)
        real_killpg = os.killpg
        with patch.object(npu_paths.os, 'killpg', wraps=real_killpg) as kill:
            status = self.control.cancel_test('Emergency fixture stop')
            self.assertIn(status['phase'], ('cancelling', 'cancelled'))
            result = self.finish('cancelled')
        self.assertTrue(kill.called)
        self.assertTrue(all(call.args == (process.pid, signal.SIGKILL) for call in kill.call_args_list))
        self.assertEqual(process.returncode, -signal.SIGKILL)
        self.assertFalse(Path('/proc', str(process.pid)).exists(), 'Owned child was not reaped')
        self.assertEqual(result['error'], 'Emergency fixture stop')
        self.assertFalse(result['results'])

    def test_cancel_before_spawn_cannot_launch_a_child(self):
        environment = self.core.prism_env()
        def cancel_before_returning_environment():
            self.control.cancel_test('Cancelled before spawn')
            return environment
        self.core.prism_env.side_effect = cancel_before_returning_environment
        with patch.object(npu_paths.subprocess, 'Popen') as spawn:
            self.control.start_test(['sign'])
            result = self.finish('cancelled')
            spawn.assert_not_called()
        self.assertEqual(result['error'], 'Cancelled before spawn')

    def test_report_writes_are_serialized_so_old_job_cannot_overwrite_new_job(self):
        original = npu_paths.atomic_json
        writing_first, release_first, second_finished = threading.Event(), threading.Event(), threading.Event()
        writes = []
        first_thread = None
        consume = self.control._consume_event
        def writer(path, value):
            if path == self.control.report_path:
                if not writes:
                    writing_first.set()
                    if not release_first.wait(3):
                        raise AssertionError('First report was not released')
                writes.append(value['job_id'])
            original(path, value)
        def observe_second(path, value):
            if path == 'sampling' and value.get('event') == 'result':
                second_finished.set()
            return consume(path, value)
        try:
            with patch.object(npu_paths, 'atomic_json', side_effect=writer), \
                    patch.object(self.control, '_consume_event', side_effect=observe_second):
                self.control.start_test(['prefill'])
                first_thread = self.control._thread
                self.assertTrue(writing_first.wait(2))
                first_id = self.control.test_status()['job_id']
                self.assertFalse(self.control.test_status()['running'])
                self.control.start_test(['sampling'])
                second_id = self.control.test_status()['job_id']
                self.assertNotEqual(first_id, second_id)
                self.assertTrue(second_finished.wait(2))
                self.assertEqual(writes, [], 'A newer report bypassed the held report lock')
                release_first.set()
                self.finish()
                first_thread.join(timeout=2)
                self.assertFalse(first_thread.is_alive())
        finally:
            release_first.set()
            if first_thread is not None:
                first_thread.join(timeout=3)
        self.assertEqual(writes, [first_id, second_id])
        report = json.loads(self.control.report_path.read_text())
        self.assertEqual(report['job_id'], second_id)
        self.assertEqual(set(report['results']), {'sampling'})


if __name__ == '__main__':
    unittest.main()
