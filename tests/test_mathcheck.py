"""The math check on the Data health page (gexpro/mathcheck.py) and the server's POST actions. No network: the checks
are stubbed; the server runs on an ephemeral port on 127.0.0.1."""
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from datetime import datetime, timedelta, timezone

from gexpro import mathcheck as M, server
from gexsys import marketcal

ROOT = Path(__file__).resolve().parents[1]


def wait(c, timeout=5):
    end = time.monotonic() + timeout
    while c.state["running"] and time.monotonic() < end:
        time.sleep(0.01)


def report(step, word="PASS", last="ALL MATCH", code=None):
    """What `python tools/check.py --only=<step>` prints, and its exit code (1 when a step failed)."""
    final = "ALL CHECKS PASS" + (f" (skipped, not passed: {step})" if word == "SKIP" else "") if word != "FAIL" else f"FAILED: {step}"
    return (1 if word == "FAIL" else 0) if code is None else code, f"\n=== {step}: {word} (3s)\nx\n{last}\n\n{final}\n"


def step_of(args):
    return next(a.split("=", 1)[1] for a in args if a.startswith("--only="))


ET = marketcal.NY


def et(*a):
    return datetime(*a, tzinfo=ET).astimezone(timezone.utc)


class Check(unittest.TestCase):
    def test_the_verdict_is_check_pys_own(self):
        self.assertEqual(M.verdict("math", *report("math")), ("all match", "ALL MATCH"))
        self.assertEqual(M.verdict("ledger", *report("ledger", "FAIL", "2 MISMATCH")), ("differences", "2 MISMATCH"))
        self.assertEqual(M.verdict("livevol", *report("livevol", "SKIP", "SKIP no saved stream minutes")),
                         ("skipped", "SKIP no saved stream minutes"))
        self.assertEqual(M.verdict("math", 1, "Traceback\nValueError: x\n"), ("did not finish", "ValueError: x"))
        self.assertEqual(M.verdict("math", -1, ""), ("did not finish", "exit -1"))

    def test_a_pass_needs_exit_zero(self):
        self.assertEqual(M.verdict("math", 1, "\n=== math: PASS (1s)\nALL MATCH\n")[0], "did not finish")

    def test_verdicts(self):
        outs = {"math": report("math"), "smile": report("smile", "FAIL", "2 DIFFERENCES"), "livevol": report("livevol", "SKIP", "SKIP none")}
        c = M.MathCheckComponent(run=lambda args: outs.get(step_of(args), report(step_of(args))))
        self.assertTrue(c.start_run())
        wait(c)
        v = {x["step"]: x["verdict"] for x in c.state["checks"]}
        self.assertEqual((v["math"], v["smile"], v["livevol"], v["ledger"]), ("all match", "differences", "skipped", "all match"))
        self.assertIsNotNone(c.state["finished"])
        self.assertFalse(c.state["running"])

    def test_every_recount_step_of_check_py_and_local_only(self):
        src = (ROOT / "tools/check.py").read_text(encoding="utf-8")
        for _, step in M.CHECKS:
            self.assertIn(f'("{step}", ', src)
        self.assertEqual([s for _, s in M.CHECKS], ["pricing", "math", "smile", "audit", "track", "livevol", "tradier", "quant", "heatmap", "ledger"])
        seen = []
        c = M.MathCheckComponent(run=lambda args: (seen.append(args), report(step_of(args)))[1])
        c.start_run(); wait(c)
        self.assertTrue(all(a[:2] == ["tools/check.py", "--local"] for a in seen))      # never Cboe or Nasdaq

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
        c = M.MathCheckComponent(run=lambda args: (gate.wait(5), report(step_of(args)))[1])
        self.assertTrue(c.start_run())
        self.assertFalse(c.start_run())
        self.assertTrue(c.busy())                        # the window's idle stop waits for it
        gate.set()
        wait(c)
        self.assertFalse(c.busy())
        self.assertTrue(c.start_run())
        wait(c)

    def test_the_tail_is_bounded(self):
        c = M.MathCheckComponent(run=lambda args: (0, "\n".join(map(str, range(500))) + report(step_of(args))[1]))
        c.start_run()
        wait(c)
        self.assertEqual(len(c.state["checks"][0]["tail"]), M.TAIL)


class Process(unittest.TestCase):
    """The real subprocess: Tradier off for the steps (the audit asks OCC only), and a step past TIMEOUT stopped with
    every process it started."""
    def test_tradier_is_off_for_the_steps(self):
        code, out = M.MathCheckComponent._subprocess(["-c", "import os; print(os.environ.get('GEX_TRADIER'))"])
        self.assertEqual((code, out.strip()), (0, "0"))

    def test_a_timeout_stops_the_whole_tree(self):
        import tempfile
        mark = Path(tempfile.mkdtemp()) / "child.txt"
        self.addCleanup(__import__("shutil").rmtree, mark.parent, True)
        child = f"import time; time.sleep(3); open({str(mark)!r}, 'w').write('alive')"
        old, M.TIMEOUT = M.TIMEOUT, 1.5
        try:
            code, out = M.MathCheckComponent._subprocess(
                ["-c", f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)"])
        finally:
            M.TIMEOUT = old
        self.assertEqual(code, -1)
        self.assertIn("stopped after", out)
        time.sleep(3)
        self.assertFalse(mark.exists())                       # the child was stopped too


class Due(unittest.TestCase):
    """Once after each cash close (+30 min), outside the session and the hour before it; again 2 h after a step that
    did not finish. Fri 18 Dec 2026 closes 16:00 ET; Thu 24 Dec 2026 is an early close (13:00 ET)."""
    def run_at(self, t, v="all match"):
        return {"finished": t.isoformat(), "checks": [{"verdict": v}]}

    def test_after_the_close(self):
        self.assertFalse(M.due(et(2026, 12, 18, 16, 20), self.run_at(et(2026, 12, 17, 17, 0))))   # not yet 16:30
        self.assertTrue(M.due(et(2026, 12, 18, 16, 30), self.run_at(et(2026, 12, 17, 17, 0))))
        self.assertFalse(M.due(et(2026, 12, 18, 18, 0), self.run_at(et(2026, 12, 18, 16, 35))))   # done for this close
        self.assertTrue(M.due(et(2026, 12, 18, 16, 30), None))                                   # never run

    def test_weekend_and_a_missed_evening(self):
        self.assertFalse(M.due(et(2026, 12, 19, 12, 0), self.run_at(et(2026, 12, 18, 17, 0))))   # Friday's run covers Sat
        self.assertTrue(M.due(et(2026, 12, 19, 12, 0), self.run_at(et(2026, 12, 17, 17, 0))))    # PC off Friday evening

    def test_never_in_the_session_or_the_hour_before(self):
        old = self.run_at(et(2026, 12, 10, 17, 0))
        self.assertFalse(M.due(et(2026, 12, 21, 10, 0), old))          # RTH
        self.assertFalse(M.due(et(2026, 12, 21, 8, 45), old))          # the hour before the open
        self.assertTrue(M.due(et(2026, 12, 21, 8, 15), old))           # before that hour: catches up

    def test_early_close(self):
        self.assertTrue(M.due(et(2026, 12, 24, 13, 30), self.run_at(et(2026, 12, 23, 17, 0))))

    def test_a_step_that_did_not_finish_is_tried_again_later(self):
        r = self.run_at(et(2026, 12, 18, 16, 35), "did not finish")
        self.assertFalse(M.due(et(2026, 12, 18, 18, 0), r))
        self.assertTrue(M.due(et(2026, 12, 18, 18, 35), r))


class Kept(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        # as on this PC, also when the suite runs on GitHub (there the math check is off: test_local_only)
        from unittest import mock
        p = mock.patch.dict(os.environ); p.start(); self.addCleanup(p.stop)
        os.environ.pop("GITHUB_ACTIONS", None)

    def test_a_restart_shows_the_last_run(self):
        c = M.MathCheckComponent(run=lambda args: report(step_of(args)), base=self.dir)
        c.start_run("after the close"); wait(c)
        d = M.MathCheckComponent(run=lambda args: report(step_of(args)), base=self.dir)
        self.assertEqual(d.state["finished"], c.state["finished"])
        self.assertEqual(d.state["trigger"], "after the close")
        self.assertEqual(len(d.state["checks"]), len(M.CHECKS))
        self.assertFalse(d.state["running"])
        self.assertEqual(len(d.history), 1)

    def test_an_unreadable_file_is_a_fresh_start(self):
        (self.dir / "mathcheck.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(M.MathCheckComponent(base=self.dir).state["checks"], [])

    def test_the_data_health_row(self):
        now = [et(2026, 12, 18, 17, 0)]
        outs = {"ledger": report("ledger", "FAIL", "1 MISMATCH")}
        c = M.MathCheckComponent(run=lambda args: outs.get(step_of(args), report(step_of(args))), base=self.dir, clock=lambda: now[0])
        self.assertEqual(c.sources()[0]["detail"].split("; ")[-1], "not run yet")
        c.start_run(); wait(c)
        row = c.sources()[0]
        self.assertIn("ledger", row["error"])
        self.assertIsNone(row["last_ok"])                     # no clean run yet
        self.assertEqual(row["fresh_h"], 8 * 24)
        outs.clear(); now[0] = et(2026, 12, 21, 17, 0)
        c.start_run(); wait(c)
        row = c.sources()[0]
        self.assertIsNone(row["error"])
        self.assertEqual(row["last_ok"], now[0].isoformat())

    def test_the_tick_starts_the_after_the_close_run(self):
        now = [et(2026, 12, 18, 11, 0)]
        c = M.MathCheckComponent(run=lambda args: report(step_of(args)), base=self.dir, clock=lambda: now[0])
        self.assertFalse(c.tick())                            # in the session
        now[0] = et(2026, 12, 18, 16, 31)
        self.assertTrue(c.tick()); wait(c)
        self.assertEqual(c.state["trigger"], "after the close")
        self.assertFalse(c.tick())                            # once per close

    def test_local_only(self):
        import os
        old = os.environ.get("GITHUB_ACTIONS")
        os.environ["GITHUB_ACTIONS"] = "true"
        try:
            c = M.MathCheckComponent(base=self.dir)
        finally:
            if old is None:
                del os.environ["GITHUB_ACTIONS"]
            else:
                os.environ["GITHUB_ACTIONS"] = old
        self.assertEqual((c.build_static(None, None), c.sources(), c.path), ({}, [], None))
        c.start()                                              # no schedule thread, no file


class Help(unittest.TestCase):
    def test_the_help_states_the_constants(self):
        js = (ROOT / "dashboard/assets/app.js").read_text(encoding="utf-8")
        h = js[js.index("  mathcheck: {title"):js.index("\n  health: {title")]
        words = {10: "Ten"}
        self.assertIn(words[len(M.CHECKS)] + " independent recounts", h)
        self.assertIn(f"again {M.RETRY.seconds // 3600} hours later", h)
        self.assertEqual(M.BEFORE_OPEN, timedelta(hours=1)); self.assertIn("the hour before it", h)


class Actions(unittest.TestCase):
    def setUp(self):
        self.c = M.MathCheckComponent(run=lambda args: report(step_of(args)))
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
