"""GEX_OFF_HOSTS covers every fetch once the app serves (defect 34, 2 Dec: a sandbox showed Yahoo, OCC, CFTC and
others ignoring it, because only 7 modules called hostswitch.check)."""
import inspect
import os
import socket
import unittest
import urllib.request
from unittest import mock

from feeds import hostswitch
from gexpro import server


class Install(unittest.TestCase):
    def setUp(self):
        self.real = socket.getaddrinfo
        self.addCleanup(setattr, socket, "getaddrinfo", self.real)

    def test_a_switched_off_host_is_refused_at_lookup_for_any_caller(self):
        self.assertTrue(hostswitch.install())
        self.assertFalse(hostswitch.install())                                   # once per process
        with mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": "api.nasdaq.com,query1.finance.yahoo.com"}):
            with self.assertRaisesRegex(OSError, "query1.finance.yahoo.com is switched off on this computer"):
                urllib.request.urlopen("https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX", timeout=5)
            with self.assertRaisesRegex(OSError, "api.nasdaq.com is switched off"):
                socket.getaddrinfo(b"API.NASDAQ.COM", 443)
            self.assertTrue(socket.getaddrinfo("127.0.0.1", 80))                 # anything else goes on as before

    def test_the_app_installs_it_when_it_serves(self):
        self.assertIn("hostswitch.install()", inspect.getsource(server.serve))


if __name__ == "__main__":
    unittest.main()
