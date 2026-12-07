"""The local app's Data health keeps up without its pages open (owner, 1 Dec 2026: "the local app is all I care about").

Before: the CFTC row went late because only the Bias page fetched it; the heatmap rows said "not checked yet" until
the Heatmap opened; the LSE row said "not checked yet" forever (its client is not the chain's); the catch-up row was
"working, partly" because its description sat in the note."""
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from gexsys.providers import lse


class LseRow(unittest.TestCase):
    def test_the_newest_landing_is_the_last_success_in_et(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LSE_KEY": "synthetic", "LOCALAPPDATA": tmp,
                                                                                "GITHUB_ACTIONS": "", "GEX_NO_LSE": ""}):
            c = lse.LseClient(cache_dir=tmp)
            (Path(tmp) / "landing.json").write_text(json.dumps({
                "NDXP 2026-11-30": {"greeks_as_of": "2026-11-30T21:19:00Z", "first_seen": "2026-12-01T17:25:00+00:00"},
                "SPXW 2026-11-27": {"greeks_as_of": "2026-11-27T18:10:00Z", "first_seen": "2026-11-28T09:00:00+00:00"}}))
            r = c.health_row(pages=["Levels"])
        self.assertEqual(r["last_ok"], "2026-12-01T17:25:00+00:00")
        self.assertIn("newest Greeks Nov 30 4:19 PM ET, first fetched Dec 01 12:25 PM ET", r["detail"])
        self.assertNotIn("UTC", r["detail"])

    def test_nothing_landed_is_still_waiting(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LSE_KEY": "synthetic", "LOCALAPPDATA": tmp,
                                                                                "GITHUB_ACTIONS": "", "GEX_NO_LSE": ""}):
            self.assertIsNone(lse.LseClient(cache_dir=tmp).health_row(pages=["Levels"])["last_ok"])


class CatchupRow(unittest.TestCase):
    def row(self, missed):
        from gexpro.catchup import CatchUpComponent as Catchup
        c = Catchup.__new__(Catchup)
        c.started = True
        c.state = {"built": [], "missed": missed, "lse_calls": 0, "last_run": "2026-12-01T20:59:00+00:00", "fetch_error": None}
        return c.sources()[0]

    def test_a_description_is_not_a_problem(self):
        r = self.row({})
        self.assertIsNone(r["note"])
        self.assertTrue(r["detail"].startswith("rebuilds a morning this PC slept through"))

    def test_a_recent_missing_save_is_named(self):
        today = datetime.now(timezone.utc).date()
        old = (today - timedelta(days=20)).isoformat()
        r = self.row({f"{today.isoformat()} NQ": "no morning save before the open on the raw branch",
                      f"{old} ES": "no morning save before the open on the raw branch"})
        self.assertIn(f"missed {today:%b} {today.day} (NQ): no morning save", r["detail"])     # recent ones named once
        self.assertNotIn(old, r["detail"])
        old_d = date.fromisoformat(old)
        self.assertNotIn(f"{old_d:%b} {old_d.day} ", r["detail"])
        self.assertIsNone(r["note"])                                                     # past mornings never make the row "partly"

    def test_the_same_reason_is_said_once(self):
        # owner, 3 Dec 2026: three mornings x two markets printed the same sentence six times, then the dates again
        from gexpro.catchup import missed_lines
        why = "no morning save before the open on the raw branch"
        m = {f"2026-11-{d} {k}": why for d in ("25", "27") for k in ("ES", "NQ")} | {"2026-12-01 ES": why, "2026-12-01 NQ": why}
        self.assertEqual(missed_lines(m), [f"missed Nov 25, Nov 27, Dec 1 (ES, NQ): {why}"])
        m["2026-12-02 NQ"] = why
        self.assertEqual(missed_lines(m), [f"missed Nov 25 ES/NQ, Nov 27 ES/NQ, Dec 1 ES/NQ, Dec 2 NQ: {why}"])
        self.assertEqual(missed_lines({"2026-12-02 ES": "rebuild failed: X", "2026-12-02 NQ": why}),
                         ["missed Dec 2 (ES): rebuild failed: X", f"missed Dec 2 (NQ): {why}"])


class Refresh(unittest.TestCase):
    def test_the_cftc_report_is_fetched_without_the_bias_page(self):
        from feeds.component import FeedsComponent
        got = threading.Event()
        pos = SimpleNamespace(get=lambda: got.set(), peek=lambda: None)
        f = FeedsComponent(positioning=pos, screener=SimpleNamespace(get=lambda: None))
        f.POS_FIRST_S, f.POS_EVERY_S = 0.01, 0.01
        f.start()
        try:
            self.assertTrue(got.wait(5))
        finally:
            f.stop()

    def test_the_heatmap_sources_are_checked_without_the_page(self):
        from gexsys.component import GexComponent
        g = GexComponent([])
        asked = []
        done = threading.Event()
        g.heat = SimpleNamespace(get=lambda w, tf: (asked.append((w.key, tf)), done.set()))
        g.workers = {"NQ": SimpleNamespace(key="NQ", result={"x": 1}, start=lambda: None, stop=lambda: None),
                     "ES": SimpleNamespace(key="ES", result=None, start=lambda: None, stop=lambda: None)}
        g.HEAT_FIRST_S, g.HEAT_EVERY_S = 0.01, 60
        g.start()
        try:
            self.assertTrue(done.wait(5))
            time.sleep(0.05)
        finally:
            g.stop()
        self.assertEqual(asked, [("NQ", "5m")])                  # a worker without a result yet is skipped


if __name__ == "__main__":
    unittest.main()
