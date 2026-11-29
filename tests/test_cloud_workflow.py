"""cloud.yml (1.0 A4): GitHub as the database once the public site stops. Its slot gate is run here at chosen times
(EST, EDT, an early close, a holiday), and the overlap guard is held: nothing is pushed until CLOUD_WRITES=1."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
YML = (ROOT / ".github" / "workflows" / "cloud.yml").read_text(encoding="utf-8")


def gate_source() -> str:
    block = YML.split("<<'PY'\n", 1)[1].split("\n          PY\n", 1)[0]
    return "\n".join(l[10:] for l in block.splitlines())


def slot_at(et_iso: str, force: str = "0") -> str:
    src = gate_source().replace("datetime.now(mc.NY)", f"datetime.fromisoformat({et_iso!r}).replace(tzinfo=mc.NY)")
    assert src.count("fromisoformat") == 1
    r = subprocess.run([sys.executable, "-c", src, force], cwd=ROOT, capture_output=True, encoding="utf-8", check=True)
    return r.stdout.strip()


class Gate(unittest.TestCase):
    def test_a_winter_day(self):
        got = {t: slot_at(f"2026-11-30T{t}") for t in ("08:59", "09:00", "09:29", "09:30", "10:00", "10:44", "10:45",
                                                         "11:45", "12:14", "12:15", "16:05", "16:44", "16:45",
                                                         "17:15", "18:29", "18:30")}
        self.assertEqual(got, {"08:59": "", "09:00": "open", "09:29": "open", "09:30": "", "10:00": "freeze",
                               "10:44": "freeze", "10:45": "", "11:45": "midday", "12:14": "midday", "12:15": "",
                               "16:05": "close", "16:44": "close", "16:45": "", "17:15": "grade", "18:29": "grade",
                               "18:30": ""})

    def test_a_summer_day_has_the_same_et_slots(self):
        self.assertEqual([slot_at(f"2026-07-06T{t}") for t in ("09:15", "12:00", "16:30", "17:30")],
                         ["open", "midday", "close", "grade"])

    def test_the_early_close_moves_the_close_slot(self):
        self.assertEqual(slot_at("2026-11-27T13:15"), "close")
        self.assertEqual(slot_at("2026-11-27T16:15"), "")

    def test_nothing_on_a_holiday_or_weekend(self):
        self.assertEqual([slot_at(f"{d}T12:00") for d in ("2026-11-26", "2026-11-28")], ["", ""])

    def test_force_builds_any_time(self):
        self.assertEqual(slot_at("2026-11-28T03:00", "1"), "forced")


class Workflow(unittest.TestCase):
    def test_nothing_is_pushed_during_the_overlap(self):
        self.assertEqual(YML.count("git push"), 1)
        push = YML.index("git push")
        guard = YML.rindex('if [ "${{ vars.CLOUD_WRITES }}" != "1" ]; then', 0, push)
        between = YML[guard:push].splitlines()[1:-1]                      # the guard exits first; only the commit
        self.assertEqual(len(between), 1)
        self.assertIn("commit -q", between[0])
        self.assertIn("steps.due.outputs.slot == 'grade' && vars.CLOUD_WRITES == '1'", YML)    # the archive step too

    def test_no_pages_and_no_chain(self):
        for word in ("pages", "id-token", "deploy-pages", "workflow run", "actions: write"):
            self.assertNotIn(word, YML)

    def test_only_tested_commits_are_built(self):
        self.assertIn(".github/scripts/tested_commit.py", YML)

    def test_times_come_from_their_owners(self):
        src = gate_source()
        for name in ("mc.rth_open_dt", "mc.rth_close_dt", "mc.is_trading_day", "archive.MIDDAY", "archive.WRITE_AFTER",
                     "FREEZE_AFTER"):
            self.assertIn(name, src)
        self.assertFalse(re.search(r"time\(\d", src))


if __name__ == "__main__":
    unittest.main()
