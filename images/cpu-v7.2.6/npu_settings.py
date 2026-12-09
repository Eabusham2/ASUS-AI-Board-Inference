"""Persistent NPU retrieval switch and a bounded, read-only embedding benchmark."""
from contextlib import contextmanager
import copy
import http.client
import json
import math
import os
from pathlib import Path
import socket
import statistics
import tempfile
import threading
import time
from urllib.parse import urlsplit


TEXTS = (
    'What time does the library close on Saturday?',
    'Find the notes about restarting the home network after a power outage.',
    'Compare the advantages of wired Ethernet and wireless networking for a desktop computer.',
    'A calendar reminder should include the date, local time, location, and any preparation needed before the meeting.',
    'Which recipe uses tomatoes, beans, rice, and mild spices, and how many portions does it make?',
    'Explain how photosynthesis turns light into stored chemical energy, and why plants also need water and carbon dioxide.',
    'The project has three milestones: collect requirements, build a working prototype, and verify the finished result. Summarize the next action for each stage.',
    'A device works correctly over Ethernet but loses its connection over Wi-Fi. List the relevant observations to record before changing router settings, including signal strength, band, and whether other devices are affected.',
)
BUDGET_SECONDS = 60


class Cancelled(Exception):
    pass


class NPUControl:
    def __init__(self, core, state_dir=None):
        self.core = core
        self.path = Path(state_dir or os.environ.get('BONSAI_STATE_DIR', '/state')) / 'npu-settings.json'
        enabled = getattr(core, 'NPU_ENABLED', os.environ.get('BONSAI_NPU_ENABLED', 'true'))
        enabled = enabled if type(enabled) is bool else str(enabled).strip().lower() in ('true', '1', 'yes', 'on')
        self.defaults = {'enabled': enabled}
        self.settings = dict(self.defaults)
        self.error = ''
        self._job = 0
        self._event = threading.Event()
        self._connection = None
        self._io_lock = threading.Lock()
        self._thread = None
        self._started_at = None
        self._benchmark = self._empty_benchmark()
        try:
            self.settings = self._validate(json.loads(self.path.read_text(encoding='utf-8')))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, UnicodeError) as exc:
            self.error = 'Could not load NPU settings; using defaults: ' + str(exc)

    @staticmethod
    def _empty_benchmark():
        return {'running': False, 'phase': 'idle', 'completed': 0, 'total': len(TEXTS),
                'error': '', 'results': None, 'elapsed_seconds': 0, 'job_id': 0}

    @staticmethod
    def _validate(settings):
        if not isinstance(settings, dict) or set(settings) != {'enabled'} or type(settings['enabled']) is not bool:
            raise ValueError('NPU settings must contain enabled: true or false only')
        return dict(settings)

    @property
    def enabled(self):
        return self.settings['enabled']

    def benchmark_status(self):
        with self.core.LOCK:
            result = copy.deepcopy(self._benchmark)
            if result['running'] and self._started_at is not None:
                result['elapsed_seconds'] = round(time.monotonic() - self._started_at, 2)
            return result

    def status(self):
        with self.core.LOCK:
            state = self.core.STATE
            return {'settings': dict(self.settings), 'defaults': dict(self.defaults), 'error': self.error,
                    'busy': bool(state['requests'] or state['starting'] or state.get('benchmark_active')
                                 or state.get('npu_benchmark_active') or state.get('settings_changing')
                                 or state.get('stopping')),
                    'benchmark': self.benchmark_status()}

    def configure(self, settings):
        settings = self._validate(settings)
        with self.core.LOCK:
            if self.core.STATE.get('npu_benchmark_active'):
                raise RuntimeError('Stop the NPU speed test before changing its switch')
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                                 prefix='.npu-', suffix='.tmp', delete=False) as target:
                    temporary = Path(target.name)
                    json.dump(settings, target)
                    target.write('\n')
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            self.settings, self.error = settings, ''
            if self.enabled:
                self.core.STATE['npu_skip_until'] = 0.0
            return self.status()

    def _require_idle(self):
        state = self.core.STATE
        if (state['requests'] or state['starting'] or state.get('benchmark_active')
                or state.get('npu_benchmark_active') or state.get('settings_changing') or state.get('stopping')):
            raise RuntimeError('Wait for the current reply, model operation or speed test to finish')

    @contextmanager
    def direct_request(self):
        with self.core.LOCK:
            if not self.enabled:
                raise RuntimeError('NPU retrieval is off; enable it or run the separate NPU embedding speed test')
            self._require_idle()
            self.core.STATE['requests'] += 1
        try:
            proc = self.core.STATE['proc']
            if proc is not None and proc.poll() is None and not self.core.is_ready():
                raise RuntimeError('Wait for the model to finish loading before using the NPU')
            yield
        finally:
            with self.core.LOCK:
                self.core.STATE['requests'] -= 1
                self.core.STATE['last_used'] = time.monotonic()

    def start_benchmark(self):
        with self.core.LOCK:
            self._require_idle()
            emergency = getattr(self.core, 'EMERGENCY', None)
            generation = emergency.check_start() if emergency is not None else None
            self._job += 1
            job = self._job
            self._event = threading.Event()
            self._started_at = time.monotonic()
            self._benchmark = {**self._empty_benchmark(), 'running': True, 'phase': 'warmup', 'job_id': job}
            self.core.STATE['npu_benchmark_active'] = True
            self.core.STATE['requests'] += 1
            proc = self.core.STATE['proc']
        try:
            # A created process may still be loading after STATE.starting clears.
            # Reservation prevents another operation starting while health is read.
            if proc is not None and proc.poll() is None and not self.core.is_ready():
                raise RuntimeError('Wait for the model to finish loading before testing the NPU')
            with self.core.LOCK:
                if self._event.is_set():
                    raise RuntimeError(self._benchmark['error'] or 'NPU speed test cancelled')
                if emergency is not None:
                    emergency.check_start(generation)
                self._thread = threading.Thread(target=self._run, args=(job, generation, self._event), daemon=True)
                self._thread.start()
                return self.status()
        except Exception as exc:
            with self.core.LOCK:
                self.core.STATE['npu_benchmark_active'] = False
                self.core.STATE['requests'] -= 1
                self._benchmark.update(running=False, phase='cancelled' if self._event.is_set() else 'error', error=str(exc))
            raise

    def cancel_benchmark(self, reason='NPU speed test stopped', *, job=None, timeout=False):
        with self.core.LOCK:
            if not self._benchmark['running'] or (job is not None and job != self._job):
                return self.benchmark_status()
            self._event.set()
            self._benchmark.update(phase='cancelling', error=reason, timed_out=timeout)
        with self._io_lock:
            connection = self._connection
        if connection is not None:
            try:
                if connection.sock is not None:
                    connection.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
        return self.benchmark_status()

    def _check(self, event, generation, deadline):
        if event.is_set():
            raise Cancelled()
        if time.monotonic() >= deadline:
            raise TimeoutError('NPU embedding test reached its 60-second time limit')
        emergency = getattr(self.core, 'EMERGENCY', None)
        if emergency is not None:
            try:
                emergency.check_start(generation)
            except RuntimeError as exc:
                raise Cancelled(str(exc)) from exc

    def _embed(self, text, event, generation, deadline):
        self._check(event, generation, deadline)
        url = urlsplit(self.core.NPU_URL)
        if url.scheme not in ('http', 'https') or not url.hostname:
            raise RuntimeError('NPU service URL must use HTTP or HTTPS')
        cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
        connection = cls(url.hostname, url.port, timeout=max(0.1, min(10, deadline - time.monotonic())))
        with self._io_lock:
            self._connection = connection
        started = time.monotonic()
        try:
            self._check(event, generation, deadline)
            connection.connect()
            connection.auto_open = 0  # cancellation must not silently reconnect
            self._check(event, generation, deadline)
            connection.request('POST', url.path.rstrip('/') + '/embed', json.dumps({'text': text}),
                               {'Content-Type': 'application/json', 'X-NPU-Token': self.core.NPU_KEY})
            response = connection.getresponse()
            raw = response.read(1000001)
            if len(raw) > 1000000:
                raise RuntimeError('NPU service returned an oversized response')
            data = json.loads(raw)
            if response.status != 200:
                raise RuntimeError(str(data.get('error', 'NPU service HTTP ' + str(response.status))))
            vector = data.get('vector')
            if (data.get('backend') != 'synap-npu' or data.get('npu_executed') is not True
                    or not isinstance(vector, list) or not 16 <= len(vector) <= 8192
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in vector)):
                raise RuntimeError('NPU did not confirm a real SyNAP embedding')
            elapsed = (time.monotonic() - started) * 1000
            self._check(event, generation, deadline)
            with self.core.LOCK:
                self.core.STATE['npu_used_calls'] = self.core.STATE.get('npu_used_calls', 0) + 1
                self.core.STATE['npu_last_error'] = ''
                self.core.STATE['npu_skip_until'] = 0.0
            predict = data.get('last_predict_ms')
            if type(predict) not in (int, float) or not math.isfinite(predict) or predict < 0:
                predict = None
            return elapsed, predict
        finally:
            connection.close()
            with self._io_lock:
                if self._connection is connection:
                    self._connection = None

    def _run(self, job, generation, event):
        started = self._started_at
        deadline = started + BUDGET_SECONDS
        timer = threading.Timer(max(0.001, deadline - time.monotonic()), lambda: self.cancel_benchmark(
            'NPU embedding test reached its 60-second time limit', job=job, timeout=True))
        timer.daemon = True
        timer.start()
        samples, predicts = [], []
        try:
            warmup, _ = self._embed('Warm up the NPU text embedding model with this synthetic sentence.', event, generation, deadline)
            with self.core.LOCK:
                self._benchmark.update(phase='testing', warmup_ms=round(warmup, 2))
            for text in TEXTS:
                elapsed, predict = self._embed(text, event, generation, deadline)
                samples.append(elapsed)
                if predict is not None:
                    predicts.append(predict)
                with self.core.LOCK:
                    self._benchmark.update(completed=len(samples), elapsed_seconds=round(time.monotonic() - started, 2))
            self._check(event, generation, deadline)
            results = {'samples': len(samples), 'mean_ms': round(statistics.mean(samples), 2),
                       'median_ms': round(statistics.median(samples), 2), 'min_ms': round(min(samples), 2),
                       'max_ms': round(max(samples), 2), 'warmup_ms': round(warmup, 2),
                       'embeddings_per_second': round(1000 * len(samples) / max(sum(samples), 0.001), 2),
                       'mean_predict_ms': round(statistics.mean(predicts), 2) if predicts else None}
            with self.core.LOCK:
                self._check(event, generation, deadline)
                self._benchmark.update(phase='complete', results=results, error='')
        except Exception as exc:
            with self.core.LOCK:
                cancelled = event.is_set() or isinstance(exc, Cancelled)
                timed_out = self._benchmark.get('timed_out') or isinstance(exc, TimeoutError)
                phase = 'error' if timed_out else 'cancelled' if cancelled else 'unavailable' if not samples else 'error'
                message = self._benchmark.get('error') if cancelled else str(exc)
                self._benchmark.update(phase=phase, error=message or str(exc) or 'NPU speed test stopped')
        finally:
            timer.cancel()
            with self.core.LOCK:
                self._benchmark.update(running=False, elapsed_seconds=round(time.monotonic() - started, 2))
                self.core.STATE['npu_benchmark_active'] = False
                self.core.STATE['requests'] -= 1
                self.core.STATE['last_used'] = time.monotonic()
