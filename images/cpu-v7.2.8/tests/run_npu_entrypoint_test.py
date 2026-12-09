"""Check the startup privilege boundary with mocked device and OS calls only."""
from contextlib import ExitStack
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SOURCE = compile((Path(__file__).resolve().parents[1] / 'npu_entrypoint.py').read_text(),
                 'npu_entrypoint.py', 'exec')


class ExecReached(Exception):
    pass


class EntrypointTests(unittest.TestCase):
    def invoke(self, *, uid=0, mode=stat.S_IFCHR, device_error=None, failing=None):
        calls = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(os, 'geteuid', return_value=uid))
            device = stack.enter_context(patch.object(Path, 'stat',
                side_effect=device_error, return_value=SimpleNamespace(st_mode=mode)))
            warning = stack.enter_context(patch('builtins.print'))
            mocks = {}
            for name in ('chown', 'chmod', 'setgroups', 'setgid', 'setuid', 'execv'):
                def action(*args, name=name):
                    calls.append((name, args))
                    if name == failing:
                        raise PermissionError('fixture ' + name + ' denied')
                    if name == 'execv':
                        raise ExecReached()
                mocks[name] = stack.enter_context(patch.object(os, name, side_effect=action))
            expected = PermissionError if failing in {'setgroups', 'setgid', 'setuid'} else ExecReached
            with self.assertRaises(expected):
                exec(SOURCE, {'__name__': '__main__'})
        return calls, mocks, device, warning

    def test_root_grants_only_the_character_device_then_drops_uid_before_exec(self):
        calls, mocks, device, warning = self.invoke()
        self.assertEqual(calls, [
            ('chown', (Path('/dev/synap'), 0, 10001)),
            ('chmod', (Path('/dev/synap'), 0o660)),
            ('setgroups', ([],)), ('setgid', (10001,)), ('setuid', (10001,)),
            ('execv', ('/usr/bin/python3', ['/usr/bin/python3', '/app/authchat.py']))])
        device.assert_called_once_with()
        warning.assert_not_called()

    def test_missing_or_non_character_device_still_starts_cpu_service_without_privileges(self):
        for options in ({'device_error': FileNotFoundError('no device')}, {'mode': stat.S_IFREG}):
            with self.subTest(options=options):
                calls, mocks, device, warning = self.invoke(**options)
                mocks['chown'].assert_not_called()
                mocks['chmod'].assert_not_called()
                self.assertEqual([name for name, _ in calls], ['setgroups', 'setgid', 'setuid', 'execv'])
                self.assertIn('Native NPU access unavailable', warning.call_args.args[0])

    def test_device_permission_failure_is_reported_and_does_not_keep_root(self):
        calls, mocks, device, warning = self.invoke(failing='chown')
        mocks['chmod'].assert_not_called()
        self.assertEqual([name for name, _ in calls], ['chown', 'setgroups', 'setgid', 'setuid', 'execv'])
        self.assertIn('fixture chown denied', warning.call_args.args[0])

    def test_non_root_does_not_modify_device_or_credentials(self):
        calls, mocks, device, warning = self.invoke(uid=10001)
        self.assertEqual([name for name, _ in calls], ['execv'])
        device.assert_not_called()
        warning.assert_not_called()

    def test_failed_privilege_drop_never_executes_the_app_as_root(self):
        for name in ('setgroups', 'setgid', 'setuid'):
            with self.subTest(operation=name):
                calls, mocks, device, warning = self.invoke(failing=name)
                mocks['execv'].assert_not_called()
                self.assertEqual(calls[-1][0], name)


if __name__ == '__main__':
    unittest.main()
