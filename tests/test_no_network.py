"""The suite's network guard (tests/__init__.py): an outside host is refused, this computer is not."""
import socket
import unittest
import urllib.request

import tests


class Guard(unittest.TestCase):
    def test_an_outside_host_is_refused(self):
        n = len(tests.ATTEMPTS)
        with self.assertRaisesRegex(OSError, "network is off in tests"):
            urllib.request.urlopen("https://query1.finance.yahoo.com/", timeout=5)
        self.assertEqual(tests.ATTEMPTS[n:], ["query1.finance.yahoo.com"])

    def test_this_computer_still_answers(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        try:
            c = socket.create_connection(srv.getsockname(), timeout=5)
            c.close()
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
