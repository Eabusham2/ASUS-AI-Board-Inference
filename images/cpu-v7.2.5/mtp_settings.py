"""Persistent, validated MTP options for the pinned PrismML runtime."""
import json
import math
import os
from pathlib import Path
import tempfile


DEFAULTS = {
    'enabled': False, 'draft_max': 2, 'draft_min': 2,
    'probability_min': 0.0, 'sampling': 'probabilistic',
}


def validate_settings(settings):
    if not isinstance(settings, dict) or set(settings) != set(DEFAULTS):
        raise ValueError('Expected only enabled, draft_max, draft_min, probability_min and sampling')
    if type(settings['enabled']) is not bool:
        raise ValueError('MTP enabled must be true or false')
    if type(settings['draft_max']) is not int or not 1 <= settings['draft_max'] <= 64:
        raise ValueError('Maximum draft count must be an integer from 1 to 64')
    if type(settings['draft_min']) is not int or not 0 <= settings['draft_min'] <= settings['draft_max']:
        raise ValueError('Minimum draft count must be an integer from 0 to the maximum draft count')
    probability = settings['probability_min']
    if (type(probability) not in (int, float) or not 0 <= probability <= 1
            or not math.isfinite(probability)):
        raise ValueError('Minimum draft probability must be a finite number from 0 to 1')
    if settings['sampling'] not in ('greedy', 'probabilistic'):
        raise ValueError('Draft sampling must be greedy or probabilistic')
    return dict(settings)


def mtp_cli_args(settings):
    settings = validate_settings(settings)
    if not settings['enabled']:
        return ['--spec-type', 'none']
    return ['--spec-type', 'draft-mtp',
            '--spec-draft-n-max', str(settings['draft_max']),
            '--spec-draft-n-min', str(settings['draft_min']),
            '--spec-draft-p-min', str(settings['probability_min']),
            '--spec-draft-sampling', settings['sampling']]


def mtp_label(settings):
    return ('MTP off' if not settings['enabled'] else
            'MTP up to %d tokens (%s)' % (settings['draft_max'], settings['sampling']))


class MTPConfig:
    """Call save under the supervisor lock; disk and current settings change together."""

    def __init__(self, state_dir, environ=None):
        env = os.environ if environ is None else environ
        self.path = Path(state_dir) / 'mtp-settings.json'
        self.error = ''
        self.defaults = dict(DEFAULTS)
        try:
            enabled = env.get('BONSAI_MTP_ENABLED', 'false').strip().lower()
            if enabled not in ('true', 'false', '1', '0', 'on', 'off', 'yes', 'no'):
                raise ValueError('BONSAI_MTP_ENABLED must be true or false')
            self.defaults = validate_settings({
                'enabled': enabled in ('true', '1', 'on', 'yes'),
                'draft_max': int(env.get('BONSAI_MTP_DRAFT_MAX', '2')),
                'draft_min': int(env.get('BONSAI_MTP_DRAFT_MIN', '2')),
                'probability_min': float(env.get('BONSAI_MTP_PROBABILITY_MIN', '0')),
                'sampling': env.get('BONSAI_MTP_SAMPLING', 'probabilistic').strip().lower(),
            })
        except (ValueError, TypeError, OverflowError) as exc:
            self.error = 'Invalid MTP environment settings; using built-in defaults: ' + str(exc)
        self.settings = dict(self.defaults)
        try:
            with self.path.open(encoding='utf-8') as source:
                saved = json.load(source)
            self.settings = self.candidate(saved)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, UnicodeError) as exc:
            self.error = 'Could not load saved MTP settings; using defaults: ' + str(exc)

    def candidate(self, changes):
        if not isinstance(changes, dict) or set(changes) - set(DEFAULTS):
            raise ValueError('Unknown MTP setting; expected enabled, draft_max, draft_min, probability_min or sampling')
        return validate_settings({**self.settings, **changes})

    def save(self, settings):
        settings = validate_settings(settings)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             dir=self.path.parent, prefix='.mtp-',
                                             suffix='.tmp', delete=False) as target:
                temporary = Path(target.name)
                json.dump(settings, target, allow_nan=False, indent=2)
                target.write('\n')
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self.settings = settings
        self.error = ''
