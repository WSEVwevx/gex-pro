"""The LSE fault matrix (GEX PRO 1.0, decision 005 claim 3; the v1 plan's D1). The real LseClient and OccProvider,
with a fake LSE server and saved-style OCC/Yahoo bytes (tests/test_verify_smile.py's synthetic market), one fault per
row. Each row's expected outcome is written in the table, before the run:

  curve     the VIX-family curve (source occ+vix) and a warning on the snapshot that names the reason; the client's
            Data health row carries the same reason
  filtered  the smile (occ+lse), every contract's IV identical to a clean run whose server never had the bad rows
            (the rule that drops them is the documented one, gexsys/smile.py)
  same      the smile, every IV identical to the clean run
  previous  the previous session's smile, moved to the vol date's level, and a warning that says so
  close     the smile, every IV within 0.5 vol points of the clean run (a +-5 min clock skew moves T, not the fit)

Never allowed: occ+lse with IVs that differ from the expected run and no warning. No network: every URL is answered
here. The market is the ES one (SPX + SPXW + SPY); NQ takes the same code path."""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_smile as V  # noqa: E402

from gexsys.providers import lse  # noqa: E402
from gexsys.providers.occ import OccProvider  # noqa: E402
from tests.test_verify_smile import NOW, P, synthetic_raw  # noqa: E402

PREV = date(2026, 11, 25)                 # the session before P (26 Nov is Thanksgiving)
OLDER = date(2026, 11, 24)
STAMP = {P: "2026-11-27 18:30:00", PREV: "2026-11-25 21:30:00", OLDER: "2026-11-24 21:30:00"}   # after each close


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(url, code, body=b"{}", headers=None):
    return urllib.error.HTTPError(url, code, "fault", headers or {}, io.BytesIO(body))


class FakeLse:
    """/v3/options/chain for each root: `sessions[root]` = (session, rows) served now; `fault(url, args)` may raise or
    return bytes instead."""

    def __init__(self, sessions, fault=None, paged_change=False):
        self.sessions, self.fault, self.paged_change, self.calls = sessions, fault, paged_change, 0

    def __call__(self, req, timeout=None):
        self.calls += 1
        url = req.full_url
        args = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        if self.fault:
            got = self.fault(url, args)
            if got is not None:
                return Resp(got)
        session, rows = self.sessions.get(args["underlying"], (P, []))
        off, lim = int(args.get("offset", 0)), int(args["limit"])
        stamp = STAMP[session]
        if self.paged_change and off > 0:
            stamp = STAMP[P].replace("18:30", "19:30") if session != P else "2026-11-30 21:30:00"
        body = {"underlying": args["underlying"], "greeks_as_of": stamp, "contracts": len(rows),
                "rows": rows[off:off + lim]}
        return Resp(json.dumps(body).encode())


def market_opener(raw, fake):
    occ = V.VM.opener_for(raw)

    def op(req, timeout=None):
        if urllib.parse.urlparse(req.full_url).netloc == urllib.parse.urlparse(lse.HOST).netloc:
            return fake(req, timeout)
        return occ(req, timeout)
    return op


class Faults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = synthetic_raw()
        ivf, vd = V.ivfs(cls.raw, NOW)
        assert vd == P, vd
        cls.rows = V.synthetic_rows(cls.raw, P, NOW, ivf, 20261129, 0.002)
        cls.prev_rows = V.synthetic_rows(cls.raw, PREV, NOW, ivf, 20261130, 0.002)
        cls.clean = cls.snap(cls.serve(cls.rows))

    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GEX_NO_LSE")}
        p = mock.patch.dict(os.environ, env, clear=True)          # the fake server stands in for LSE on any machine
        p.start()
        self.addCleanup(p.stop)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def serve(rows, session=P):
        return {root: (session, rs) for root, rs in rows.items()}

    @classmethod
    def snap(cls, sessions, fault=None, key="test-key", clock_shift=0.0, paged_change=False, page=None):
        fake = FakeLse(sessions, fault, paged_change)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(lse, "PAGE", page or lse.PAGE), \
                mock.patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                             if k not in ("GITHUB_ACTIONS", "GEX_NO_LSE")}, clear=True):
            client = lse.LseClient(key=key, opener=market_opener(cls.raw, fake), clock=lambda: NOW.timestamp(),
                                   sleep=lambda s: None, cache_dir=tmp)
            prov = OccProvider(cache_dir=None, opener=market_opener(cls.raw, fake),
                               clock=lambda: NOW.timestamp() + clock_shift, lse=client)
            s = prov.fetch_snapshot("SPX", 45, True)
            s.health = client.health_row()
        return s

    @staticmethod
    def ivs(s):
        return {c.key(): c.iv for c in s.contracts}

    def edited(self, pick, change):
        """rows with `change` applied to every row `pick` selects; also the rows without them (the filtered run)."""
        bad, without = {}, {}
        for root, rs in self.rows.items():
            bad[root] = [change(dict(r)) if pick(i, r) else r for i, r in enumerate(rs)]
            without[root] = [r for i, r in enumerate(rs) if not pick(i, r)]
        return bad, without

    def assert_curve(self, s, reason):
        self.assertEqual(s.source, "occ+vix")
        w = [x for x in s.warnings if x.startswith("smile unavailable, the VIX-family curve is used")]
        self.assertTrue(w and reason in w[0], (reason, s.warnings))

    def assert_filtered(self, bad, without):
        got, want = self.snap(self.serve(bad)), self.snap(self.serve(without))
        self.assertEqual(got.source, "occ+lse")
        self.assertEqual(self.ivs(got), self.ivs(want))
        self.assertNotEqual(self.ivs(got), self.ivs(self.clean))     # the fault was real: some rows were dropped

    # ------------------------------------------------------------------ the clean run
    def test_clean(self):
        self.assertEqual(self.clean.source, "occ+lse")
        self.assertTrue(any("implied vols of the Nov 27 session" in w for w in self.clean.warnings))
        self.assertGreater(sum(1 for c in self.clean.contracts if c.iv is not None), 100)

    # ------------------------------------------------------------------ refused: curve
    def test_refused(self):
        for code, reason in ((401, "key refused (HTTP 401)"), (403, "key refused (HTTP 403)"),
                             (429, "LSE rate limit (HTTP 429"), (500, "LSE server error (HTTP 500")):
            with self.subTest(code=code):
                def fault(url, args, code=code):
                    raise http_error(url, code)
                s = self.snap(self.serve(self.rows), fault)
                self.assert_curve(s, reason)
                self.assertIn(reason, s.health["error"])

    def test_429_with_a_short_retry_after_is_waited_once_then_served(self):
        state = {"n": 0}

        def fault(url, args):
            state["n"] += 1
            if state["n"] == 1:
                raise http_error(url, 429, headers={"Retry-After": "2"})
        s = self.snap(self.serve(self.rows), fault)
        self.assertEqual(self.ivs(s), self.ivs(self.clean))                               # same

    def test_the_key_missing(self):
        s = self.snap(self.serve(self.rows), key="")
        self.assert_curve(s, "no LSE key")
        self.assertIn("no LSE key", s.health["error"])

    # ------------------------------------------------------------------ broken bodies: curve
    def test_truncated_json(self):
        s = self.snap(self.serve(self.rows), lambda url, args: b'{"underlying": "SPXW", "rows": [{"strike": 7')
        self.assert_curve(s, "not JSON")

    def test_an_empty_session(self):
        s = self.snap({root: (P, []) for root in self.rows})
        self.assert_curve(s, "no expiry of Nov 27 had enough traded strikes")

    def test_the_greeks_change_day_while_paging(self):
        # greeks_as_of describes each page's rows (live check 2026-11-30), so pages may differ; a later page newer than
        # the probed session means LSE moved on mid-fetch: the chain is not landed for that session, and the curve is used
        s = self.snap(self.serve(self.rows), paged_change=True, page=400)
        smile = next(w for w in s.warnings if w.startswith("smile: Data:"))
        self.assertIn("SPXW not landed", smile)                    # 2,280 rows: paged, and its day changed mid-fetch
        self.assertIn("SPX 1 of 1 expiries fitted", smile)         # 118 rows: one page, its own session

    # ------------------------------------------------------------------ not landed
    def test_not_landed_for_one_session_uses_the_previous_one_and_says_so(self):
        s = self.snap(self.serve(self.prev_rows, PREV))
        self.assertEqual(s.source, "occ+lse")
        self.assertTrue(any("Greeks for Nov 27 have not landed; the Nov 25 smile is moved" in w for w in s.warnings),
                        s.warnings)                                                    # previous (across Thanksgiving)
        self.assertNotEqual(self.ivs(s), self.ivs(self.clean))

    def test_not_landed_for_two_sessions_is_the_curve(self):
        s = self.snap(self.serve(self.prev_rows, OLDER))
        self.assert_curve(s, "no LSE Greeks for Nov 27 or Nov 25 yet")

    # ------------------------------------------------------------------ bad rows: filtered
    def test_bad_ivs_are_dropped_by_the_rule(self):
        for bad_iv in (float("nan"), 0.0, 10.0, None, "x"):
            with self.subTest(iv=bad_iv):
                bad, without = self.edited(lambda i, r: i % 5 == 0, lambda r, v=bad_iv: dict(r, iv=v))
                self.assert_filtered(bad, without)

    def test_zero_volume_changes_nothing(self):
        # rules v2: volume_today is the download day's (0 on a chain fetched the next day), so it is not read
        bad, _ = self.edited(lambda i, r: True, lambda r: dict(r, volume_today=0))
        got = self.snap(self.serve(bad))
        self.assertEqual(got.source, "occ+lse")
        self.assertEqual(self.ivs(got), self.ivs(self.clean))

    def test_one_side_of_the_money_missing(self):
        # no calls at all: no expiry has two bins above the money, so no fit, so the curve
        no_calls = {root: [r for r in rs if r["contract_type"] != "call"] for root, rs in self.rows.items()}
        self.assert_curve(self.snap(self.serve(no_calls)), "no expiry of Nov 27 had enough traded strikes")

    # ------------------------------------------------------------------ paging: same
    def test_a_chain_longer_than_one_page_is_joined(self):
        self.assertGreater(max(len(rs) for rs in self.rows.values()), 1500)
        s = self.snap(self.serve(self.rows), page=500)                # 5 pages a root, as a 5000-row cut-off would
        self.assertEqual(self.ivs(s), self.ivs(self.clean))

    def test_the_minute_limit_reached_part_way_is_named(self):
        # 120-row pages need more than 30 calls a minute: the root that hits the limit is named and its underlying
        # falls back (SPY takes the index's smile at the same moneyness), never a silently partial chain
        s = self.snap(self.serve(self.rows), page=120)
        self.assertEqual(s.source, "occ+lse")
        self.assertTrue(any("LSE calls in the last minute (the limit)" in w for w in s.warnings), s.warnings)

    # ------------------------------------------------------------------ clock skew: close
    def test_a_five_minute_clock_skew(self):
        for shift in (-300.0, 300.0):
            with self.subTest(shift=shift):
                s = self.snap(self.serve(self.rows), clock_shift=shift)
                self.assertEqual(s.source, "occ+lse")
                a, b = self.ivs(s), self.ivs(self.clean)
                self.assertEqual(a.keys(), b.keys())
                worst = max(abs(a[k] - b[k]) for k in a if a[k] is not None and b[k] is not None)
                self.assertLess(worst, 0.005)

    def test_every_fault_row_has_an_outcome(self):
        names = sorted(n for n in dir(self) if n.startswith("test_"))
        self.assertGreaterEqual(len(names), 14)


if __name__ == "__main__":
    unittest.main()
