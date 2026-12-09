"""Immediate model-only stop and an independent physical RAM floor."""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile


DEFAULTS = {'enabled': True, 'min_available_mib': 25}


def validate(settings):
    if not isinstance(settings, dict) or set(settings) != set(DEFAULTS):
        raise ValueError('Expected enabled and min_available_mib only')
    if type(settings['enabled']) is not bool:
        raise ValueError('Automatic emergency stop must be true or false')
    value = settings['min_available_mib']
    if type(value) is not int or not 1 <= value <= 65536:
        raise ValueError('Minimum available RAM must be a whole number from 1 to 65536 MiB')
    return dict(settings)


class EmergencyControl:
    def __init__(self, core, state_dir=None):
        self.core = core
        self.path = Path(state_dir or os.environ.get('BONSAI_STATE_DIR', '/state')) / 'emergency-settings.json'
        self.defaults = dict(DEFAULTS)
        self.settings = dict(DEFAULTS)
        self.error = ''
        self.generation = 0
        self.last_kill_reason = ''
        self._floor_triggered = False
        try:
            self.settings = validate(json.loads(self.path.read_text(encoding='utf-8')))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, UnicodeError) as exc:
            self.error = 'Could not load emergency settings; using defaults: ' + str(exc)

    def _below(self, mem):
        # MemAvailable is physical RAM. Never add swap or compressed swap credit.
        return self.settings['enabled'] and mem['available_mib'] < self.settings['min_available_mib']

    def status(self):
        with self.core.LOCK:
            mem = self.core.host_mem()
            proc = self.core.STATE['proc']
            return {'settings': dict(self.settings), 'defaults': dict(self.defaults),
                    'available_mib': mem['available_mib'], 'below_floor': self._below(mem),
                    'last_kill_reason': self.last_kill_reason, 'error': self.error,
                    'running': proc is not None and proc.poll() is None,
                    'starting': bool(self.core.STATE['starting'])}

    def configure(self, changes):
        with self.core.LOCK:
            if not isinstance(changes, dict) or set(changes) - set(DEFAULTS):
                raise ValueError('Unknown emergency setting; expected enabled or min_available_mib')
            settings = validate({**self.settings, **changes})
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                                 prefix='.emergency-', suffix='.tmp', delete=False) as target:
                    temporary = Path(target.name)
                    json.dump(settings, target, allow_nan=False)
                    target.write('\n')
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            self.settings = settings
            self.error = ''
            self._floor_triggered = False
            return self.status()

    def check_start(self, generation=None):
        """Used before and after startup preflight while the supervisor lock is held."""
        with self.core.LOCK:
            if generation is not None and generation != self.generation:
                raise RuntimeError('Model launch cancelled by an emergency stop')
            mem = self.core.host_mem()
            if self._below(mem):
                raise RuntimeError('Model start refused: %s MiB available physical RAM is below the %s MiB emergency floor'
                                   % (mem['available_mib'], self.settings['min_available_mib']))
            return self.generation

    def kill(self, reason='Emergency stop requested in Settings'):
        # Cancel tests before acquiring the supervisor lock to avoid lock inversion.
        for name, method in (('MTP_BENCHMARK', 'cancel'), ('NPU_CONTROL', 'cancel_benchmark')):
            benchmark = getattr(self.core, name, None)
            if benchmark is not None:
                try:
                    getattr(benchmark, method)(reason=reason)
                except Exception as exc:
                    # The launch generation below still invalidates pending tests.
                    self.core.log('Could not notify ' + name + ' of emergency stop: ' + str(exc))
        with self.core.LOCK:
            self.generation += 1  # also cancels retrieval/preflight that has no PID yet
            state = self.core.STATE
            cancelled_start = bool(state['starting'] or state['requests'])
            proc = state['proc']
            running = proc is not None and proc.poll() is None
            self.last_kill_reason = reason
            state['last_stop_reason'] = reason
            if running:
                self.core.log('EMERGENCY KILL BONSAI ONLY: ' + reason)
                try:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    self.error = 'Model has not exited after emergency stop: ' + str(exc)
                    state['last_error'] = self.error
                    # Keep ownership; never start another model over an un-reaped one.
                    raise RuntimeError(self.error) from exc
            if state['proc'] is proc:
                state['proc'] = None
            return {**self.status(), 'killed': running, 'cancelled_start': cancelled_start}

    def watchdog(self, mem):
        with self.core.LOCK:
            if not self._below(mem):
                self._floor_triggered = False
                return False
            proc = self.core.STATE['proc']
            running = proc is not None and proc.poll() is None
            if self._floor_triggered and not running and not self.core.STATE['starting']:
                return False
            self._floor_triggered = True
            reason = 'Available physical RAM %s MiB is below emergency floor %s MiB' % (
                mem['available_mib'], self.settings['min_available_mib'])
        self.kill(reason)
        return True
