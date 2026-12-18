"""Overnight ES every 30 minutes in the private repo (owner, STOP 1, 14 Dec 2026: "Add ES Tradier every 30 min",
6 PM-9 AM ET), built switched off: no night slot exists until OVERNIGHT_ES is set, once the 1-minute captures are
proven on real runs."""
import unittest
from datetime import date, datetime, timezone
from unittest import mock

from gexpro import cloud_capture as cc
from gexsys import marketcal


def et(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=marketcal.NY).astimezone(timezone.utc)


ON = mock.patch.object(cc, "OVERNIGHT_ES", True)


class Night(unittest.TestCase):
    def test_off_until_proven(self):
        self.assertFalse(cc.OVERNIGHT_ES)
        self.assertEqual(cc.night_slots(date(2026, 12, 15)), [])
        self.assertFalse(cc.at_night(et(2026, 12, 14, 20, 0)))
        self.assertEqual(cc.next_slot(et(2026, 12, 14, 17, 10)), et(2026, 12, 15, 9, 20))

    def test_data_health_says_it_is_not_on_yet(self):
        import tempfile
        from pathlib import Path
        from tests.test_cloud_capture import FakeGh
        with tempfile.TemporaryDirectory() as tmp:
            cap = cc.CloudCapture(base=Path(tmp), workers=lambda: {}, gh=FakeGh({}))
        cap.started, cap.state = True, {}
        self.assertIn("Overnight ES every 30 minutes is built and not switched on yet", cap.sources()[0]["detail"])

    def test_every_30_minutes_from_6_pm_to_9_am_where_es_trades(self):
        with ON:
            s = cc.night_slots(date(2026, 12, 15))                        # Monday night, before Tuesday
            self.assertEqual((s[0], s[-1], len(s)), (et(2026, 12, 14, 18, 0), et(2026, 12, 15, 9, 0), 31))
            self.assertTrue(all(marketcal.session_state(t) == "ETH" for t in s))
            m = cc.night_slots(date(2026, 12, 14))                        # Monday: from Sunday's reopen
            self.assertEqual(m[0], et(2026, 12, 13, 18, 0))
            self.assertEqual(cc.night_slots(date(2026, 12, 19)), [])     # Saturday: no session after Friday night
            t = cc.night_slots(date(2027, 1, 19))                         # Tuesday after Martin Luther King Day
            self.assertEqual(t[0], et(2027, 1, 17, 18, 0))                # from Sunday's reopen, both evenings
            self.assertIn(et(2027, 1, 18, 18, 0), t)
            self.assertTrue(all(not (9 < x.astimezone(marketcal.NY).hour < 18) for x in t))
            self.assertTrue(cc.at_night(et(2027, 1, 17, 21, 0)))          # Sunday evening: the Tuesday session's
            self.assertEqual(cc.next_slot(et(2026, 12, 14, 17, 10)), et(2026, 12, 14, 18, 0))
            self.assertEqual(cc.next_slot(et(2026, 12, 15, 9, 1)), et(2026, 12, 15, 9, 20))     # then the seal

    def test_a_night_capture_asks_es_only_and_a_day_capture_both(self):
        with ON:
            self.assertTrue(cc.at_night(et(2026, 12, 14, 20, 3)))         # the evening (the next day's night)
            self.assertTrue(cc.at_night(et(2026, 12, 15, 4, 31)))         # the morning
            self.assertFalse(cc.at_night(et(2026, 12, 15, 9, 20)))        # the seal: both markets
            self.assertFalse(cc.at_night(et(2026, 12, 15, 11, 0)))
            with mock.patch("gexsys.providers.tradier.cloud_capture_here", return_value=True), \
                    mock.patch("gexsys.pipeline.run_once", side_effect=RuntimeError("no call in a test")):
                import tempfile
                with tempfile.TemporaryDirectory() as tmp:
                    rep = cc.capture(tmp, now=et(2026, 12, 15, 4, 31))
            self.assertEqual(list(rep["markets"]), ["ES"])


if __name__ == "__main__":
    unittest.main()
