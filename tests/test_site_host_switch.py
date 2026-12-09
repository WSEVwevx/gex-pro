"""The hosted site is a source too (1.0, R5): with GEX_OFF_HOSTS=wsevwevx.github.io this computer never asks it.
gexsys and trackrecord may not import feeds, so each reads the same switch itself; these tests hold all of them to
feeds/hostswitch.py's wording, and prove a switched-off fetch never reaches the network."""
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
import urllib.request
from unittest import mock

from feeds import hostswitch
from gexsys import heatmap, hosted
from trackrecord import component

SITE = "wsevwevx.github.io"


def no_network(*a, **k):
    raise AssertionError("asked the network while the host is switched off")


class SiteSwitch(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": f"api.nasdaq.com, {SITE.upper()}"})
        p.start()
        self.addCleanup(p.stop)
        u = mock.patch.object(urllib.request, "urlopen", no_network)
        u.start()
        self.addCleanup(u.stop)
        t = mock.patch.object(hosted, "offline_in_tests", lambda: None)     # reach the switch, not the test guard
        t.start()
        self.addCleanup(t.stop)

    def test_the_readers_agree_with_feeds(self):
        for url in (hosted.ROOT + "plan-NQ.json", heatmap.HOSTED, component.MIRROR_URL,
                    "https://api.nasdaq.com/x", "https://example.com/x", "not a url"):
            want = hostswitch.why_off(url)
            self.assertEqual(hosted.host_off(url), want, url)
            self.assertEqual(component.host_off(url), want, url)
        self.assertIn(SITE, hosted.host_off(component.MIRROR_URL))

    def test_unset_means_nasdaq_off_except_on_github(self):
        # 8 Dec 2026: a stress tool run by hand without START.bat asked api.nasdaq.com from this PC
        url = "https://api.nasdaq.com/api/calendar/earnings?date=2026-12-08"
        env = {k: v for k, v in os.environ.items() if k not in ("GEX_OFF_HOSTS", "GITHUB_ACTIONS")}
        with mock.patch.dict(os.environ, env, clear=True):
            for f in (hostswitch.why_off, hosted.host_off, component.host_off):
                self.assertIn("api.nasdaq.com is switched off", f(url))
            with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                self.assertEqual([f(url) for f in (hostswitch.why_off, hosted.host_off, component.host_off)], [None] * 3)
            with mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": ""}):
                self.assertIsNone(hostswitch.why_off(url))                    # set empty: nothing off, as before

    def test_hosted_and_heatmap_refuse(self):
        with self.assertRaisesRegex(OSError, "GEX_OFF_HOSTS"):
            hosted._get(hosted.ROOT + "plan-NQ.json")
        with self.assertRaisesRegex(OSError, "GEX_OFF_HOSTS"):
            heatmap._get_hosted(heatmap.HOSTED.format(market="NQ", tf="1m"))

    def test_the_track_record_mirror_refuses(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertLogs(level="WARNING") as logs:
            c = component.TrackRecordComponent(pre_open=lambda d: {}, is_trading_day=lambda d: True,
                                               session_close=lambda d: datetime(2026, 11, 30, 21), store_dir=Path(tmp))
            got = c.mirror(component.MIRROR_URL)
        self.assertEqual(got, [])
        self.assertTrue(any("GEX_OFF_HOSTS" in m for m in logs.output), logs.output)

    def test_switched_on_is_untouched(self):
        with mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": ""}):
            self.assertIsNone(hosted.host_off(component.MIRROR_URL))
            self.assertIsNone(component.host_off(component.MIRROR_URL))


if __name__ == "__main__":
    unittest.main()
