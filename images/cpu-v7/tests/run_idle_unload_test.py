import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import supervisor


class IdleUnloadTest(unittest.TestCase):
    def tick(self, elapsed, requests=0, ready=True, used_pct=40):
        proc = Mock()
        proc.poll.return_value = None
        state = dict(supervisor.STATE, proc=proc, last_used=0, requests=requests)
        finish = KeyboardInterrupt()
        with (patch.object(supervisor, 'STATE', state),
              patch.object(supervisor, 'host_mem', return_value={'used_pct': used_pct, 'available_mib': 1500}),
              patch.object(supervisor, 'container_mem', return_value=None),
              patch.object(supervisor, 'is_ready', return_value=ready),
              patch.object(supervisor.time, 'monotonic', return_value=elapsed),
              patch.object(supervisor.time, 'sleep', side_effect=finish),
              patch.object(supervisor, 'stop_model') as stop,
              patch.object(supervisor, 'snapshot')):
            with self.assertRaises(KeyboardInterrupt):
                supervisor.watchdog()
            return stop.call_args.args[0] if stop.called else None

    def test_600_seconds_idle_without_interrupting_generation(self):
        self.assertEqual(supervisor.IDLE_SECONDS, 600)
        self.assertIsNone(self.tick(599.99))
        self.assertIn('idle for 600 sec', self.tick(600))
        self.assertIsNone(self.tick(660, requests=1))
        self.assertIsNone(self.tick(660, ready=False))

    def test_emergency_path_is_not_delayed(self):
        self.assertIn('host RAM usage', self.tick(1, requests=1, used_pct=99))


if __name__ == '__main__':
    unittest.main()
