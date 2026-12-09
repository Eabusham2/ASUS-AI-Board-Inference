"""Bounded, cancellable on-device comparison of real MTP launch configurations.

The pinned PrismML runtime disables per-request speculative options. Every
candidate therefore gets a real model reload. Saved settings change only after
complete confirmation; benchmark prompts never enter chats or NPU retrieval.
"""
from copy import deepcopy
from datetime import datetime, timezone
import http.client
import json
import math
import socket
import threading
import time

from mtp_settings import validate_settings


BUDGET_SECONDS = 600
SCREEN_MIN, SCREEN_MAX = 32, 96
CONFIRM_MIN, CONFIRM_MAX = 64, 192
WARMUP_TOKENS = 8
PROFILE_DEFAULTS = {
    'temperature': 1.0, 'top_p': 0.95, 'top_k': 20, 'min_p': 0.0,
    'repeat_penalty': 1.0, 'presence_penalty': 1.0, 'repeat_last_n': 64,
    'thinking': True, 'seed': 7319,
}
PROMPTS = (
    'Explain how a home Wi-Fi network carries information from a laptop to a '
    'website and back. Describe the roles of the access point, router, DNS, and '
    'internet connection. Include practical examples and explain why a device '
    'can have a strong wireless signal while a website still loads slowly.',
    'Write a detailed explanation for a curious beginner of how a small town '
    'collects, cleans, stores, and distributes drinking water. Discuss the '
    'different stages, why each is needed, and the trade-offs between storing '
    'more water and keeping it fresh. Use complete paragraphs and concrete examples.',
    'Write a clear Python function that groups timestamped events into sessions '
    'when consecutive events are at most thirty minutes apart. Explain how to '
    'handle unsorted input, empty input, and events with equal timestamps. Include '
    'the implementation and walk through a small example step by step.',
)


class BenchmarkCancelled(RuntimeError):
    pass


class BenchmarkTimeout(RuntimeError):
    pass


def validate_profile(value):
    if not isinstance(value, dict) or set(value) - set(PROFILE_DEFAULTS):
        raise ValueError('Unknown speed-test profile option')
    profile = {**PROFILE_DEFAULTS, **value}
    if type(profile['thinking']) is not bool:
        raise ValueError('Thinking must be true or false')
    bounds = {'temperature': (0, 2), 'top_p': (0, 1), 'top_k': (1, 200),
              'min_p': (0, 1), 'repeat_penalty': (1, 2),
              'presence_penalty': (0, 2), 'repeat_last_n': (1, 65536),
              'seed': (-1, 2147483647)}
    for key, (low, high) in bounds.items():
        number = profile[key]
        if (type(number) not in (int, float) or not math.isfinite(number)
                or not low <= number <= high):
            raise ValueError('Invalid speed-test profile option ' + key)
        if key in ('top_k', 'repeat_last_n', 'seed') and type(number) is not int:
            raise ValueError(key + ' must be a whole number')
    if profile['seed'] == -1:
        profile['seed'] = PROFILE_DEFAULTS['seed']
    return profile


def settings_key(settings):
    if not settings['enabled']:
        return ('off',)
    return tuple(settings[name] for name in sorted(settings))


def settings_label(settings):
    if not settings['enabled']:
        return 'MTP off'
    return 'Draft %d, %s, minimum %d, confidence %g' % (
        settings['draft_max'], settings['sampling'], settings['draft_min'],
        settings['probability_min'])


def coarse_candidates(original):
    candidates = [dict(original), {**original, 'enabled': False}]
    candidates.extend({**original, 'enabled': True, 'draft_max': count,
                       'draft_min': 0, 'probability_min': 0.0, 'sampling': 'greedy'}
                      for count in (1, 2, 4, 8))
    unique, seen = [], set()
    for candidate in candidates:
        candidate = validate_settings(candidate)
        key = settings_key(candidate)
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def decode_sample(payload, requested, enabled, stage, prompt_id):
    """Reject interrupted/short samples and use the pinned runtime's definition."""
    if not isinstance(payload, dict) or payload.get('stop') is not True:
        raise RuntimeError('The runtime did not finish the benchmark response')
    if payload.get('truncated') or payload.get('stop_type') != 'limit':
        raise RuntimeError('The benchmark response ended before its token limit')
    timings = payload.get('timings')
    if not isinstance(timings, dict):
        raise RuntimeError('The runtime did not return benchmark timings')
    count, milliseconds = timings.get('predicted_n'), timings.get('predicted_ms')
    if (type(count) is not int or not requested <= count <= requested + 32
            or type(milliseconds) not in (int, float)
            or not math.isfinite(milliseconds) or milliseconds <= 0):
        raise RuntimeError('The runtime returned incomplete or invalid benchmark timings')
    if enabled:
        draft, accepted = timings.get('draft_n'), timings.get('draft_n_accepted')
        if type(draft) is not int or type(accepted) is not int or not 0 <= accepted <= draft:
            raise RuntimeError('MTP was requested but the runtime did not report an active draft engine')
    else:
        if 'draft_n' in timings:
            raise RuntimeError('MTP off did not disable the runtime draft engine')
        draft = accepted = 0
    prompt_ms = timings.get('prompt_ms', 0)
    if type(prompt_ms) not in (int, float) or not math.isfinite(prompt_ms) or prompt_ms < 0:
        prompt_ms = 0
    return {'stage': stage, 'prompt_id': prompt_id, 'predicted_n': count,
            'predicted_ms': float(milliseconds),
            'tps': (count - 1) * 1000.0 / milliseconds,
            'prompt_ms': float(prompt_ms), 'draft_n': draft,
            'draft_n_accepted': accepted}


def aggregate_tps(samples):
    seconds = sum(sample['predicted_ms'] for sample in samples) / 1000.0
    return sum(sample['predicted_n'] - 1 for sample in samples) / seconds if seconds else 0.0


def confirmation_samples(result, prompt_id=None):
    return [sample for sample in result['samples'] if sample['stage'] == 'confirmation'
            and (prompt_id is None or sample['prompt_id'] == prompt_id)]


def choose_winner(results, original):
    """Only fully confirmed, consistent improvements of at least 3% can win."""
    current = next(result for result in results
                   if settings_key(result['settings']) == settings_key(original))
    required = (1, 2)
    if any(not confirmation_samples(current, prompt) for prompt in required):
        raise RuntimeError('The current settings were not completely confirmed')
    baseline = aggregate_tps(confirmation_samples(current))
    if baseline <= 0:
        raise RuntimeError('The baseline confirmation was invalid')
    confirmed = [result for result in results
                 if all(confirmation_samples(result, prompt) for prompt in required)]
    ranked = sorted(confirmed, key=lambda result: aggregate_tps(confirmation_samples(result)), reverse=True)
    for result in ranked:
        if result is current:
            continue
        score = aggregate_tps(confirmation_samples(result))
        gain = score / baseline - 1
        if gain < 0.03:
            continue
        ratios = []
        consistent = True
        for prompt in required:
            challenger = confirmation_samples(result, prompt)
            incumbent = confirmation_samples(current, prompt)
            ratios.append(aggregate_tps(challenger) / aggregate_tps(incumbent))
            if ratios[-1] <= 1.0:
                consistent = False
            # A close result which was repeated must improve in both paired runs.
            if len(challenger) > 1 and len(incumbent) > 1:
                if any(a['tps'] <= b['tps'] for a, b in zip(challenger, incumbent)):
                    consistent = False
        if consistent:
            return result, gain * 100.0, gain < 0.05 or max(ratios) - min(ratios) > 0.15
    return current, 0.0, False


class MTPBenchmark:
    def __init__(self, core, *, clock=None, wall_clock=None, connection_factory=None):
        self.core = core
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._connection_factory = connection_factory or http.client.HTTPConnection
        self._cancel = threading.Event()
        self._transport_lock = threading.Lock()
        self._socket = None
        self._thread = None
        self._deadline_timer = None
        self._timed_out = False
        self._reserved = False
        self._started = self._finished = None
        self._deadline = 0
        self._epoch = None
        self._prompt_cache = {}
        self._load_times = []
        self._cancel_reason = 'Cancelled'
        self._data = {'active': False, 'phase': 'idle', 'message': 'Ready to compare MTP settings',
                      'progress': 0, 'elapsed_seconds': 0, 'budget_seconds': BUDGET_SECONDS,
                      'current': None, 'results': [], 'winner': None, 'error': '',
                      'original': None, 'started_at': None, 'finished_at': None, 'profile': None}

    @property
    def active(self):
        return bool(self.core.STATE.get('benchmark_active', False))

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def _timestamp(self):
        return datetime.fromtimestamp(self._wall_clock(), timezone.utc).isoformat()

    def status(self):
        with self.core.LOCK:
            result = deepcopy(self._data)
            if self._started is not None:
                end = self._finished if self._finished is not None else self._clock()
                result['elapsed_seconds'] = round(max(0, end - self._started), 1)
            for candidate in result['results']:
                candidate['sample_details'] = candidate['samples']
                candidate['samples'] = len(candidate['samples'])
            return result

    def _update(self, **values):
        with self.core.LOCK:
            if 'progress' in values:
                values['progress'] = round(max(self._data['progress'], min(100, values['progress'])), 1)
            self._data.update(values)

    def start(self, profile):
        profile = validate_profile(profile)
        with self.core.LOCK:
            state = self.core.STATE
            if any(state.get(key) for key in ('requests', 'starting', 'benchmark_active',
                                              'npu_benchmark_active', 'settings_changing', 'stopping')):
                raise RuntimeError('Wait for the active reply, model load or other test to finish')
            epoch = self.core.EMERGENCY.check_start()
            original = validate_settings(dict(self.core.MTP_CONFIG.settings))
            self._cancel = threading.Event()
            self._cancel_reason = 'Cancelled'
            self._timed_out = False
            self._epoch = epoch
            self._started, self._finished = self._clock(), None
            self._deadline = self._started + BUDGET_SECONDS
            self._prompt_cache, self._load_times = {}, []
            self._reserved = True
            state['benchmark_active'] = True
            state['requests'] += 1
            state['last_used'] = self._clock()
            self._data = {'active': True, 'phase': 'starting',
                          'message': 'Preparing an adaptive comparison; current settings are preserved',
                          'progress': 0, 'elapsed_seconds': 0, 'budget_seconds': BUDGET_SECONDS,
                          'current': None, 'results': [], 'winner': None, 'error': '',
                          'original': original, 'started_at': self._timestamp(),
                          'finished_at': None, 'profile': profile}
            process = state['proc']
            was_running = process is not None and process.poll() is None
        try:
            # Popen has returned before the runtime finishes loading. Reserve
            # ownership first, then probe readiness without holding LOCK.
            if was_running and not self.core.is_ready():
                raise RuntimeError('Wait for the current model load to finish before starting a speed test')
            self._check()
            with self.core.LOCK:
                self._check()
                self._thread = threading.Thread(target=self._run, name='bonsai-mtp-test', daemon=True)
                self._deadline_timer = threading.Timer(max(0, self._deadline - self._clock()),
                                                      self._timeout_job, args=(self._cancel,))
                self._deadline_timer.daemon = True
                self._deadline_timer.start()
                self._thread.start()
        except Exception as exc:
            if self._deadline_timer is not None:
                self._deadline_timer.cancel()
            with self.core.LOCK:
                if self._reserved:
                    self.core.STATE['benchmark_active'] = False
                    self.core.STATE['requests'] -= 1
                    self._reserved = False
                self._finished = self._clock()
                self._data.update(active=False, phase='error', error=str(exc),
                                  message=str(exc), finished_at=self._timestamp())
            raise
        return self.status()

    def cancel(self, reason='Cancelled'):
        with self.core.LOCK:
            if not self._data['active']:
                return self.status()
            self._cancel_reason = str(reason)[:300]
            self._cancel.set()
            self._data.update(phase='cancelling', message=self._cancel_reason + '; restoring previous settings')
        self._interrupt_socket()
        return self.status()

    def _timeout_job(self, token):
        # A previous run's timer must never cancel a newly started run.
        with self.core.LOCK:
            if token is not self._cancel or not self._data['active']:
                return
            self._timed_out = True
            self._cancel_reason = 'The 10-minute speed-test budget was reached'
            self._cancel.set()
            self._data.update(phase='cancelling', message=self._cancel_reason + '; restoring previous settings')
        self._interrupt_socket()

    def _interrupt_socket(self):
        # shutdown wakes a blocking response read immediately. Never hold the
        # supervisor lock or wait for network I/O while cancelling a connection.
        with self._transport_lock:
            connection_socket = self._socket
        if connection_socket is not None:
            try:
                connection_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _check(self, require_model=False):
        if self._cancel.is_set():
            if self._timed_out:
                raise BenchmarkTimeout(self._cancel_reason)
            raise BenchmarkCancelled(self._cancel_reason)
        if self._clock() >= self._deadline:
            raise BenchmarkTimeout('The 10-minute test budget was reached; previous settings were kept')
        with self.core.LOCK:
            self.core.EMERGENCY.check_start(self._epoch)
            if require_model:
                process = self.core.STATE['proc']
                if process is None or process.poll() is not None:
                    raise RuntimeError('The model stopped during the speed test; previous settings were kept')

    def _open(self, path, payload):
        self._check(require_model=True)
        remaining = max(0.1, self._deadline - self._clock())
        connection = self._connection_factory('127.0.0.1', self.core.INFER_PORT,
                                              timeout=min(5.0, remaining))
        try:
            connection.connect()
            with self._transport_lock:
                self._socket = connection.sock
            self._check(require_model=True)
            connection.sock.settimeout(remaining)
            connection.request('POST', path, body=json.dumps(payload, allow_nan=False).encode('utf-8'),
                               headers={'Authorization': 'Bearer ' + self.core.API_KEY,
                                        'Content-Type': 'application/json', 'Connection': 'close'})
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError('The local runtime rejected the speed test (HTTP %s)' % response.status)
            return connection, response
        except Exception:
            connection.close()
            with self._transport_lock:
                self._socket = None
            self._check()
            raise

    def _close(self, connection):
        connection.close()
        with self._transport_lock:
            self._socket = None

    def _template(self, prompt_id):
        if prompt_id not in self._prompt_cache:
            connection, response = self._open('/apply-template', {
                'messages': [{'role': 'user', 'content': PROMPTS[prompt_id]}],
                'chat_template_kwargs': {'enable_thinking': self._data['profile']['thinking']},
            })
            try:
                raw = response.read(256 * 1024 + 1)
                self._check(require_model=True)
                if len(raw) > 256 * 1024:
                    raise RuntimeError('The benchmark chat template was unexpectedly large')
                data = json.loads(raw)
                if not isinstance(data, dict) or not isinstance(data.get('prompt'), str) or not data['prompt']:
                    raise RuntimeError('The local runtime did not return a chat template')
                self._prompt_cache[prompt_id] = data['prompt']
            finally:
                self._close(connection)
        return self._prompt_cache[prompt_id]

    def _completion(self, result, count, stage, prompt_id, progress_base=0, progress_span=0, repeat=0):
        self._check(require_model=True)
        profile = self._data['profile']
        payload = {key: value for key, value in profile.items() if key not in ('thinking', 'seed')}
        payload.update(prompt=self._template(prompt_id), n_predict=count, stream=True,
                       cache_prompt=False, ignore_eos=True, stop=[], return_progress=True,
                       timings_per_token=True, sse_ping_interval=1,
                       seed=(profile['seed'] + 104729 * prompt_id + 7919 * repeat) % 2147483647)
        self._update(phase=stage, current={'label': result['label'], 'settings': dict(result['settings']),
                                          'tokens_done': 0, 'target_tokens': count, 'live_tps': None},
                     message=('Warming up ' if stage == 'warmup' else 'Measuring ') + result['label'])
        connection, response = self._open('/completion', payload)
        final = None
        try:
            while True:
                self._check(require_model=True)
                line = response.readline(256 * 1024 + 1)
                self._check(require_model=True)
                if len(line) > 256 * 1024:
                    raise RuntimeError('The runtime returned an oversized benchmark event')
                if not line:
                    break
                if not line.startswith(b'data:'):
                    continue
                raw = line[5:].strip()
                if raw == b'[DONE]':
                    break
                event = json.loads(raw)
                if not isinstance(event, dict) or 'error' in event:
                    raise RuntimeError('The runtime could not complete the benchmark request')
                done = event.get('tokens_predicted', 0)
                if type(done) is not int or done < 0:
                    raise RuntimeError('The runtime returned an invalid benchmark token count')
                rate = None
                timings = event.get('timings', {})
                if isinstance(timings, dict):
                    number, milliseconds = timings.get('predicted_n'), timings.get('predicted_ms')
                    if (type(number) is int and number > 1 and type(milliseconds) in (int, float)
                            and math.isfinite(milliseconds) and milliseconds > 0):
                        rate = (number - 1) * 1000.0 / milliseconds
                self._update(current={'label': result['label'], 'settings': dict(result['settings']),
                                      'tokens_done': done, 'target_tokens': count, 'live_tps': rate},
                             progress=progress_base + progress_span * min(1, done / count))
                if event.get('stop') is True:
                    final = event
                    break
        finally:
            self._close(connection)
        self._check(require_model=True)
        return decode_sample(final, count, result['settings']['enabled'], stage, prompt_id)

    def _load(self, result):
        self._check()
        self._update(phase='loading', message='Loading ' + result['label'],
                     current={'label': result['label'], 'settings': dict(result['settings']),
                              'tokens_done': 0, 'target_tokens': 0, 'live_tps': None})
        began = self._clock()
        self.core.stop_model('MTP speed test: changing test configuration')
        self._check()
        with self.core.LOCK:
            process = self.core.STATE['proc']
            if self.core.STATE.get('stopping') or (process is not None and process.poll() is None):
                raise RuntimeError('The previous model has not stopped; speed test cancelled')
            self.core.STATE['mtp_test_settings'] = dict(result['settings'])
        ok, reason = self.core.spawn_model(benchmark=True, emergency_generation=self._epoch)
        if not ok:
            raise RuntimeError('Could not load test configuration: ' + str(reason))
        load_deadline = min(self._deadline, self._clock() + 120)
        while not self.core.is_ready():
            self._check(require_model=True)
            if self._clock() >= load_deadline:
                raise RuntimeError('The model was not ready within the speed-test startup limit')
            self._cancel.wait(0.2)
        self._check(require_model=True)
        self._load_times.append(max(0, self._clock() - began))
        self._completion(result, WARMUP_TOKENS, 'warmup', 0)

    def _record(self, result, sample):
        with self.core.LOCK:
            result['samples'].append(sample)
            field = 'screen_tps' if sample['stage'] == 'screening' else 'confirmation_tps'
            result[field] = aggregate_tps([item for item in result['samples'] if item['stage'] == sample['stage']])

    def _new_result(self, settings):
        label = ('Current settings (' + settings_label(settings) + ')'
                 if settings_key(settings) == settings_key(self._data['original']) else settings_label(settings))
        result = {'label': label, 'settings': dict(settings), 'screen_tps': None,
                  'confirmation_tps': None, 'error': '', 'samples': []}
        with self.core.LOCK:
            self._data['results'].append(result)
        return result

    def _rate_estimate(self):
        measured = [result['screen_tps'] for result in self._data['results'] if result['screen_tps']]
        return max(0.01, min(measured)) if measured else 1.0

    def _time_estimate(self, count, candidates, samples=1):
        load = max(self._load_times, default=8.0)
        prompts = [sample['prompt_ms'] / 1000 for result in self._data['results']
                   for sample in result['samples']]
        prompt = max(prompts, default=1.0)
        rate = self._rate_estimate()
        return candidates * (load + prompt + WARMUP_TOKENS / rate
                             + samples * (prompt + count / rate)) + 12

    def _remaining(self):
        return self._deadline - self._clock()

    def _run(self):
        applied = False
        try:
            original = self._data['original']
            candidates = coarse_candidates(original)
            seen = {settings_key(value) for value in candidates}
            screened = []
            screen_tokens, confirm_tokens = 48, CONFIRM_MIN
            cursor = 0
            refinements_added = False
            while cursor < len(candidates):
                if screened:
                    reserve = self._time_estimate(confirm_tokens, 3 if len(screened) > 1 else 2, samples=2)
                    screen_cost = self._time_estimate(screen_tokens, 1)
                    if self._remaining() < reserve + screen_cost:
                        if len(screened) >= 2:
                            break
                        minimum_reserve = self._time_estimate(CONFIRM_MIN, 2, samples=2)
                        if self._remaining() < minimum_reserve + screen_cost:
                            raise BenchmarkTimeout('Not enough time for reliable comparisons; previous settings were kept')
                result = self._new_result(candidates[cursor])
                self._load(result)
                sample = self._completion(result, screen_tokens, 'screening', 0,
                                          progress_base=4 + cursor * 5.5, progress_span=5.5)
                self._record(result, sample)
                screened.append(result)
                cursor += 1
                if cursor == 1:
                    rate = sample['tps']
                    screen_tokens = max(SCREEN_MIN, min(SCREEN_MAX, int(rate * 8) + 1))
                    confirm_tokens = max(CONFIRM_MIN, min(CONFIRM_MAX, int(rate * 15) + 1))
                if cursor == len(candidates) and not refinements_added:
                    refinements_added = True
                    enabled = [item for item in screened if item['settings']['enabled']]
                    if enabled:
                        best = max(enabled, key=lambda item: item['screen_tps'])['settings']
                        proposals = [{**best, 'probability_min': 0.5,
                                      'draft_min': min(2, best['draft_max'])},
                                     {**best, 'probability_min': 0.0, 'draft_min': 0,
                                      'sampling': 'probabilistic' if best['sampling'] == 'greedy' else 'greedy'}]
                        for candidate in proposals:
                            if settings_key(candidate) not in seen:
                                seen.add(settings_key(candidate))
                                candidates.append(candidate)
            if len(screened) < 2:
                raise BenchmarkTimeout('Too few configurations completed; previous settings were kept')

            ranked = sorted(screened, key=lambda item: item['screen_tps'], reverse=True)
            incumbent = screened[0]
            finalists = ranked[:2]
            if incumbent not in finalists:
                finalists.append(incumbent)
            if self._remaining() < self._time_estimate(confirm_tokens, len(finalists), samples=2):
                confirm_tokens = CONFIRM_MIN
            if self._remaining() < self._time_estimate(confirm_tokens, len(finalists), samples=2):
                challenger = next(item for item in ranked if item is not incumbent)
                finalists = [incumbent, challenger]
            if self._remaining() < self._time_estimate(confirm_tokens, len(finalists), samples=2):
                raise BenchmarkTimeout('Not enough time to confirm both finalists; previous settings were kept')
            self._update(progress=55, phase='confirming', message='Confirming finalists on two different prompts')
            total, completed = len(finalists) * 2, 0
            for result in reversed(finalists):
                self._load(result)
                for prompt in (1, 2):
                    sample = self._completion(result, confirm_tokens, 'confirmation', prompt,
                                              progress_base=55 + completed * 36 / total,
                                              progress_span=36 / total)
                    self._record(result, sample)
                    completed += 1

            selected, gain, repeat_needed = choose_winner(finalists, original)
            if selected is not incumbent and repeat_needed:
                if self._remaining() >= self._time_estimate(confirm_tokens, 2, samples=2):
                    self._update(phase='confirming', message='Repeating a close result before changing settings', progress=91)
                    repeat_done = 0
                    for result in (selected, incumbent):
                        self._load(result)
                        for prompt in (1, 2):
                            sample = self._completion(result, confirm_tokens, 'confirmation', prompt,
                                                      progress_base=91 + repeat_done * 1.5,
                                                      progress_span=1.5, repeat=1)
                            self._record(result, sample)
                            repeat_done += 1
                    selected, gain, _ = choose_winner([selected, incumbent], original)
                else:
                    selected, gain = incumbent, 0.0

            self._update(phase='applying', message='Finishing the comparison and saving its result', progress=98)
            # Stop outside LOCK, then atomically check cancellation/emergency
            # generation and save. No test candidate is ever persisted early.
            self.core.stop_model('MTP speed test finished')
            self._check()
            with self.core.LOCK:
                self._check()
                process = self.core.STATE['proc']
                if self.core.STATE.get('stopping') or (process is not None and process.poll() is None):
                    raise RuntimeError('The test model has not stopped; previous settings were kept')
                changed = settings_key(selected['settings']) != settings_key(original)
                if changed:
                    self.core.MTP_CONFIG.save(dict(selected['settings']))
                    applied = True
                winner = {'label': selected['label'], 'settings': dict(selected['settings']),
                          'tps': aggregate_tps(confirmation_samples(selected)),
                          'gain_percent': gain if changed else 0.0, 'applied': changed}
                self._data.update(winner=winner, active=False, phase='completed', progress=100,
                                  message=('Fastest confirmed settings saved; the next chat loads them'
                                           if changed else 'Current settings kept: no consistent improvement of at least 3%'))
        except Exception as exc:
            cancelled = not (isinstance(exc, BenchmarkTimeout) or self._timed_out) and (
                isinstance(exc, BenchmarkCancelled) or self._cancel.is_set())
            reason = self._cancel_reason if cancelled or self._timed_out else str(exc)
            with self.core.LOCK:
                current = self._data.get('current')
                if current:
                    for result in self._data['results']:
                        if result['label'] == current['label']:
                            result['error'] = reason
                self._data.update(active=False, phase='cancelled' if cancelled else 'error', error=reason,
                                  message=reason + '; previous MTP settings were kept', winner=None)
        finally:
            if self._deadline_timer is not None:
                self._deadline_timer.cancel()
            # No automatic restart: especially after a memory/emergency stop.
            try:
                self.core.stop_model('MTP speed test cleanup')
            except Exception as exc:
                with self.core.LOCK:
                    self._data['error'] = self._data['error'] or ('Could not unload test model: ' + str(exc))
            with self.core.LOCK:
                if not applied:
                    self.core.MTP_CONFIG.settings = dict(self._data['original'])
                self.core.STATE['mtp_test_settings'] = None
                self.core.STATE['benchmark_active'] = False
                if self._reserved:
                    self.core.STATE['requests'] = max(0, self.core.STATE['requests'] - 1)
                    self._reserved = False
                self.core.STATE['last_used'] = self._clock()
                self._finished = self._clock()
                self._data.update(active=False, current=None, finished_at=self._timestamp())
