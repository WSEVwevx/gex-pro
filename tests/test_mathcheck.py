"""The math check on the Data health page (gexpro/mathcheck.py) and the server's POST actions. No network: the checks
are stubbed; the server runs on an ephemeral port on 127.0.0.1."""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from gexpro import mathcheck as M, server

ROOT = Path(__file__).resolve().parents[1]


def wait(c, timeout=5):
    end = time.monotonic() + timeout
    while c.state["running"] and time.monotonic() < end:
        time.sleep(0.01)


class Check(unittest.TestCase):
    def test_the_summary_line(self):
        self.assertEqual(M.summary_line("a\nALL MATCH\n\n"), "ALL MATCH")
        self.assertEqual(M.summary_line("x\n3 DIFFERENCES\n"), "3 DIFFERENCES")
        self.assertEqual(M.summary_line("Traceback\nValueError: x\n"), "")

    def test_verdicts(self):
        outs = {"tools/verify_math.py": (0, "...\nALL MATCH\n"), "tools/verify_smile.py": (2, "...\n2 DIFFERENCES\n")}
        c = M.MathCheckComponent(run=lambda args: outs[args[0]])
        self.assertTrue(c.start_run())
        wait(c)
        v = [(x["name"], x["verdict"], x["summary"]) for x in c.state["checks"]]
        self.assertEqual(v, [("Levels (OCC + VIX curve)", "all match", "ALL MATCH"),
                             ("Smile path (synthetic LSE rows)", "2 differences", "2 DIFFERENCES")])
        self.assertIsNotNone(c.state["finished"])
        self.assertFalse(c.state["running"])

    def test_exit_zero_without_all_match_is_not_a_pass(self):
        c = M.MathCheckComponent(run=lambda args: (0, "nothing printed"))
        c.start_run()
        wait(c)
        self.assertEqual({x["verdict"] for x in c.state["checks"]}, {"did not finish"})

    def test_a_check_that_cannot_start_is_a_result(self):
        def boom(args):
            raise OSError("no python")
        c = M.MathCheckComponent(run=boom)
        c.start_run()
        wait(c)
        self.assertEqual(c.state["checks"][0]["verdict"], "did not finish")
        self.assertIn("no python", c.state["checks"][0]["tail"][0])
        self.assertTrue(c.start_run())                   # the lock was released: a new run can start
        wait(c)

    def test_one_run_at_a_time(self):
        gate = threading.Event()
        c = M.MathCheckComponent(run=lambda args: (gate.wait(5), (0, "ALL MATCH"))[1])
        self.assertTrue(c.start_run())
        self.assertFalse(c.start_run())
        gate.set()
        wait(c)
        self.assertTrue(c.start_run())
        wait(c)

    def test_the_tail_is_bounded(self):
        c = M.MathCheckComponent(run=lambda args: (0, "\n".join(map(str, range(500))) + "\nALL MATCH"))
        c.start_run()
        wait(c)
        self.assertEqual(len(c.state["checks"][0]["tail"]), M.TAIL)

    def test_the_checks_are_the_independent_tools_and_spend_no_lse_call(self):
        self.assertEqual([a for _, a in M.CHECKS], [["tools/verify_math.py"], ["tools/verify_smile.py", "synthetic"]])
        for _, a in M.CHECKS:
            self.assertTrue((ROOT / a[0]).is_file())

    def test_local_only(self):
        c = M.MathCheckComponent()
        self.assertEqual((c.build_static(None, None), c.sources()), ({}, []))


class Actions(unittest.TestCase):
    def setUp(self):
        self.c = M.MathCheckComponent(run=lambda args: (0, "ALL MATCH"))
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler([self.c]))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(self, path, method="GET", headers=None):
        req = urllib.request.Request(self.base + path, method=method, headers=headers or {},
                                     data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_a_run_needs_the_header(self):
        self.assertEqual(self.call("/api/mathcheck/run", "POST")[0], 403)
        self.assertEqual(self.call("/api/mathcheck/run", "POST", {"X-GEX-Action": "0"})[0], 403)
        self.assertFalse(self.c.state["started"])
        code, body = self.call("/api/mathcheck/run", "POST", {"X-GEX-Action": "1"})
        self.assertEqual(code, 202)
        wait(self.c)
        self.assertEqual(self.call("/api/mathcheck")[1]["checks"][0]["verdict"], "all match")

    def test_a_get_never_starts_one(self):
        self.assertEqual(self.call("/api/mathcheck/run")[0], 404)
        self.assertEqual(self.call("/api/nothing", "POST", {"X-GEX-Action": "1"})[0], 404)
        self.assertIsNone(self.c.state["started"])

    def test_no_preflight_answer(self):
        # another site's page must send a preflight first for the custom header; this server answers none
        req = urllib.request.Request(self.base + "/api/mathcheck/run", method="OPTIONS")
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertNotIn("Access-Control-Allow-Origin", e.exception.headers)
        self.assertGreaterEqual(e.exception.code, 400)

    def test_two_components_cannot_claim_one_action(self):
        with self.assertRaises(ValueError):
            server.collect_actions([self.c, M.MathCheckComponent()])


class Page(unittest.TestCase):
    def test_the_card_is_local_only_and_sends_the_header(self):
        html = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
        self.assertIn('id="mcCard" hidden', html)
        js = (ROOT / "dashboard/assets/app.js").read_text(encoding="utf-8")
        self.assertIn('$("mcCard").hidden = STATIC;', js)
        self.assertIn('headers: {"X-GEX-Action": "1"}', js)
        self.assertIn("if(STATIC) return;", js[js.index("async function loadMathCheck"):])


if __name__ == "__main__":
    unittest.main()
