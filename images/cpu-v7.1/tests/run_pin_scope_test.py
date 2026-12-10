import sys
import tempfile
import types
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.modules['supervisor'] = types.SimpleNamespace(Handler=BaseHTTPRequestHandler)
import authchat
import pin_store


class PinScopeTest(unittest.TestCase):
    def test_remote_failure_cannot_lock_lan_or_other_remote_ip(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pin_store, 'ITERATIONS', 1):
            store = pin_store.Store(tmp)
            for _ in range(5):
                self.assertEqual(store.authenticate('0000', '1.1.1.1', remote=True)[2], 401)
            self.assertEqual(store.authenticate('1140', '1.1.1.1', remote=True)[2], 429)
            for suffix in range(1, 38):
                self.assertEqual(store.authenticate('0000', f'8.8.4.{suffix}', remote=True)[2], 401)
            self.assertEqual(store.authenticate('1140', '8.8.8.8', remote=True)[2], 200)
            self.assertEqual(store.authenticate('1140', '1.1.1.1')[2], 200)
            for suffix in range(30):
                self.assertEqual(store.authenticate('0000', f'192.168.50.{suffix}')[2], 401)
            self.assertEqual(store.authenticate('1140', '192.168.50.50')[2], 429)
            self.assertEqual(store.authenticate('1140', '8.8.8.8', remote=True)[2], 200)

    def test_only_configured_local_proxy_can_assert_client_ip(self):
        g = object.__new__(authchat.Gateway)
        g.client_address = ('192.168.50.4', 123)
        g.headers = {'X-Bonsai-Remote-Client': '8.8.8.8'}
        with patch.object(authchat, 'REMOTE_PROXY_IP', '192.168.50.1'):
            self.assertEqual(g._pin_client(), ('192.168.50.4', False))
            g.client_address = ('192.168.50.1', 123)
            self.assertEqual(g._pin_client(), ('8.8.8.8', True))
            g.headers['X-Bonsai-Remote-Client'] = '192.168.50.23'
            self.assertEqual(g._pin_client(), ('192.168.50.23', True))
            g.headers['X-Bonsai-Remote-Client'] = '127.0.0.1'
            self.assertEqual(g._pin_client(), ('192.168.50.1', False))
            g.headers['X-Bonsai-Remote-Client'] = '8.8.8.8, 1.1.1.1'
            self.assertEqual(g._pin_client(), ('192.168.50.1', False))

    def test_failed_pin_post_does_not_write_access_log(self):
        g = object.__new__(authchat.Gateway)
        g.path = '/auth/login'
        g.command = 'POST'
        with patch.object(BaseHTTPRequestHandler, 'log_request') as log:
            for code in (400, 401, 403, 429, 500):
                g.log_request(code)
            log.assert_not_called()
            g.log_request(200)
            log.assert_called_once()


if __name__ == '__main__':
    unittest.main()
