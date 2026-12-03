"""The next paste time (3 Dec 2026): the service writes the next publish slot into the paste (nx, epoch ms) from the
market calendar; the indicator shows "next 12m", the day and time, or NEW PASTE READY once it has passed. And the
"Day vs ±1σ" row: the day's high and low against the D±1σ band around the previous close."""
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from gexsys import publish
from gexsys.config import load

ROOT = Path(__file__).resolve().parents[1]
PINE = (ROOT / "pine" / "nq_es_gex_levels.pine").read_text(encoding="utf-8")
CFG = load(ROOT / "configs" / "free_nq.json").publish
NY = ZoneInfo("America/New_York")


def ms(y, mo, d, h, mi):
    return str(int(datetime(y, mo, d, h, mi, tzinfo=NY).timestamp() * 1000))


class NextToken(unittest.TestCase):
    def test_the_next_half_hour(self):
        now = datetime(2026, 12, 3, 13, 12, tzinfo=NY).astimezone(timezone.utc)      # Thu, cash session
        self.assertEqual(publish.next_token(now, CFG), ms(2026, 12, 3, 13, 30))

    def test_the_945_slot_after_the_open(self):
        now = datetime(2026, 12, 3, 9, 31, tzinfo=NY).astimezone(timezone.utc)
        self.assertEqual(publish.next_token(now, CFG), ms(2026, 12, 3, 9, 45))

    def test_a_weekend_waits_for_sunday_evening(self):
        # the futures reopen Sun 18:00 ET; no paste is promised while they are shut
        now = datetime(2026, 12, 5, 12, 0, tzinfo=NY).astimezone(timezone.utc)      # Saturday
        nxt = datetime.fromtimestamp(int(publish.next_token(now, CFG)) / 1000, NY)
        self.assertEqual((nxt.weekday(), nxt.hour), (6, 18))

    def test_the_service_puts_it_in_the_paste(self):
        svc = (ROOT / "gexsys" / "service.py").read_text(encoding="utf-8")
        self.assertIn('"nx": publish.next_token(now, self.cfg.publish)', svc)


class PineRows(unittest.TestCase):
    def test_the_indicator_reads_nx_and_says_when(self):
        self.assertIn('nx = numOf(m, "nx")', PINE)
        self.assertIn('" · NEW PASTE READY"', PINE)
        self.assertIn('" · next " + str.tostring(math.ceil(mins)) + "m"', PINE)

    def test_day_vs_one_sigma_uses_the_band_around_the_previous_close(self):
        self.assertIn("float anc = mapP(s.ema, f, o)", PINE)
        self.assertIn("int pu = math.round(math.max(0.0, dayHi - anc) / e1 * 100)", PINE)
        self.assertIn("int pd = math.round(math.max(0.0, anc - dayLo) / e1 * 100)", PINE)
        self.assertTrue(re.search(r'tabDetail == "Compact" \? array\.from\([^)]*"used"', PINE))


if __name__ == "__main__":
    unittest.main()
