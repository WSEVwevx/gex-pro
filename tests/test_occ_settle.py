"""The vol closes after the settle (defect 19, 1 Dec 2026). Offline: stub pages, no network."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from gexsys.providers.occ import OccProvider
from tests.test_occ_chain import chart, ndx_pages, opener_for
from tests.test_occ_lse import WED, StubLse, landed

UTC = timezone.utc


class SettleCache(unittest.TestCase):
    """A file cached before the day's settle (close + 30 min) is refetched after it, even inside the hour: otherwise a
    fetch between the close and the final print is taken as the day's close for up to an hour."""

    def get_at(self, cached_et, now_et):
        with tempfile.TemporaryDirectory() as tmp:
            f = os.path.join(tmp, "yvol_VIX.txt")
            __import__("pathlib").Path(f).write_text("cached", encoding="utf-8")
            t = datetime(2026, 12, 1, *cached_et, tzinfo=UTC) + timedelta(hours=5)     # ET is UTC-5 in December
            os.utime(f, (t.timestamp(), t.timestamp()))
            now = datetime(2026, 12, 1, *now_et, tzinfo=UTC) + timedelta(hours=5)
            p = OccProvider(cache_dir=tmp, opener=opener_for({"VIX": "fresh"}), clock=now.timestamp)
            return p._get("https://x/v8/finance/chart/%5EVIX?", "yvol_VIX")

    def test_cached_before_the_settle_is_refetched_after_it(self):
        self.assertEqual(self.get_at((16, 1), (17, 0)), "fresh")         # 59 minutes old, but from before 16:30

    def test_cached_after_the_settle_is_used_within_the_hour(self):
        self.assertEqual(self.get_at((16, 40), (17, 0)), "cached")

    def test_in_session_the_hour_rule_alone_applies(self):
        self.assertEqual(self.get_at((11, 0), (11, 30)), "cached")       # the settle was yesterday's


class VxnLate(unittest.TestCase):
    def snap(self, **pages):
        p = OccProvider(cache_dir=None, opener=opener_for(ndx_pages(**pages)),
                        clock=datetime(2026, 11, 19, 22, 0, tzinfo=UTC).timestamp, lse=StubLse(landed(WED)))
        return p.fetch_snapshot("NDX")

    def test_nq_moves_the_smile_by_the_vix_family_until_vxn_posts(self):
        # Yahoo posts VXN's daily bar hours after VIX's (defect 19). Until it does, the NDX smile is moved by the VIX
        # family's change (2 Dec 2026: NQ lost its ladder to the one-vol curve every evening), and the warning says so
        vxn = chart({date(2026, 11, 17): 26.0, date(2026, 11, 18): 25.0})             # no Nov 19 bar yet
        s = self.snap(VXN=vxn)
        text = " ".join(s.warnings)
        self.assertEqual(s.source, "occ+lse", text)
        self.assertIn("(moved by the VIX family: VXN Nov 19 not posted yet)", text)
        self.assertNotIn("could not be moved", text)

    def test_with_vxn_posted_no_proxy_is_named(self):
        s = self.snap()
        self.assertEqual(s.source, "occ+lse")
        self.assertNotIn("moved by the VIX family", " ".join(s.warnings))

    def test_without_the_vix_close_either_the_reason_is_named(self):
        old = chart({date(2026, 11, 17): 20.0, date(2026, 11, 18): 19.0})              # no Nov 19 bar for any index
        s = self.snap(VXN=old, VIX=old, VIX1D=old, VIX9D=old, VIX3M=old)
        self.assertIn("could not be moved to the Nov 19 vol level (Yahoo has no close yet for VXN Nov 19)", " ".join(s.warnings))


if __name__ == "__main__":
    unittest.main()
