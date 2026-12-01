"""cloud.yml (1.0 A4): GitHub as the database once the public site stops. Its slot gate is run here at chosen times
(EST, EDT, an early close, a holiday), and the overlap guard is held: nothing is pushed until CLOUD_WRITES=1."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
YML = (ROOT / ".github" / "workflows" / "cloud.yml").read_text(encoding="utf-8")


def py_block(n: int) -> str:
    block = YML.split("<<'PY'\n")[n].split("\n          PY\n", 1)[0]
    return "\n".join(l[10:] for l in block.splitlines())


def gate_source() -> str:
    return py_block(1)


def wait_at(et_iso: str) -> int:
    """Seconds the "next" job sleeps before it starts the next run, at a chosen ET time."""
    src = py_block(2).replace("datetime.now(mc.NY)", f"datetime.fromisoformat({et_iso!r}).replace(tzinfo=mc.NY)")
    assert src.count("fromisoformat") == 1
    r = subprocess.run([sys.executable, "-c", src], cwd=ROOT, capture_output=True, encoding="utf-8", check=True)
    return int(r.stdout.strip())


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


class Chain(unittest.TestCase):
    """The "next" job waits until the next slot opens (or its retry 15 minutes in), never longer than 55 minutes."""
    def test_it_wakes_for_each_slot_and_its_retry(self):
        self.assertEqual(wait_at("2026-11-30T08:30"), 30 * 60 + 30)      # the open slot at 09:00
        self.assertEqual(wait_at("2026-11-30T09:10"), 5 * 60 + 30)       # its retry at 09:15
        self.assertEqual(wait_at("2026-11-30T16:10"), 10 * 60 + 30)      # the close retry at 16:20

    def test_it_wakes_for_the_morning_save(self):
        # morning.yml's cron hardly ran, so the chain wakes inside rawsave's window (05:00 ET to the open) itself
        self.assertEqual(wait_at("2026-11-30T04:30"), 30 * 60 + 30)      # 05:00, the window opens
        self.assertEqual(wait_at("2026-11-30T05:10"), 5 * 60 + 30)       # its retry at 05:15
        self.assertEqual(wait_at("2026-11-30T07:00"), 15 * 60 + 30)      # 07:15, halfway to the open
        self.assertEqual(wait_at("2026-07-06T04:30"), 30 * 60 + 30)      # the same ET times in summer
        self.assertEqual(wait_at("2026-11-26T04:30"), 55 * 60)           # not on a holiday

    def test_an_early_close_moves_the_wake(self):
        self.assertEqual(wait_at("2026-11-27T13:00"), 5 * 60 + 30)       # 13:00 close: slot at 13:05

    def test_long_gaps_are_bridged_in_55_minute_steps(self):
        for t in ("2026-11-30T12:30", "2026-11-30T18:40", "2026-11-28T12:00", "2026-11-26T12:00"):
            self.assertEqual(wait_at(t), 55 * 60, t)

    def test_its_times_come_from_their_owners(self):
        src = py_block(2)
        for name in ("mc.rth_open_dt", "mc.rth_close_dt", "mc.is_trading_day", "archive.MIDDAY", "archive.WRITE_AFTER",
                     "FREEZE_AFTER", "rawsave.WINDOW"):
            self.assertIn(name, src)
        self.assertFalse(re.search(r"time\(\d", src))


class Workflow(unittest.TestCase):
    def test_every_run_makes_the_morning_save_without_lse(self):
        step = YML[YML.index("- name: Morning save"):YML.index("# Is a slot due?")]
        self.assertIn("python -m gexpro --log-level WARNING rawsave", step)
        self.assertIn('GEX_NO_LSE: "1"', step)
        self.assertIn("continue-on-error: true", step)                    # never stops the slot's build
        self.assertNotIn("if:", step)                                      # every run: rawsave picks its own window
        self.assertLess(YML.index("- name: Morning save"), YML.index("- name: Which slot is due"))

    def test_morning_yml_is_gone(self):
        self.assertFalse((ROOT / ".github" / "workflows" / "morning.yml").exists())

    def test_nothing_is_pushed_during_the_overlap(self):
        self.assertEqual(YML.count("git push"), 1)
        push = YML.index("git push")
        guard = YML.rindex('if [ "${{ vars.CLOUD_WRITES }}" != "1" ]; then', 0, push)
        between = YML[guard:push].splitlines()[1:-1]                      # the guard exits first; only the commit
        self.assertEqual(len(between), 1)
        self.assertIn("commit -q", between[0])
        self.assertIn("steps.due.outputs.slot == 'grade' && vars.CLOUD_WRITES == '1'", YML)    # the archive step too

    def test_no_pages(self):
        for word in ("pages", "id-token", "deploy-pages"):
            self.assertNotIn(word, YML)

    def test_the_chain_starts_only_this_workflow_from_main(self):
        # GitHub drops most scheduled runs here (30 Nov - 1 Dec 2026: 1 of about 70), so each run starts the next.
        self.assertEqual(YML.count("workflow run"), 1)
        self.assertIn('gh workflow run cloud.yml --ref main -R "${{ github.repository }}"', YML)
        self.assertIn("if: ${{ !cancelled() && github.ref == 'refs/heads/main' }}", YML)
        self.assertIn("actions: write                    # only to start the next run", YML)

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
