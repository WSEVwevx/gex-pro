"""Fix 5 (owner, 12 Dec 2026): the studies also run on the Tradier record, locally. The same code reads either series;
the Tradier one never reaches the hosted build; Edge lab rows that are still too few get a first-verdict estimate."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from gexpro import studies as ST
from gexpro.quant import QuantComponent


class Folder(unittest.TestCase):
    def test_a_record_folder_reads_as_the_branch_dict(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = Path(tmp)
            for rel, b in {"sessions/2026-12-07_NQ.json": b"{}", "minutes/2026-12-07_NQ.json": b"[]",
                           "pastes/2026-12-07_NQ.txt": b"p", "history.csv": b"h\n", "created.txt": b"x",
                           "record_backup.json": b"{}"}.items():
                (r / rel).parent.mkdir(parents=True, exist_ok=True)
                (r / rel).write_bytes(b)
            self.assertEqual(ST.read_folder(r), {"history.csv": b"h\n", "minutes/2026-12-07_NQ.json": b"[]",
                                                 "pastes/2026-12-07_NQ.txt": b"p", "sessions/2026-12-07_NQ.json": b"{}"})
            self.assertEqual(ST.read_folder(r / "none"), {})

    def test_the_series_picks_its_source(self):
        with mock.patch.object(ST, "read_folder", return_value={"a": b"1"}) as rf, \
                mock.patch.object(ST.L, "read_branch", return_value={"b": b"2"}) as rb:
            self.assertEqual(ST.record_files("tradier"), {"a": b"1"})
            self.assertEqual(ST.record_files("main"), {"b": b"2"})
            rf.assert_called_once()
            rb.assert_called_once()


class FirstVerdict(unittest.TestCase):
    def test_by_hand(self):
        # 7-11 Dec 2026: 5 trading days, 4 trades -> 0.8 a day; 30 needed: 26 more / 0.8 = 32.5 -> 33 trading days
        row = {"n": 4, "min_n": 30, "status": "few"}
        got = ST.first_verdict(row, "2026-12-07", "2026-12-11")
        self.assertEqual(got, ST.trading_days_after("2026-12-11", 33))
        self.assertIsNone(ST.first_verdict(dict(row, n=0), "2026-12-07", "2026-12-11"))       # no pace
        self.assertIsNone(ST.first_verdict(dict(row, status="none"), "2026-12-07", "2026-12-11"))
        self.assertIsNone(ST.first_verdict(row, None, None))


class Route(unittest.TestCase):
    def test_local_only_and_never_in_the_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            off = ST.StudiesComponent(Path(tmp))
            code, body = off.routes()["/api/studies"]({"series": ["tradier"]})
            self.assertEqual(code, 404)
            seen = []
            with mock.patch.object(ST, "current", side_effect=lambda s, series="main": seen.append(series) or {}):
                ST.StudiesComponent(Path(tmp), tradier=True).routes()["/api/studies"]({"series": ["tradier"]})
                ST.StudiesComponent(Path(tmp), tradier=True).build_static(Path(tmp) / "data", Path(tmp))
            self.assertEqual(seen, ["tradier", "main"])

    def test_each_series_keeps_its_own_file(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ST, "key", side_effect=lambda s="main": s), \
                mock.patch.object(ST, "compute", side_effect=lambda s="main": {"series": {"id": s}}):
            ST.current(Path(tmp), "tradier")
            ST.current(Path(tmp))
            self.assertEqual(json.loads((Path(tmp) / "studies-tradier.json").read_text())["series"]["id"], "tradier")
            self.assertEqual(json.loads((Path(tmp) / "studies.json").read_text())["series"]["id"], "main")


class Quant(unittest.TestCase):
    def test_edge_lab_prefers_the_growing_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = QuantComponent.__new__(QuantComponent)
            q.state, q._count_started = Path(tmp), float("inf")
            (Path(tmp) / "studies.json").write_text('{"series": {"name": "main track record"}}')
            self.assertEqual(q.studies()["series"]["name"], "main track record")
            (Path(tmp) / "studies-tradier.json").write_text('{"series": {"name": "Tradier record (this PC)"}}')
            self.assertEqual(q.studies()["series"]["name"], "Tradier record (this PC)")


class Paused(unittest.TestCase):
    def test_a_stopped_series_gets_no_date(self):
        # the main record: graded through 20 Nov; 12 Dec is long past 5 closes
        st = {"rows": {"x": {"n": 3, "min_n": 30, "status": "few"}}}
        sessions = [{"session": "2026-11-18", "market": "NQ"}, {"session": "2026-11-20", "market": "NQ"}]
        with mock.patch.object(ST.R, "definition", side_effect=RuntimeError("stop")):
            try:
                ST.payload({}, {}, {}, sessions, {}, {"NQ": {"graded_through": "2026-11-20"}},
                           now=datetime(2026, 12, 12, tzinfo=timezone.utc), strategies={"NQ": st})
            except (RuntimeError, KeyError):
                pass
        self.assertNotIn("first_verdict", st["rows"]["x"])
        live = {"rows": {"x": {"n": 3, "min_n": 30, "status": "few"}}}
        with mock.patch.object(ST.R, "definition", side_effect=RuntimeError("stop")):
            try:
                ST.payload({}, {}, {}, sessions, {}, {"NQ": {"graded_through": "2026-11-20"}},
                           now=datetime(2026, 11, 21, tzinfo=timezone.utc), strategies={"NQ": live})
            except (RuntimeError, KeyError):
                pass
        self.assertIn("first_verdict", live["rows"]["x"])


class Rebuilt(unittest.TestCase):
    def test_counts_only_used_sessions_frozen_late(self):
        files = {"sessions/a.json": json.dumps({"session": "2026-12-07", "market": "NQ", "plan": {"rebuilt": {"late": True}}}).encode(),
                 "sessions/b.json": json.dumps({"session": "2026-12-08", "market": "NQ", "plan": {}}).encode(),
                 "sessions/c.json": json.dumps({"session": "2026-12-09", "market": "NQ", "plan": {"rebuilt": {"late": True}}}).encode()}
        used = [{"session": "2026-12-07", "market": "NQ"}, {"session": "2026-12-08", "market": "NQ"}]
        self.assertEqual(ST.rebuilt_count(files, used), 1)


class Empty(unittest.TestCase):
    def test_an_empty_tradier_series_says_so(self):
        with mock.patch.object(ST, "read_folder", return_value={}):
            x = ST.compute("tradier")
        self.assertEqual(x["unavailable"], "the Tradier record (this PC) has no graded session with a 1-minute record yet")
        self.assertEqual(x["series"]["sessions"], 0)
