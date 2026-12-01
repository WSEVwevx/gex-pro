"""tools/verify_livevol.py: the independent live recount (gate 2). Offline: synthetic OCC rows and trades, no network,
no LSE data."""
import contextlib
import io
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_livevol as V  # noqa: E402

NOW = datetime(2026, 12, 1, 20, 44, 45, tzinfo=timezone.utc)      # Tue 15:44:45 ET, during the session


def occ(rows):
    lines = ["Series Search Results for SPX"]
    for root, d, k in rows:
        lines.append(f"{root}\t\t{d.year}\t{d.month:02d}\t{d.day:02d}\t{int(k)}\t000\tC P\t100\t200\t0")
    return ("\n".join(lines) + "\n").encode()


class Basket(unittest.TestCase):
    """The engine keeps an expiry while it is at most 45 days from NOW, to the second (engine.select_basket). Found on
    1 Dec: the recount used calendar days, so at 15:44 it kept a 16:00 expiry 45.011 days away and its GEX differed."""

    def legs(self, now):
        raw = {"occ_SPX": occ([("SPXW", date(2026, 12, 1), 7000), ("SPXW", date(2027, 1, 14), 7000),
                               ("SPXW", date(2027, 1, 15), 7000)])}
        legs, _ = V.legs_0dte(raw, "SPX", now, lambda e, k: 0.2)
        return sorted({x["d"] for x in legs})

    def test_in_session_drops_the_expiry_past_45_days(self):
        self.assertEqual(self.legs(NOW), [date(2026, 12, 1), date(2027, 1, 14)])

    def test_after_the_close_45_days_exactly_is_kept(self):
        after = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)   # 16:00 ET: Jan 15 16:00 is 45.000 days away
        self.assertEqual(self.legs(after), [date(2027, 1, 14), date(2027, 1, 15)])

    def test_each_leg_has_both_sides(self):
        raw = {"occ_SPX": occ([("SPXW", date(2026, 12, 2), 7000)])}
        legs, strikes = V.legs_0dte(raw, "SPX", NOW, lambda e, k: 0.2)
        self.assertEqual(sorted((x["cp"], x["oi"]) for x in legs), [("C", 100.0), ("P", 200.0)])
        self.assertEqual(strikes, [7000])


class Solver(unittest.TestCase):
    def test_round_trip(self):
        for call in (True, False):
            p = V.price(7000, 7050, 10 / 365, 0.013, 0.18, call)
            self.assertAlmostEqual(V.solve(p, 7000, 7050, 10 / 365, 0.013, call), 0.18, places=9)


class NeverAVacuousPass(unittest.TestCase):
    def test_no_saved_minutes_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("gexsys.providers.lse.default_cache_dir", return_value=Path(tmp)), \
                mock.patch.object(sys, "argv", ["verify_livevol.py", "2026-12-01"]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(V.main(), 1)
        self.assertIn("no saved minutes", out.getvalue())


class Every(unittest.TestCase):
    def run_every(self, n, names, diffs=()):
        seen = []

        def compare(raw, ticks, now):
            seen.append(now)
            return 1 if len(seen) in diffs else 0
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "stream" / "2026-12-02"
            day.mkdir(parents=True)
            for name in names:
                (day / f"{name}.json.gz").write_bytes(b"")
            with mock.patch("gexsys.providers.lse.default_cache_dir", return_value=Path(tmp)), \
                    mock.patch("gexsys.providers.lse_stream.replay", return_value={"x": {}}), \
                    mock.patch.object(V.VM, "fetch_all", return_value={}) as fetch, \
                    mock.patch.object(V, "compare", side_effect=compare), \
                    mock.patch.object(sys, "argv", ["verify_livevol.py", "2026-12-02", "--every", str(n)]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                code = V.main()
        return code, [t.astimezone(V.NY).strftime("%H%M%S") for t in seen], out.getvalue(), fetch.call_count

    def test_one_in_n_plus_the_last_with_one_fetch(self):
        names = ["093100", "093200", "093300", "093400", "093500"]
        code, seen, out, fetches = self.run_every(2, names)
        self.assertEqual(seen, ["093100", "093300", "093500"])
        self.assertEqual((code, fetches), (0, 1))
        self.assertIn("ALL MATCH at every one", out)
        code, seen, _, _ = self.run_every(3, names)
        self.assertEqual(seen, ["093100", "093400", "093500"])           # the last minute is always checked

    def test_check_py_skips_without_saved_minutes_and_never_passes(self):
        import check
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("gexsys.providers.lse.default_cache_dir", return_value=Path(tmp)):
            ok, out = check.livevol()
            self.assertIsNone(ok)
            self.assertIn("SKIP", out)
            day = Path(tmp) / "stream" / "2026-12-02"
            day.mkdir(parents=True)
            (day / "093100.json.gz").write_bytes(b"")
            with mock.patch.object(check, "run", return_value=(True, "ALL MATCH at every one")) as run:
                self.assertTrue(check.livevol()[0])
            self.assertEqual(run.call_args[0][0], ["tools/verify_livevol.py", "2026-12-02", "--every", "30"])

    def test_a_difference_is_named_and_counted(self):
        code, _, out, _ = self.run_every(1, ["093100", "093200"], diffs=(2,))
        self.assertEqual(code, 1)
        self.assertIn("differences at 09:32:00", out)


if __name__ == "__main__":
    unittest.main()
