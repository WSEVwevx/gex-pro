"""tools/stress/hard_days.py (the v1 plan's D2): every hard-day clock runs with the network blocked, twice, byte for
byte the same; each reads the vol closes of the right session (written here before the first run)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import parity  # noqa: E402

# the session whose VIX-family closes each clock must use: the last completed one (today's bar is still moving)
VOL_DATE = {"roll-2026-12-10-1200": "Dec 09", "sun-2026-12-13-1800": "Dec 11", "halt-2026-12-14-1730": "Dec 14",
            "quad-2026-12-18-1200": "Dec 17", "early-2026-12-24-1200": "Dec 23", "early-2026-12-24-1330": "Dec 24",
            "nye-2026-12-31-1830": "Dec 31", "first-2027-01-04-1000": "Dec 31", "dst-2027-03-15-1000": "Mar 12"}


def hard_days(out: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "tools/stress/hard_days.py"), "--out", str(out)],
                          capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=600)


class HardDays(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = Path(cls.tmp.name)
        cls.a, cls.b = t / "a", t / "b"
        cls.ra, cls.rb = hard_days(cls.a), hard_days(cls.b)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_runs_with_no_request(self):
        for r in (self.ra, self.rb):
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("network attempts", r.stdout)

    def test_byte_identical_twice(self):
        self.assertEqual(parity.compare(self.a, self.b), [])
        for f in sorted(self.a.glob("*.json")):
            self.assertEqual(f.read_bytes(), (self.b / f.name).read_bytes(), f.name)

    def test_every_clock_has_its_state_and_vol_date(self):
        from stress.hard_days import CLOCKS
        self.assertEqual({c[0] for c in CLOCKS}, set(VOL_DATE))
        for tag, wall, state, _ in CLOCKS:
            for market in ("NQ", "ES"):
                d = json.loads((self.a / f"{tag}-{market}.json").read_text(encoding="utf-8"))
                self.assertEqual((d["clock"], d["state"]), (wall, state))
                s = d["result"]["summary"]
                self.assertIn(s["status"], ("OK", "DEGRADED"), (tag, market))
                self.assertTrue(any(f"from the {VOL_DATE[tag]} VIX-family closes" in w for w in s["warnings"]),
                                (tag, market, s["warnings"][:2]))
                if state != "RTH":                      # closed: the levels say they are from the last session
                    self.assertTrue(any("cash market closed" in w for w in s["warnings"]), (tag, market))

    def test_the_inputs_say_they_are_synthetic(self):
        for p in sorted((self.a / "inputs").glob("*/prices.json")):
            self.assertTrue(json.loads(p.read_text(encoding="utf-8"))["note"].startswith("SYNTHETIC"))


if __name__ == "__main__":
    unittest.main()
