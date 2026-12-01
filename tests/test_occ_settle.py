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
    """A file cached before the day's settle (close + 30 min) is refetched after it, even inside the hour. On 1 Dec the
    VIX family cached at 16:01, before its final print, was taken as the day's close by a 17:00 build."""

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
    def test_nq_names_the_missing_vxn_close(self):
        # Yahoo posts VXN's daily bar later than VIX's: the NDX smile cannot be moved, and the reason says which close
        vxn = chart({date(2026, 11, 17): 26.0, date(2026, 11, 18): 25.0})             # no Nov 19 bar yet
        p = OccProvider(cache_dir=None, opener=opener_for(ndx_pages(VXN=vxn)),
                        clock=datetime(2026, 11, 19, 22, 0, tzinfo=UTC).timestamp, lse=StubLse(landed(WED)))
        s = p.fetch_snapshot("NDX")
        text = " ".join(s.warnings)
        self.assertIn("could not be moved to the Nov 19 vol level (Yahoo has no close yet for VXN Nov 19)", text)


if __name__ == "__main__":
    unittest.main()
