"""Saved native NPU routing preferences and cancellable on-board tensor tests.

The native bridge owns numerical checks, kernel selection and device execution.
This module never treats CPU fallback or a requested checkbox as NPU execution.
"""
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import threading
import time


PATHS = (
    {'id': 'prefill', 'label': 'Prefill matrix operations',
     'description': 'Eligible prompt matrix tiles; the transformer scheduler remains on the CPU.'},
    {'id': 'unpack', 'label': 'PQ2 weight unpacking',
     'description': 'Decode PQ2 rows, including eligible embedding lookups. Fused SIMD matrix-dot unpacking stays on the CPU.'},
    {'id': 'scale', 'label': 'Scale-factor broadcast',
     'description': 'Apply block scales during eligible PQ2 row decoding; fused SIMD matrix-dot scaling stays on the CPU.'},
    {'id': 'sign', 'label': 'Vector sign flips',
     'description': 'The model\'s marked sign-vector multiplications; unrelated multiplications are excluded.'},
    {'id': 'activation', 'label': 'Nonlinear activations',
     'description': 'Eligible activation kernels, including the fused gated activation where supported.'},
    {'id': 'kv', 'label': 'Q4 KV-cache row updates',
     'description': 'Packed cache-row updates. Exact quantization, indexing and cache allocation stay on the CPU.'},
    {'id': 'sampling', 'label': 'Token selection',
     'description': 'Argmax and softmax acceleration; top-p ordering, cumulative selection and randomness stay on the CPU.'},
)
KEYS = tuple(item['id'] for item in PATHS)
DEFAULTS = {key: key == 'prefill' for key in KEYS}
ITERATIONS = 12
MAX_LINE_BYTES = 65536
MAX_OUTPUT_BYTES = 2 * 1024 * 1024


def validate_settings(value):
    if not isinstance(value, dict) or set(value) != set(KEYS):
        raise ValueError('Expected one on/off value for each native NPU path')
    if any(type(enabled) is not bool for enabled in value.values()):
        raise ValueError('NPU path switches must be true or false')
    return {key: value[key] for key in KEYS}


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.npu-paths-', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            json.dump(value, output, allow_nan=False)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_json(path, maximum=131072):
    with path.open('rb') as source:
        raw = source.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError('NPU metadata exceeded its size limit')
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('NPU metadata must be a JSON object')
    return value


class TestCancelled(RuntimeError):
    pass


class NPUPaths:
    def __init__(self, core, state_dir=None, binary=None):
        self.core = core
        root = Path(state_dir or os.environ.get('BONSAI_STATE_DIR', '/state'))
        self.path = root / 'npu-paths.json'
        self.report_path = root / 'npu-path-tests.json'
        self.stats_path = root / 'npu-live.json'
        self.binary = Path(binary or os.environ.get('BONSAI_NPU_TEST_BIN',
                                                   '/opt/bonsai-npu/bonsai-npu-path-test'))
        self.capabilities_path = self.binary.parent / 'capabilities.json'
        self.settings = dict(DEFAULTS)
        self.defaults = dict(DEFAULTS)
        self.error = ''
        self._event = threading.Event()
        self._process = None
        self._thread = None
        self._report_lock = threading.Lock()
        self._started = None
        self._finished = None
        self._generation = None
        self._cancel_reason = 'NPU path test cancelled'
        self._test = self._empty_test()
        try:
            self.settings = validate_settings(read_json(self.path))
        except FileNotFoundError:
            pass
        except (ValueError, TypeError, OSError, UnicodeError) as exc:
            self.settings = dict.fromkeys(KEYS, False)
            self.error = 'Could not load NPU path settings; all paths are off: ' + str(exc)
        try:
            report = read_json(self.report_path)
            if isinstance(report.get('results'), dict):
                # Reload useful last results, never a stale running flag.
                self._test.update({key: report[key] for key in self._test
                                   if key in report and key not in ('running', 'current_path')})
                self._test.update(running=False, current_path=None)
        except (ValueError, TypeError, OSError, UnicodeError):
            pass

    @staticmethod
    def _empty_test():
        return {'running': False, 'job_id': 0, 'phase': 'idle', 'progress': 0,
                'elapsed_seconds': 0, 'current_path': None, 'current_message': '',
                'completed': 0, 'total': 0, 'results': {}, 'error': '',
                'limit_seconds': None}

    def enabled_csv(self):
        with self.core.LOCK:
            return ','.join(key for key in KEYS if self.settings[key])

    def _native_info(self):
        installed = self.binary.is_file() and os.access(self.binary, os.X_OK)
        result = {'installed': installed, 'device_available': os.access('/dev/synap', os.R_OK | os.W_OK),
                  'capabilities': {}, 'error': ''}
        try:
            result['capabilities'] = read_json(self.capabilities_path, 65536)
        except FileNotFoundError:
            if installed:
                result['error'] = 'Native NPU build metadata is missing'
        except (OSError, ValueError, UnicodeError) as exc:
            result['error'] = 'Could not read native NPU build metadata: ' + str(exc)
        if not installed:
            result['error'] = 'Native NPU test executable is not installed in this image'
        return result

    def _telemetry(self):
        try:
            result = read_json(self.stats_path)
            if type(result.get('pid')) is not int or not isinstance(result.get('paths'), dict):
                raise ValueError('Invalid native NPU telemetry')
        except (OSError, ValueError, UnicodeError):
            return {'pid': None, 'live': False, 'paths': {}}
        with self.core.LOCK:
            process = self.core.STATE['proc']
            result['live'] = process is not None and process.poll() is None and result['pid'] == process.pid
        return result

    def test_status(self):
        with self.core.LOCK:
            result = deepcopy(self._test)
            if self._started is not None:
                result['elapsed_seconds'] = round((self._finished or time.monotonic()) - self._started, 2)
            return result

    def status(self):
        native, telemetry = self._native_info(), self._telemetry()
        with self.core.LOCK:
            state = self.core.STATE
            busy = any(state.get(key) for key in ('requests', 'starting', 'stopping',
                       'settings_changing', 'benchmark_active', 'npu_benchmark_active'))
            return {'settings': dict(self.settings), 'defaults': dict(self.defaults),
                    'paths': deepcopy(PATHS), 'busy': busy, 'error': self.error,
                    'native': native, 'telemetry': telemetry, 'test': self.test_status()}

    def _require_idle(self):
        if any(self.core.STATE.get(key) for key in ('requests', 'starting', 'stopping',
               'settings_changing', 'benchmark_active', 'npu_benchmark_active')):
            raise RuntimeError('Wait for the current reply, model operation or speed test to finish')
        if self._process is not None and self._process.poll() is None:
            raise RuntimeError('The previous NPU test process has not exited')

    def configure(self, changes):
        with self.core.LOCK:
            if not isinstance(changes, dict) or set(changes) - set(KEYS):
                raise ValueError('Unknown native NPU path')
            settings = validate_settings({**self.settings, **changes})
            unchanged = settings == self.settings and not self.error
            if not unchanged:
                self._require_idle()
                previous = dict(self.settings)
                process = self.core.STATE['proc']
                self.core.STATE['settings_changing'] = True
                self.core.STATE['requests'] += 1
        if unchanged:
            return self.status()
        try:
            if process is not None and process.poll() is None and not self.core.is_ready():
                raise RuntimeError('Wait for model startup before changing NPU paths')
            # A failed write must not unload a working model.
            atomic_json(self.path, settings)
            with self.core.LOCK:
                self.settings, self.error = settings, ''
            try:
                self.core.stop_model('Native NPU paths changed; reload on next chat')
            except (OSError, RuntimeError) as stop_error:
                with self.core.LOCK:
                    self.settings = previous
                try:
                    atomic_json(self.path, previous)
                except (OSError, ValueError) as restore_error:
                    with self.core.LOCK:
                        self.error = ('NPU path change was rejected; the previous settings remain active, '
                                      'but the saved file could not be restored: ' + str(restore_error))
                    raise RuntimeError(self.error) from stop_error
                raise
        finally:
            with self.core.LOCK:
                self.core.STATE['settings_changing'] = False
                self.core.STATE['requests'] -= 1
        return self.status()

    def start_test(self, paths):
        if (not isinstance(paths, list) or not paths or len(paths) > len(KEYS)
                or any(type(key) is not str or key not in KEYS for key in paths)
                or len(set(paths)) != len(paths)):
            raise ValueError('Select one or more distinct native NPU paths')
        # The live decoder builds a third graph when both switches are on.
        # Keep its test, progress and result separate from the seven preferences.
        plan = tuple(paths)
        if 'unpack' in plan and 'scale' in plan:
            plan += ('unpack_scale',)
        if not self.binary.is_file() or not os.access(self.binary, os.X_OK):
            raise RuntimeError('The native NPU tester is not installed')
        with self.core.LOCK:
            self._require_idle()
            self._generation = self.core.EMERGENCY.check_start()
            self._event = threading.Event()
            self._cancel_reason = 'NPU path test cancelled'
            self._started, self._finished = time.monotonic(), None
            previous_job = self._test.get('job_id', 0)
            next_job = max(time.time_ns() // 1000000, (previous_job if type(previous_job) is int else 0) + 1)
            self._test = {**self._empty_test(), 'running': True, 'job_id': next_job,
                          'phase': 'preparing', 'total': len(plan),
                          'current_message': 'Preparing on-board NPU tests; saved switches stay unchanged'}
            process = self.core.STATE['proc']
            self.core.STATE['npu_benchmark_active'] = True
            self.core.STATE['requests'] += 1
        try:
            if process is not None and process.poll() is None and not self.core.is_ready():
                raise RuntimeError('Wait for the current model load to finish before testing NPU paths')
            self._check()
            with self.core.LOCK:
                self._check()
                self._thread = threading.Thread(target=self._run, args=(plan,),
                                                name='bonsai-npu-path-test', daemon=True)
                self._thread.start()
        except Exception as exc:
            with self.core.LOCK:
                self.core.STATE['npu_benchmark_active'] = False
                self.core.STATE['requests'] -= 1
                self._finished = time.monotonic()
                self._test.update(running=False, phase='error', error=str(exc))
            raise
        return self.status()

    def cancel_test(self, reason='NPU path test cancelled'):
        with self.core.LOCK:
            if not self._test['running']:
                return self.test_status()
            self._cancel_reason = str(reason)[:300]
            self._event.set()
            self._test.update(phase='cancelling', current_message=self._cancel_reason)
            process = self._process
        # The process group was created here. Never accept or target a supplied PID.
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        return self.test_status()

    def _check(self):
        if self._event.is_set():
            raise TestCancelled(self._cancel_reason)
        self.core.EMERGENCY.check_start(self._generation)

    def _consume_event(self, path, value):
        if not isinstance(value, dict) or value.get('path') != path:
            return None
        # Python's JSON parser accepts NaN/Infinity by default. Never forward
        # those extensions to a browser or save an unserializable test report.
        try:
            json.dumps(value, allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise RuntimeError('The native tester returned nonfinite or invalid JSON data') from exc
        kind = value.get('event')
        if kind == 'progress':
            done, total = value.get('completed', 0), value.get('total', ITERATIONS)
            if type(done) is not int or type(total) is not int or not 0 <= done <= total or total < 1:
                raise RuntimeError('The native tester returned invalid progress')
            with self.core.LOCK:
                progress = 100 * (self._test['completed'] + done / total) / self._test['total']
                self._test.update(progress=max(self._test['progress'], min(99.9, progress)),
                                  current_message=str(value.get('message', 'Testing ' + path))[:400])
            return None
        if kind != 'result':
            return None
        if value.get('backend') != 'synap-tim-vx':
            raise RuntimeError('The native tester did not identify the SyNAP backend')
        if any(type(value.get(key)) is not bool for key in ('npu_executed', 'correct', 'passed')):
            raise RuntimeError('The native tester did not report hardware execution and correctness separately')
        if value['passed']:
            if not value['npu_executed'] or not value['correct']:
                raise RuntimeError('A CPU fallback cannot pass an NPU hardware test')
            for key in ('cpu_ms', 'npu_ms'):
                number = value.get(key)
                if type(number) not in (int, float) or not math.isfinite(number) or number <= 0:
                    raise RuntimeError('The native tester returned invalid timing data')
            speedup = value['cpu_ms'] / value['npu_ms']
            if not math.isfinite(speedup):
                raise RuntimeError('The native tester returned an invalid timing ratio')
            value = {**value, 'speedup': speedup}
        return value

    def _test_one(self, path):
        self._check()
        environment = self.core.prism_env()
        environment.pop('LD_PRELOAD', None)
        environment['BONSAI_NPU_PATHS'] = 'unpack,scale' if path == 'unpack_scale' else path
        environment.pop('BONSAI_NPU_STATS_FILE', None)
        with self.core.LOCK:
            self._check()
            process = subprocess.Popen([str(self.binary), '--path', path, '--iterations', str(ITERATIONS)],
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, start_new_session=True, env=environment)
            self._process = process
        pending, output_bytes, result, diagnostic = bytearray(), 0, None, []
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                eof = False
                while not eof:
                    self._check()
                    ready = selector.select(0.25)
                    if not ready:
                        continue
                    chunk = os.read(process.stdout.fileno(), 8192)
                    if not chunk:
                        eof = True
                    pending.extend(chunk)
                    output_bytes += len(chunk)
                    if output_bytes > MAX_OUTPUT_BYTES:
                        raise RuntimeError('Native NPU tester output exceeded its limit')
                    while b'\n' in pending or (eof and pending):
                        if b'\n' in pending:
                            line, _, tail = pending.partition(b'\n')
                            pending = bytearray(tail)
                        else:
                            line, pending = pending, bytearray()
                        if len(line) > MAX_LINE_BYTES:
                            raise RuntimeError('Native NPU tester returned an oversized event')
                        text = line.decode('utf-8', errors='replace').strip()
                        if not text:
                            continue
                        try:
                            data = json.loads(text)
                        except ValueError:
                            diagnostic.append(text[-500:])
                            diagnostic = diagnostic[-8:]
                            continue
                        event = self._consume_event(path, data)
                        if event is not None:
                            if result is not None:
                                raise RuntimeError('Native tester returned more than one final result')
                            result = event
                    if len(pending) > MAX_LINE_BYTES:
                        raise RuntimeError('Native NPU tester returned an unterminated oversized event')
            self._check()
            return_code = process.wait(timeout=2)
            if result is None:
                raise RuntimeError('Native NPU test did not return a result' +
                                   (': ' + ' | '.join(diagnostic)[-1600:] if diagnostic else ''))
            if return_code != 0 and result.get('passed'):
                raise RuntimeError('The native tester exited unsuccessfully after reporting success')
            return result
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=2)
            finally:
                process.stdout.close()
                with self.core.LOCK:
                    # Retain ownership if the kernel has not reaped the process.
                    if process.poll() is not None and self._process is process:
                        self._process = None

    def _run(self, paths):
        try:
            self.core.stop_model('NPU path tests: free model RAM for isolated measurements')
            self._check()
            with self.core.LOCK:
                process = self.core.STATE['proc']
                if self.core.STATE.get('stopping') or (process is not None and process.poll() is None):
                    raise RuntimeError('The model has not stopped; native tests cannot start')
            for path in paths:
                self._check()
                with self.core.LOCK:
                    self._test.update(phase='testing', current_path=path,
                                      current_message='Compiling and testing ' + path + ' on the NPU')
                try:
                    result = self._test_one(path)
                except TestCancelled:
                    raise
                except Exception as exc:
                    self._check()
                    result = {'event': 'result', 'path': path, 'backend': 'synap-tim-vx',
                              'npu_executed': False, 'correct': False, 'passed': False, 'error': str(exc)}
                with self.core.LOCK:
                    self._test['results'][path] = result
                    self._test['completed'] += 1
                    self._test['progress'] = 100 * self._test['completed'] / self._test['total']
                if self._process is not None and self._process.poll() is None:
                    raise RuntimeError('An NPU test process has not exited; further tests were stopped')
            self._check()
            with self.core.LOCK:
                self._check()
                passed = sum(result['passed'] for result in self._test['results'].values())
                total = self._test['total']
                unit = 'test' if total == 1 else 'tests'
                summary = f'{passed} of {total} {unit} passed'
                if passed < total:
                    summary += f'; {total - passed} failed'
                self._test.update(phase='complete', progress=100,
                                  current_message=summary + '. Saved switches are unchanged.')
        except Exception as exc:
            with self.core.LOCK:
                cancelled = self._event.is_set() or isinstance(exc, TestCancelled)
                self._test.update(phase='cancelled' if cancelled else 'error',
                                  error=self._cancel_reason if cancelled else str(exc))
        finally:
            # SIGKILL may be pending in the kernel. Keep the hardware reservation
            # and Stop button available until this owned worker really exits.
            process = self._process
            with self.core.LOCK:
                terminal_phase = self._test['phase']
            while process is not None and process.poll() is None:
                with self.core.LOCK:
                    self._test.update(phase='stopping', current_message='Waiting for the owned NPU test process to exit',
                                      error='NPU test process has not exited; further model work remains paused')
                time.sleep(0.25)
            if process is not None:
                with self.core.LOCK:
                    if self._process is process:
                        self._process = None
                    if self._test['phase'] == 'stopping':
                        self._test.update(phase='cancelled' if self._event.is_set() else terminal_phase,
                                          current_message='The owned NPU test process has exited')
            # Serialize report commits, but keep slow storage outside the model
            # lock. An older finishing job cannot overwrite a newer report.
            with self._report_lock:
                with self.core.LOCK:
                    self._finished = time.monotonic()
                    self._test.update(running=False, current_path=None)
                    self.core.STATE['npu_benchmark_active'] = False
                    self.core.STATE['requests'] -= 1
                    self.core.STATE['last_used'] = time.monotonic()
                    report = self.test_status()
                try:
                    atomic_json(self.report_path, report)
                except (OSError, ValueError) as exc:
                    with self.core.LOCK:
                        if self._test['job_id'] == report['job_id']:
                            self._test['error'] = self._test['error'] or 'Could not save the test report: ' + str(exc)
