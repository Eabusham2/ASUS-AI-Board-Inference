"""Deterministic benchmark orchestration and native SSE transport checks."""
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / 'cpu-v7.2.5')]
from mtp_benchmark import (MTPBenchmark, aggregate_tps, coarse_candidates,
                           decode_sample, settings_key, validate_profile)
from mtp_settings import DEFAULTS


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Process:
    def poll(self):
        return None


class Config:
    def __init__(self):
        self.settings = dict(DEFAULTS)
        self.saved = []

    def save(self, settings):
        self.settings = dict(settings)
        self.saved.append(dict(settings))


def make_core(clock):
    core = SimpleNamespace(LOCK=threading.RLock(), INFER_PORT=8081,
                           API_KEY='unit-test-only-internal-key', MTP_CONFIG=Config())
    core.STATE = dict(proc=None, requests=0, starting=False, stopping=False,
                      settings_changing=False, benchmark_active=False,
                      npu_benchmark_active=False, mtp_test_settings=None, last_used=0)
    core.starts, core.stops = [], []
    emergency = SimpleNamespace(generation=0, blocked=False)

    def check_start(epoch=None):
        if emergency.blocked:
            raise RuntimeError('Available physical RAM is below the emergency floor')
        if epoch is not None and epoch != emergency.generation:
            raise RuntimeError('Model launch cancelled by an emergency stop')
        return emergency.generation
    emergency.check_start = check_start
    core.EMERGENCY = emergency

    def stop(reason):
        assert not core.LOCK._is_owned(), 'blocking stop must be outside supervisor LOCK'
        core.stops.append(reason)
        had_model = core.STATE['proc'] is not None
        core.STATE['proc'] = None
        return had_model

    def spawn(*, benchmark=False, emergency_generation=None):
        assert benchmark and core.STATE['benchmark_active'] and core.STATE['requests'] == 1
        check_start(emergency_generation)
        if core.MTP_BENCHMARK.cancelled:
            return False, 'cancelled'
        core.starts.append(dict(core.STATE['mtp_test_settings']))
        core.STATE['proc'] = Process()
        clock.advance(0.5)
        return True, 'started'
    core.stop_model, core.spawn_model = stop, spawn
    core.is_ready = lambda: True
    return core


class MeasuredBenchmark(MTPBenchmark):
    def __init__(self, core, clock, speed=None, hook=None):
        super().__init__(core, clock=clock, wall_clock=lambda: 1796790000 + clock())
        self.speed = speed or (lambda settings, stage, prompt, repeat: 10.0)
        self.hook = hook

    def _completion(self, result, count, stage, prompt_id, progress_base=0, progress_span=0, repeat=0):
        self._check(require_model=True)
        self._update(phase=stage, current={'label': result['label'], 'settings': result['settings'],
                                          'tokens_done': count, 'target_tokens': count, 'live_tps': None})
        if self.hook:
            self.hook(self, result, stage, prompt_id, repeat)
        self._check(require_model=True)
        rate = self.speed(result['settings'], stage, prompt_id, repeat)
        milliseconds = (count - 1) * 1000 / rate
        self._clock.advance(milliseconds / 1000 + 0.1)
        self._check(require_model=True)
        return {'stage': stage, 'prompt_id': prompt_id, 'predicted_n': count,
                'predicted_ms': milliseconds, 'tps': rate, 'prompt_ms': 100,
                'draft_n': count if result['settings']['enabled'] else 0,
                'draft_n_accepted': count // 2 if result['settings']['enabled'] else 0}


def run_benchmark(speed=None, hook=None):
    clock = Clock()
    core = make_core(clock)
    bench = MeasuredBenchmark(core, clock, speed, hook)
    core.MTP_BENCHMARK = bench
    bench.start({'thinking': False, 'temperature': 0.7})
    bench._thread.join(3)
    if bench._thread.is_alive():
        bench.cancel()
        raise AssertionError('fake benchmark did not finish')
    return core, bench


def fast_four(settings, stage, prompt, repeat):
    if not settings['enabled']:
        return 9.0
    if settings['draft_max'] == 4:
        return 14.0
    return 10.0 if settings == DEFAULTS else 9.0


class FakeSocket:
    def __init__(self):
        self.stopped = threading.Event()

    def settimeout(self, value):
        self.timeout = value

    def shutdown(self, how):
        self.stopped.set()


class Response:
    status = 200

    def __init__(self, content):
        self.body = io.BytesIO(content)

    def read(self, count):
        return self.body.read(count)

    def readline(self, count):
        return self.body.readline(count)


class Factory:
    def __init__(self, final=None, block=False):
        self.final = final
        self.block = block
        self.entered = threading.Event()
        self.requests = []

    def __call__(self, host, port, timeout):
        factory = self
        class Connection:
            def __init__(self):
                self.sock = FakeSocket()

            def connect(self):
                pass

            def request(self, method, path, body, headers):
                self.path = path
                factory.requests.append((path, json.loads(body), headers))

            def getresponse(self):
                if self.path == '/apply-template':
                    return Response(json.dumps({'prompt': 'rendered chat prompt'}).encode())
                if factory.block:
                    current_socket = self.sock
                    class BlockingResponse:
                        status = 200
                        def readline(self, count):
                            factory.entered.set()
                            if not current_socket.stopped.wait(2):
                                raise AssertionError('cancel did not wake the response read')
                            raise OSError('socket closed')
                    return BlockingResponse()
                partial = {'stop': False, 'tokens_predicted': 20}
                events = b': ping\n\n' + b'data: ' + json.dumps(partial).encode() + b'\n\n'
                events += b'data: ' + json.dumps(factory.final).encode() + b'\n\n'
                return Response(events)

            def close(self):
                self.sock.stopped.set()
        return Connection()


class BenchmarkTests(unittest.TestCase):
    def assert_restored(self, core, bench):
        self.assertEqual(core.MTP_CONFIG.saved, [])
        self.assertEqual(core.MTP_CONFIG.settings, DEFAULTS)
        self.assertFalse(core.STATE['benchmark_active'])
        self.assertEqual(core.STATE['requests'], 0)
        self.assertIsNone(core.STATE['mtp_test_settings'])
        self.assertIsNone(core.STATE['proc'])
        self.assertFalse(bench.status()['active'])

    def test_real_candidate_changes_and_confirmed_winner(self):
        core, bench = run_benchmark(fast_four)
        status = bench.status()
        self.assertEqual(status['phase'], 'completed', status)
        self.assertTrue(status['winner']['applied'])
        self.assertEqual(status['winner']['settings']['draft_max'], 4)
        self.assertAlmostEqual(status['winner']['gain_percent'], 40)
        self.assertEqual(len(core.MTP_CONFIG.saved), 1)
        self.assertGreater(len({settings_key(settings) for settings in core.starts}), 3)
        self.assertEqual(status['progress'], 100)
        self.assertTrue(all(type(row['samples']) is int for row in status['results']))
        self.assertTrue(all(row['samples'] == len(row['sample_details']) for row in status['results']))
        self.assertEqual(core.STATE['requests'], 0)
        self.assertIsNone(core.STATE['mtp_test_settings'])

    def test_tie_keeps_original(self):
        core, bench = run_benchmark()
        self.assertEqual(bench.status()['phase'], 'completed')
        self.assertFalse(bench.status()['winner']['applied'])
        self.assert_restored(core, bench)

    def test_inconsistent_prompts_keep_original(self):
        def rates(settings, stage, prompt, repeat):
            if settings['enabled'] and settings['draft_max'] == 4:
                return 14 if stage != 'confirmation' or prompt == 1 else 8
            return 10 if settings == DEFAULTS else 8
        core, bench = run_benchmark(rates)
        self.assert_restored(core, bench)

    def test_close_result_is_repeated_and_noise_does_not_win(self):
        def rates(settings, stage, prompt, repeat):
            if settings['enabled'] and settings['draft_max'] == 4:
                return 10.4 if repeat == 0 else 9.6
            return 10 if settings == DEFAULTS else 8
        core, bench = run_benchmark(rates)
        self.assert_restored(core, bench)
        self.assertTrue(any(len([s for s in row['sample_details'] if s['stage'] == 'confirmation']) > 2
                            for row in bench.status()['results']))

    def test_cancel_during_confirmation_never_saves_partial_winner(self):
        def hook(bench, result, stage, prompt, repeat):
            if stage == 'confirmation':
                bench.cancel()
        core, bench = run_benchmark(fast_four, hook)
        self.assertEqual(bench.status()['phase'], 'cancelled')
        self.assert_restored(core, bench)

    def test_deadline_no_partial_save(self):
        def hook(bench, result, stage, prompt, repeat):
            if stage == 'confirmation':
                bench._clock.advance(601)
        core, bench = run_benchmark(fast_four, hook)
        self.assertEqual(bench.status()['phase'], 'error')
        self.assertIn('budget', bench.status()['error'])
        self.assert_restored(core, bench)

    def test_emergency_epoch_change_prevents_apply(self):
        def hook(bench, result, stage, prompt, repeat):
            if stage == 'confirmation':
                bench.core.EMERGENCY.generation += 1
        core, bench = run_benchmark(fast_four, hook)
        self.assertIn('emergency', bench.status()['error'])
        self.assert_restored(core, bench)

    def test_model_crash_and_low_ram_abort_without_restart(self):
        for mode in ('crash', 'ram'):
            with self.subTest(mode=mode):
                def hook(bench, result, stage, prompt, repeat):
                    if stage == 'confirmation':
                        if mode == 'crash':
                            bench.core.STATE['proc'] = None
                        else:
                            bench.core.EMERGENCY.blocked = True
                core, bench = run_benchmark(fast_four, hook)
                self.assertEqual(bench.status()['phase'], 'error')
                self.assert_restored(core, bench)

    def test_cancel_at_final_stop_prevents_atomic_save(self):
        clock = Clock()
        core = make_core(clock)
        bench = MeasuredBenchmark(core, clock, fast_four)
        core.MTP_BENCHMARK = bench
        stop = core.stop_model
        def cancelling_stop(reason):
            stop(reason)
            if reason == 'MTP speed test finished':
                bench.cancel()
        core.stop_model = cancelling_stop
        bench.start({})
        bench._thread.join(3)
        self.assert_restored(core, bench)

    def test_cancel_after_commit_does_not_reopen_completed_job(self):
        core, bench = run_benchmark(fast_four)
        bench.cancel('Emergency stop after completion')
        self.assertEqual(bench.status()['phase'], 'completed')
        self.assertTrue(bench.status()['winner']['applied'])

    def test_busy_gates_and_profile_validation(self):
        clock = Clock()
        core = make_core(clock)
        bench = MTPBenchmark(core, clock=clock)
        for field in ('requests', 'starting', 'benchmark_active', 'npu_benchmark_active',
                      'settings_changing', 'stopping'):
            core.STATE[field] = True
            with self.assertRaises(RuntimeError):
                bench.start({})
            core.STATE[field] = 0 if field == 'requests' else False
        for value in (None, [], {'unknown': 1}, {'thinking': 1}, {'temperature': float('nan')},
                      {'seed': True}, {'top_k': 2.5}, {'top_p': 1.1}):
            with self.assertRaises(ValueError):
                validate_profile(value)

    def test_manual_model_load_is_not_interrupted(self):
        clock = Clock()
        core = make_core(clock)
        core.STATE['proc'] = Process()
        original_process = core.STATE['proc']
        def not_ready():
            self.assertFalse(core.LOCK._is_owned())
            self.assertTrue(core.STATE['benchmark_active'])
            return False
        core.is_ready = not_ready
        bench = MTPBenchmark(core, clock=clock)
        with self.assertRaises(RuntimeError):
            bench.start({})
        self.assertIs(core.STATE['proc'], original_process)
        self.assertEqual(core.stops, [])
        self.assertEqual(core.STATE['requests'], 0)
        self.assertFalse(core.STATE['benchmark_active'])

    def test_slow_device_reduces_breadth_or_keeps_original(self):
        core, bench = run_benchmark(lambda *args: 0.7)
        self.assert_restored(core, bench)
        self.assertLessEqual(len(bench.status()['results']), 3)
        self.assertLessEqual(bench.status()['elapsed_seconds'], 600)

    def test_aggregation_uses_decode_steps_not_reported_rate(self):
        payload = {'stop': True, 'stop_type': 'limit', 'timings': {
            'predicted_n': 32, 'predicted_ms': 3100, 'predicted_per_second': 99999}}
        sample = decode_sample(payload, 32, False, 'screening', 0)
        self.assertEqual(sample['tps'], 10)
        self.assertAlmostEqual(aggregate_tps([sample, {**sample, 'predicted_ms': 6200}]), 62 / 9.3)
        for broken in ({**payload, 'stop': False}, {**payload, 'truncated': True},
                       {**payload, 'timings': {'predicted_n': 2, 'predicted_ms': 100}},
                       {**payload, 'timings': {'predicted_n': 32, 'predicted_ms': float('nan')}}):
            with self.assertRaises(RuntimeError):
                decode_sample(broken, 32, False, 'screening', 0)
        with self.assertRaises(RuntimeError):
            decode_sample(payload, 32, True, 'screening', 0)
        # The pinned runtime emits these counters whenever speculation is
        # enabled, even when confidence/minimum settings produced no drafts.
        no_drafts = {**payload, 'timings': {**payload['timings'],
                                           'draft_n': 0, 'draft_n_accepted': 0}}
        self.assertEqual(decode_sample(no_drafts, 32, True, 'screening', 0)['tps'], 10)
        with self.assertRaises(RuntimeError):
            decode_sample(no_drafts, 32, False, 'screening', 0)

    def test_native_template_sse_and_cumulative_progress(self):
        clock = Clock()
        core = make_core(clock)
        core.STATE['proc'] = Process()
        final = {'stop': True, 'stop_type': 'limit', 'tokens_predicted': 64,
                 'timings': {'predicted_n': 64, 'predicted_ms': 6300}}
        factory = Factory(final)
        bench = MTPBenchmark(core, clock=clock, connection_factory=factory)
        bench._deadline, bench._epoch = 600, 0
        bench._data['profile'] = validate_profile({'thinking': False})
        row = {'label': 'Off', 'settings': {**DEFAULTS, 'enabled': False}}
        sample = bench._completion(row, 64, 'screening', 0, 5, 10)
        self.assertEqual(sample['tps'], 10)
        self.assertEqual(bench.status()['current']['tokens_done'], 64)
        self.assertEqual(bench.status()['progress'], 15)
        template = factory.requests[0]
        self.assertEqual(template[0], '/apply-template')
        self.assertFalse(template[1]['chat_template_kwargs']['enable_thinking'])
        request = factory.requests[1]
        self.assertEqual(request[0], '/completion')
        self.assertFalse(request[1]['cache_prompt'])
        self.assertTrue(request[1]['ignore_eos'])
        self.assertEqual(request[1]['prompt'], 'rendered chat prompt')
        self.assertEqual(request[2]['Authorization'], 'Bearer ' + core.API_KEY)

    def test_cancel_and_hard_deadline_interrupt_socket(self):
        for timed_out in (False, True):
            with self.subTest(timed_out=timed_out):
                clock = Clock()
                core = make_core(clock)
                factory = Factory(block=True)
                bench = MTPBenchmark(core, clock=clock, connection_factory=factory)
                core.MTP_BENCHMARK = bench
                bench.start({})
                self.assertTrue(factory.entered.wait(2))
                if timed_out:
                    bench._timeout_job(bench._cancel)
                else:
                    bench.cancel()
                bench._thread.join(2)
                self.assertFalse(bench._thread.is_alive())
                self.assertEqual(bench.status()['phase'], 'error' if timed_out else 'cancelled')
                self.assert_restored(core, bench)

    def test_old_timer_cannot_cancel_current_job(self):
        clock = Clock()
        core = make_core(clock)
        bench = MTPBenchmark(core, clock=clock)
        bench._data['active'] = True
        bench._timeout_job(threading.Event())
        self.assertFalse(bench.cancelled)

    def test_disabled_candidates_are_deduplicated(self):
        candidates = coarse_candidates({**DEFAULTS, 'enabled': False, 'draft_max': 17})
        self.assertEqual(sum(not item['enabled'] for item in candidates), 1)
        self.assertEqual(len({settings_key(item) for item in candidates}), len(candidates))


if __name__ == '__main__':
    unittest.main(verbosity=2)
