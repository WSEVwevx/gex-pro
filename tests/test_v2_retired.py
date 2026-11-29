"""The v2 preview is retired (decision 005: one look, not two). Its files, route and hosted copy stay gone."""
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from gexpro import server

ROOT = Path(__file__).resolve().parents[1]


class Retired(unittest.TestCase):
    def test_no_files(self):
        self.assertFalse((ROOT / "dashboard" / "v2").exists())

    def test_no_hosted_copy(self):
        self.assertNotIn('"v2"', (ROOT / "gexpro" / "site.py").read_text(encoding="utf-8"))

    def test_no_route(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler([]))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        for path in ("/v2", "/v2/", "/v2/core.js"):
            with self.subTest(path), self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}{path}", timeout=5)
            self.assertEqual(e.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
