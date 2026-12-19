"""The cloud's own levels-ledger rows (Phase 2.2; owner, STOP 1, 14 Dec 2026): each capture in the private repo writes the
rows of the paste slots since the previous capture of its ET day, from that capture and the day's seal, inside its own
tar.gz (sealed by GitHub's upload time); the PC's pull adds them where it has no row, as written, with their proof."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from gexpro import cloud_capture as cc
from gexpro import ledger
from gexsys import marketcal
from tests.test_cloud_capture import FakeGh, make_capture

UTC = timezone.utc
D = date(2026, 12, 15)                 # a Tuesday


def et(h, mi, s=0):
    return datetime(2026, 12, 15, h, mi, s, tzinfo=marketcal.NY).astimezone(UTC)


def snap(t: datetime, factor: float, zg: float = 25500.0) -> tuple[str, dict]:
    key = f"NQ-TRADIER/{t:%Y%m%d}/{t:%H%M%S_%f}"
    return key, {"asof": t.isoformat(), "status": "OK", "capture": "cloud", "provider": "TRADIER", "chain": "tradier",
                 "regime": "negative", "net": -1e9, "ref_price": 25600.0,
                 "zero_gamma": {"price": zg}, "call_wall": {"price": 26000.0}, "put_wall": {"price": 25000.0},
                 "futures_map": {"factor": factor, "offset": 0.0, "method": "ratio"}}


class Writer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.rel = {}

    def tearDown(self):
        self.tmp.cleanup()

    def upload(self, started: datetime, *snaps):
        src = self.t / f"src{started:%H%M%S}"
        make_capture(src, dict(snaps))
        tag, tgz, sha = cc.pack(src, self.t / "rel", started)
        self.rel.setdefault(tag, {}).update({tgz.name: tgz, sha.name: sha})
        return tag

    def this_capture(self, *snaps) -> Path:
        out = self.t / "out"
        make_capture(out, dict(snaps))
        return out

    def rows(self, out: Path, market="NQ"):
        return ledger.read_rows(out / "ledger" / f"{market}-TRADIER" / f"{D.isoformat()}.jsonl")

    def test_each_capture_writes_the_slots_since_the_previous_one(self):
        self.upload(et(9, 20, 15), snap(et(9, 20, 40), 1.0040))           # the seal: the mapping frozen with the plan
        self.upload(et(9, 30, 15), snap(et(9, 30, 40), 1.0050, 25510.0))
        out = self.this_capture(snap(et(9, 45, 40), 1.0060, 25520.0))    # this capture: after its own slot
        got = cc.write_ledger(out, et(9, 46, 5), ["NQ"], gh=FakeGh(self.rel))
        self.assertEqual(got, {"rows": 1, "why": None})
        (row,) = self.rows(out)
        self.assertEqual(row["slot"], et(9, 45).astimezone(marketcal.NY).isoformat())
        self.assertEqual((row["writer"], row["source"], row["market"]), ("cloud", "TRADIER", "NQ"))
        self.assertEqual(row["calc"]["asof"], et(9, 30, 40).isoformat())  # never this capture's own (after the slot)
        self.assertEqual(row["map"]["factor"], 1.0040)                      # frozen with the plan: the seal's
        self.assertEqual(row["map"]["kind"], "frozen with the plan before 9:30 AM ET")
        zg = next(x for x in row["calc"]["levels"] if x["name"] == "zero_gamma")
        self.assertEqual(zg["fut"], round(25510.0 * 1.0040, 2))
        self.assertIsNone(row["rebuilt"])
        self.assertEqual(row["payload_why"], "a cloud capture keeps no paste: the paste is frozen on this PC")

    def test_the_930_row_takes_the_seal(self):
        self.upload(et(9, 20, 15), snap(et(9, 20, 40), 1.0040))
        out = self.this_capture(snap(et(9, 30, 40), 1.0050))
        got = cc.write_ledger(out, et(9, 31, 5), ["NQ"], gh=FakeGh(self.rel))
        self.assertEqual(got["rows"], 1)
        (row,) = self.rows(out)
        self.assertEqual(row["slot"], et(9, 30).astimezone(marketcal.NY).isoformat())
        self.assertEqual(row["calc"]["asof"], et(9, 20, 40).isoformat())
        self.assertEqual(row["state"], "ETH")                                # the overnight limit (35 min) holds it

    def test_a_failed_capture_leaves_its_slots_to_the_next(self):
        self.upload(et(9, 20, 15), snap(et(9, 20, 40), 1.0040))
        self.upload(et(9, 30, 15), snap(et(9, 30, 40), 1.0050))
        # 9:45 failed (nothing uploaded); the 10:00 capture writes 9:45 and 10:00
        out = self.this_capture(snap(et(10, 0, 40), 1.0060))
        got = cc.write_ledger(out, et(10, 1, 5), ["NQ"], gh=FakeGh(self.rel))
        rows = self.rows(out)
        self.assertEqual(got["rows"], 2)
        self.assertEqual([r["slot"][11:16] for r in rows], ["09:45", "10:00"])
        self.assertEqual(rows[0]["calc"]["asof"], et(9, 30, 40).isoformat())
        self.assertIsNone(rows[1]["calc"])                                    # 9:30:40 is 29 min before 10:00
        self.assertIn("16 minutes before the slot", rows[1]["why"])

    def test_the_seal_writes_none_and_says_why(self):
        out = self.this_capture(snap(et(9, 20, 40), 1.0040))
        self.assertEqual(cc.write_ledger(out, et(9, 21, 5), ["NQ"], gh=FakeGh(self.rel)),
                         {"rows": 0, "why": "no earlier capture today: the rows start with the next capture"})
        self.assertFalse((out / "ledger").exists())

    def test_an_unreadable_release_or_a_bad_checksum_writes_none(self):
        class Down(FakeGh):
            def asset_info(self, tag):
                raise RuntimeError("HTTP 502")
        out = self.this_capture(snap(et(9, 45, 40), 1.006))
        self.assertIn("could not be read (HTTP 502)", cc.write_ledger(out, et(9, 46), ["NQ"], gh=Down({}))["why"])
        tag = self.upload(et(9, 30, 15), snap(et(9, 30, 40), 1.0050))
        sha = next(p for n, p in self.rel[tag].items() if n.endswith(".sha256"))
        sha.write_text("0" * 64 + "\n")
        self.assertIn("SHA-256 differs", cc.write_ledger(out, et(9, 46), ["NQ"], gh=FakeGh(self.rel))["why"])
        self.assertFalse((out / "ledger").exists())

    def test_only_the_markets_this_capture_made(self):
        self.upload(et(9, 20, 15), snap(et(9, 20, 40), 1.0040))
        out = self.this_capture(snap(et(9, 30, 40), 1.0050))
        cc.write_ledger(out, et(9, 31, 5), [], gh=FakeGh(self.rel))
        self.assertFalse((out / "ledger").exists())

    def test_a_slot_belongs_to_the_first_capture_started_at_or_after_it(self):
        self.upload(et(9, 20, 15), snap(et(9, 20, 40), 1.0040))
        self.upload(et(9, 30, 15), snap(et(9, 30, 40), 1.0050))
        out = self.this_capture(snap(et(9, 45, 30), 1.0060))
        # GitHub started this one a second early: 9:45 is left to the next capture, which starts after it
        got = cc.write_ledger(out, et(9, 46, 5), ["NQ"], gh=FakeGh(self.rel), started=et(9, 44, 59))
        self.assertEqual(got, {"rows": 0, "why": None})

    def test_a_failure_while_writing_rows_never_loses_the_capture(self):
        self.upload(et(9, 20, 15), snap(et(9, 20, 40), 1.0040))
        out = self.this_capture(snap(et(9, 30, 40), 1.0050))
        from unittest import mock
        with mock.patch.object(ledger, "build_row", side_effect=KeyError("asof")):
            got = cc.write_ledger(out, et(9, 31, 5), ["NQ"], gh=FakeGh(self.rel))
        self.assertEqual(got["rows"], 0)
        self.assertIn("the rows could not be written (KeyError", got["why"])

    def test_capture_names_give_their_start(self):
        self.assertEqual(cc.capture_time("cloud-20261215-092015.tar.gz"), et(9, 20, 15))
        self.assertIsNone(cc.capture_time("cloud-20261215-092015.tar.gz.sha256"))


class PullRows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "gexsys"
        self.c = cc.CloudCapture(self.base, workers=lambda: {}, gh=FakeGh({}))
        self.path = ledger.day_file(self.base / "ledger", "NQ-TRADIER", D)

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, hm, writer="cloud", note=None):
        h, m = hm
        return {"v": 1, "slot": et(h, m).astimezone(marketcal.NY).isoformat(), "writer": writer, "calc": None,
                "why": note or "w", "market": "NQ", "source": "TRADIER"}

    def test_added_where_the_pc_has_no_row_with_its_proof_and_never_twice(self):
        ledger.append_rows(self.path, [self.row((9, 30), writer="pc", note="the PC's own")])
        data = "".join(json.dumps(r) + "\n" for r in (self.row((9, 30)), self.row((9, 45)),
                                                      self.row((10, 0), writer="pc"))).encode()
        proof = {"release": "cloud-20261215", "asset": "cloud-20261215-094515.tar.gz", "sha256": "ab",
                 "uploaded_at": "2026-12-15T14:46:20+00:00"}
        self.assertEqual(self.c._ledger_rows("NQ-TRADIER", D.isoformat(), data, proof), 1)
        rows = ledger.read_rows(self.path)
        self.assertEqual([(r["slot"][11:16], r["writer"]) for r in rows], [("09:30", "pc"), ("09:45", "cloud")])
        self.assertEqual(rows[0]["why"], "the PC's own")                  # the first written wins
        self.assertEqual(rows[1]["proof"], proof)
        self.assertEqual(self.c._ledger_rows("NQ-TRADIER", D.isoformat(), data, proof), 0)
        self.assertEqual(len(ledger.read_rows(self.path)), 2)

    def test_the_audit_wants_each_cloud_row_sealed_after_it_was_written(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("la", Path(__file__).resolve().parents[1] / "tools" / "stress" / "lookahead_audit.py")
        la = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(la)
        slot = et(9, 45)
        r = {"v": 1, "slot": slot.astimezone(marketcal.NY).isoformat(), "day": D.isoformat(), "market": "NQ",
             "source": "TRADIER", "writer": "cloud", "calc": None, "why": "w",
             "written_at": (slot + timedelta(seconds=65)).isoformat()}
        due = {s.astimezone(marketcal.NY).isoformat() for s in ledger.slots(D)}
        bad = la._ledger_row(dict(r), "NQ-TRADIER", D.isoformat(), due, set(), ledger)
        self.assertEqual(bad, [f"L13 NQ-TRADIER/{D.isoformat()} {r['slot']}: a cloud row without its proof of time"])
        early = dict(r, proof={"uploaded_at": slot.isoformat()})
        self.assertIn("before it was written", la._ledger_row(early, "NQ-TRADIER", D.isoformat(), due, set(), ledger)[0])
        good = dict(r, proof={"uploaded_at": (slot + timedelta(seconds=80)).isoformat()})
        self.assertEqual(la._ledger_row(good, "NQ-TRADIER", D.isoformat(), due, set(), ledger), [])

    def test_a_pulled_capture_brings_its_rows(self):
        t = Path(self.tmp.name)
        src = t / "src"
        make_capture(src, {}, {f"ledger/NQ-TRADIER/{D.isoformat()}.jsonl": (json.dumps(self.row((9, 45))) + "\n").encode()})
        tag, tgz, sha = cc.pack(src, t / "rel", et(9, 45, 15))
        c = cc.CloudCapture(self.base, workers=lambda: {}, gh=FakeGh({tag: {tgz.name: tgz, sha.name: sha}}),
                            clock=lambda: et(9, 50).timestamp())
        c.pull(et(9, 50))
        (row,) = ledger.read_rows(self.path)
        self.assertEqual(row["proof"]["asset"], tgz.name)
        self.assertEqual(c.state["ledger_rows"], 1)


if __name__ == "__main__":
    unittest.main()
