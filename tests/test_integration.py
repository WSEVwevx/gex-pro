"""Integration tests: config -> pipeline -> storage -> alerts -> HTTP service, plus export round trip."""
import json
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.request
from glob import glob
from http.server import ThreadingHTTPServer
from pathlib import Path

from gexsys import config as cfgmod
from gexsys import engine as eng
from gexsys.alerts import AlertConfig, AlertEngine
from gexsys.export import parse_payload, pine_payload
from gexsys.pipeline import run_once
from gexsys.providers.synthetic import SyntheticProvider, make_chain
from gexsys.replay import sensitivity, stability
from feeds.component import FeedsComponent
from gexpro.server import make_handler
from gexsys.component import GexComponent
from gexsys.service import MarketWorker
from gexsys.storage import SnapshotStore

ROOT = Path(__file__).resolve().parent.parent


def synth_cfg(tmp, **extra):
    d = {"market": "NQ", "source": "NDX", "provider": {"name": "synthetic", "live_clock": False},
         "futures_ref": {"mode": "synthetic_basis", "factor": 1.01}, "storage": {"root": tmp}}
    d.update(extra)
    return cfgmod.from_dict(d)


class TestConfig(unittest.TestCase):
    def test_example_configs_validate(self):
        files = glob(str(ROOT / "configs" / "*.json"))
        self.assertGreaterEqual(len(files), 4)
        for f in files:
            cfgmod.load(f)

    def test_rejects_typos_and_invalid_combos(self):
        base = {"market": "NQ", "source": "NDX", "provider": {"name": "synthetic"}}
        for bad in ({**base, "engin": {}}, {**base, "engine": {"max_dt": 3}}, {**base, "source": "SPX"},
                    {**base, "source": "QQQ", "mapping": {"method": "offset"}},
                    {**base, "source": "NQ_FOP", "provider": {"name": "occ"}},
                    {**base, "provider": {"name": "occ"}, "futures_ref": {"mode": "synthetic_basis"}},
                    {**base, "provider": {"name": "tradier"}}):
            with self.assertRaises(eng.ConfigError):
                cfgmod.from_dict(bad)


class TestRepublish(unittest.TestCase):
    def test_new_paste_format_republishes_at_once(self):
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp))
            w.notify_desktop = lambda *a, **k: False
            now = datetime(2026, 11, 18, 15, 10, tzinfo=timezone.utc)    # fixed: a real clock crossing a slot (18:00) failed it
            w.step(now)
            pub = dict(w.published)
            w._maybe_publish(now)
            self.assertEqual(w.published["published_at"], pub["published_at"])        # same format: wait for the next slot
            w.published["payload"] = w.published["payload"].replace("fv=", "old=")    # a paste from before version 2
            w._maybe_publish(now + timedelta(minutes=1))                                # the same slot
            self.assertNotEqual(w.published["published_at"], pub["published_at"])
            self.assertIn("fv=", w.published["payload"])


class TestPipeline(unittest.TestCase):
    def test_seeded_history_is_not_a_previous_result(self):
        # snapshots restored from the state-seed branch carry levels only; the next run must not diff against them
        with tempfile.TemporaryDirectory() as tmp:
            c = synth_cfg(tmp)
            store = SnapshotStore(tmp)
            store.save("NQ-SYNTHETIC", {"asof": "2026-10-19T15:00:00+00:00", "status": "OK", "seeded": True,
                                         "zero_gamma": {"price": 1.0}, "heat": {"base": 0, "w": 1, "v": [1]}})
            r = run_once(c, cfgmod.make_provider(c), store)
            self.assertIsNone(r["delta"])

    def test_run_twice_produces_delta_and_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = synth_cfg(tmp)
            prov = cfgmod.make_provider(c)
            store = SnapshotStore(tmp)
            r1 = run_once(c, prov, store)
            self.assertIsNone(r1["delta"])
            self.assertEqual(r1["mapped"]["mapping"]["method"], "ratio")
            r2 = run_once(c, prov, store)
            self.assertIsNotNone(r2["delta"])
            self.assertGreaterEqual(len(list(store.iter_summaries("NQ-SYNTHETIC"))), 1)
            self.assertIn("snapshots", stability(store.iter_summaries("NQ-SYNTHETIC")))

    def test_no_futures_ref_means_live_mapping_in_pine(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = synth_cfg(tmp, futures_ref={"mode": "none"})
            r = run_once(c, cfgmod.make_provider(c))
            self.assertIsNone(r["mapped"])
            self.assertIn("TradingView", r["summary"]["mapping_note"])
            self.assertIn("fac=0;", r["pine"])

    def test_an_index_price_without_a_time_is_mapped_at_the_fetch_time(self):
        # Tradier's NDX (a derived value) has no quote time; the basis is looked up at the snapshot's fetch time
        from types import SimpleNamespace
        from datetime import datetime, timezone
        from unittest import mock
        from gexsys import pipeline
        t = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
        snap = SimpleNamespace(spot=26602.68, spot_time=None, fetched_at=t)
        cfg = SimpleNamespace(futures_ref={"mode": "observed"}, source="NDX", market="NQ")
        with mock.patch("gexsys.basis.observed_basis", return_value=(1.0106, t, "measured")) as ob:
            fp, ft, mode, sp, stime = pipeline._futures_ref(cfg, snap, None)
        ob.assert_called_once_with("NDX", t)
        self.assertEqual((round(fp, 2), ft, mode, sp, stime), (round(26602.68 * 1.0106, 2), t, "measured", 26602.68, t))
        snap.spot = None                                   # no price at all: still nothing to map
        self.assertEqual(pipeline._futures_ref(cfg, snap, None)[2], "none")

    def test_the_forward_path_runs_on_the_tradier_chain_only(self):
        # it needs live two-sided quotes; OCC (none) and LSE (trades) keep the quoted price and the old path
        import dataclasses
        with tempfile.TemporaryDirectory() as tmp:
            c = synth_cfg(tmp, engine={"forward_math": True})
            prov = cfgmod.make_provider(c)
            seen = []
            real = eng.compute
            for source in ("synthetic", "tradier"):
                class P:
                    def fetch_snapshot(self, *a, _s=source):
                        return dataclasses.replace(prov.fetch_snapshot(*a), source=_s)
                with mock.patch("gexsys.engine.compute", side_effect=lambda s, cfg, **k: seen.append(cfg.forward_math) or real(s, cfg, **k)):
                    run_once(c, P())
            self.assertFalse(seen[0])
            self.assertTrue(seen[-1])

    def test_futures_options_csv_identity(self):
        c = cfgmod.from_dict({"market": "MES", "source": "ES_FOP", "provider": {
            "name": "csv", "path": str(ROOT / "tests" / "data" / "es_fop_sample.csv")},
            "engine": {"max_dte": 120, "min_profile_coverage": 0.5}})
        prov = cfgmod.make_provider(c)
        # the fixture is dated 2026-10-20; pin "now" so expirations are in the future
        snap = prov.fetch_snapshot("ES_FOP")
        res = eng.compute(snap, c.engine, asof=snap.spot_time)
        self.assertNotEqual(res.status, "UNAVAILABLE")
        self.assertGreater(sum(1 for r in res.rows if r.gamma_quality.value == "CALC"), 0)


class TestClosedMarketStaleness(unittest.TestCase):
    """Outside cash hours the last close is the right reference, but nothing older than that close is
    (stress test E1, 2026-11-17: a Tuesday-evening chain stamped Sunday passed as fresh and ES zero gamma moved)."""
    def run_at(self, fetched, spot_time):
        from tests.util import chain, contract

        class One:
            name = "test"
            def fetch_snapshot(self, *a):
                cs = [contract(k, t, asof=fetched, days=3) for k in range(90, 111, 2) for t in "CP"]
                s = chain(cs, spot_time=spot_time)
                s.fetched_at = fetched
                return s
        with tempfile.TemporaryDirectory() as tmp:
            return run_once(synth_cfg(tmp), One())["summary"]["warnings"]

    def test_older_than_the_last_close_is_stale(self):
        from datetime import datetime, timezone
        tue_8pm = datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc)
        sun_745pm = datetime(2026, 11, 16, 0, 45, tzinfo=timezone.utc)
        self.assertTrue(any("stale" in w for w in self.run_at(tue_8pm, sun_745pm)))

    def test_the_last_close_itself_is_not_stale(self):
        from datetime import datetime, timezone
        sun_8pm = datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)           # Sunday evening, Friday's close
        fri_close = datetime(2026, 11, 13, 21, 0, tzinfo=timezone.utc)
        tue_8pm = datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc)
        tue_close = datetime(2026, 11, 17, 21, 0, tzinfo=timezone.utc)
        self.assertFalse(any("stale" in w for w in self.run_at(sun_8pm, fri_close)))
        self.assertFalse(any("stale" in w for w in self.run_at(tue_8pm, tue_close)))


class TestExport(unittest.TestCase):
    def test_round_trip(self):
        s = {"asof": "2026-10-20T15:00:00+00:00", "ref_price": 5800.0, "ref_quality": "DL", "positioning": "conventional",
             "unit": "usd_per_1pct", "net": 1.5e9, "regime": "POSITIVE", "status": "OK",
             "zero_gamma": {"price": 5750.0}, "zero_gamma_status": "ESTIMATE", "call_wall": {"price": 5900.0},
             "put_wall": {"price": 5700.0}, "max_positive": {"price": 5850.0}, "max_negative": {"price": 5650.0},
             "expected_move": {"one_sigma_points": 40.0}, "basket": ["2026-10-20", "2026-11-20"],
             "concentrations": [{"price": 5850.0, "sign": "+", "share": 0.2}, {"price": 5650.0, "sign": "-", "share": 0.1}]}
        p = pine_payload(s, "ES", "SPX", "ratio", delta={"zero_gamma": -5.0, "prev_regime": "NEGATIVE"})
        d = parse_payload(p)
        self.assertEqual(d["zg"], "5750.00")
        self.assertEqual(d["netb"], "1.5000")
        self.assertEqual(d["preg"], "NEG")
        self.assertEqual(d["tv"], "SP:SPX")
        self.assertEqual(d["levels"][1], (5650.0, "-", 0.1))
        self.assertNotIn("e+", p)
        self.assertNotIn("e-", p.replace("model=", "").replace("ref=", ""))

    def test_synthetic_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = synth_cfg(tmp)
            d = parse_payload(run_once(c, cfgmod.make_provider(c))["pine"])
            self.assertEqual((d["q"], d["oi"], d["gk"]), ("SYN", "SYN", "SYN"))


class TestAlerts(unittest.TestCase):
    def test_regime_change_shift_and_cooldown(self):
        sent, t = [], [1000.0]
        a = AlertEngine(AlertConfig(level_shift_ticks=10, cooldown_s=600), clock=lambda: t[0],
                        sender=lambda url, e: sent.append(e))
        prev = {"regime": "POSITIVE", "zero_gamma": {"price": 20000.0}}
        cur = {"regime": "NEGATIVE", "zero_gamma": {"price": 20010.0}}
        ev = a.evaluate("NQ", prev, cur, 0.25)
        self.assertEqual({e["type"] for e in ev}, {"regime_change", "level_shift"})
        self.assertEqual(a.evaluate("NQ", prev, cur, 0.25), [])          # cooldown
        t[0] += 601
        self.assertEqual(len(a.evaluate("NQ", prev, cur, 0.25)), 2)
        self.assertEqual(a.stale_check("NQ", t[0] - 5000)[0]["type"], "data_stale")


class _Empty:
    """Stand-in for every feed: calendar, posts, ticker quotes, screener (no network in tests)."""
    def get(self):
        return {"events": [], "posts": [], "quotes": [], "stocks": [], "totals": {}, "fetched_at": None}

    def charts(self, symbol=None):
        return {}


def app(workers):
    return [GexComponent.from_workers(workers), FeedsComponent(_Empty(), _Empty(), _Empty(), _Empty())]


class TestService(unittest.TestCase):
    def test_http_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp))
            w.step()
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app({"NQ": w})))
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            base = f"http://127.0.0.1:{httpd.server_address[1]}"

            def get(path):
                with urllib.request.urlopen(base + path) as resp:
                    return resp.read().decode()
            try:
                self.assertTrue(json.loads(get("/health"))["ok"])
                self.assertIn("profile", json.loads(get("/api/levels?market=NQ")))
                self.assertTrue(get("/api/pine?market=NQ").startswith("GEX1;"))
                self.assertIn("<title>", get("/"))
                with urllib.request.urlopen(base + "/assets/app.js") as resp:      # served as what it is, never guessed
                    self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
                self.assertIn("Lightweight Charts", get("/assets/lightweight-charts-4.2.0.js")[:200])   # the chart library: no outside CDN
                self.assertEqual(json.loads(get("/api/news"))["events"], [])              # the feeds component
                self.assertEqual(json.loads(get("/api/posts"))["posts"], [])
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_provider_down_keeps_last_result_and_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp))
            w.step()
            good = w.result

            def boom(*a, **k):
                raise ConnectionError("provider disconnected")
            w.provider.fetch_snapshot = boom
            w.step()
            self.assertIs(w.result, good)
            self.assertEqual(w.health()["status"], "degraded")
            self.assertIn("disconnected", w.health()["last_error"])


    def test_a_refusal_says_so_and_retries_in_15_minutes(self):
        """A free source can answer HTTP 403 (a Cloudflare block, no key involved, as on 2026-11-19):
        the message must not blame credentials, and the next try comes in 15 minutes, not an hour."""
        from gexsys.providers.base import AuthError
        from gexsys.service import AUTH_RETRY_S
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp))

            def refused(*a, **k):
                raise AuthError("HTTP 403: the provider refused the request")
            w.provider.fetch_snapshot = refused
            from datetime import datetime
            from gexsys.marketcal import NY
            t0 = time.time()
            w.step(datetime(2026, 11, 21, 12, 0, tzinfo=NY))          # Saturday: no paste slot nearby
            self.assertTrue(w.health()["last_error"].startswith("REFUSED: HTTP 403"))
            self.assertNotIn("credentials", w.health()["last_error"])
            self.assertEqual(AUTH_RETRY_S, 900)
            self.assertAlmostEqual(w.next_run - t0, AUTH_RETRY_S, delta=5)


class TestIndicatorSource(unittest.TestCase):
    def test_info_tracks_the_file(self):
        from gexsys.indicator import info
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "x.pine"
            f.write_text('//@version=6\nindicator("GEX PRO - NQ / ES")\nx = input.int(1, "a")\n', encoding="utf-8")
            a = info(f, with_changes=False)
            self.assertEqual((a["name"], a["pine_version"], a["lines"], a["inputs"]), ("GEX PRO - NQ / ES", 6, 4, 1))
            f.write_text(f.read_text(encoding="utf-8") + "// edit\n", encoding="utf-8")
            b = info(f, with_changes=False)
            self.assertNotEqual(a["version"], b["version"])            # any edit changes the version
            self.assertTrue(b["code"].endswith("// edit\n"))

    def test_service_and_site_serve_the_real_script(self):
        from gexsys.indicator import PINE
        code = PINE.read_text(encoding="utf-8")
        self.assertIn('indicator("GEX PRO', code)
        with tempfile.TemporaryDirectory() as tmp:
            w = MarketWorker(synth_cfg(tmp))
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app({"NQ": w})))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/indicator") as r:
                    self.assertEqual(json.loads(r.read())["code"], code)
            finally:
                httpd.shutdown()
                httpd.server_close()


class TestSingleServer(unittest.TestCase):
    def test_second_server_on_the_same_port_is_refused(self):
        from gexpro.server import ExclusiveHTTPServer
        from http.server import BaseHTTPRequestHandler
        first = ExclusiveHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        try:
            with self.assertRaises(OSError):
                ExclusiveHTTPServer(("127.0.0.1", first.server_address[1]), BaseHTTPRequestHandler)
        finally:
            first.server_close()

    def test_a_browser_that_drops_a_request_leaves_no_traceback(self):
        import io, contextlib
        from gexpro.server import ExclusiveHTTPServer
        from http.server import BaseHTTPRequestHandler
        srv = ExclusiveHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        try:
            for exc, shown in ((ConnectionAbortedError(10053, "aborted"), False), (ConnectionResetError(), False),
                               (BrokenPipeError(), False), (ValueError("a real bug"), True)):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    try:
                        raise exc
                    except Exception:
                        srv.handle_error(None, ("127.0.0.1", 1))
                self.assertEqual("Traceback" in err.getvalue(), shown, type(exc).__name__)
        finally:
            srv.server_close()


class TestAlertsUseSameUnits(unittest.TestCase):
    def test_no_false_level_shift_from_futures_basis(self):
        # same chain twice, with a 1% futures basis: nothing moved, so no level-shift alert may fire
        with tempfile.TemporaryDirectory() as tmp:
            c = synth_cfg(tmp)
            sent = []
            a = AlertEngine(AlertConfig(level_shift_ticks=20, cooldown_s=0), sender=lambda url, e: sent.append(e))
            prov = SyntheticProvider(live_clock=False)
            prov._n = 0
            store = SnapshotStore(tmp)
            run_once(c, prov, store, a)
            prov._n = 0                                         # identical second snapshot
            r = run_once(c, prov, store, a)
            self.assertIsNotNone(r["mapped"])                    # levels really were mapped with a basis
            self.assertEqual([e for e in sent if e["type"] == "level_shift"], [])


class TestKeepLastGood(unittest.TestCase):
    def test_unusable_refresh_keeps_good_result_and_restart_restores_it(self):
        from dataclasses import replace
        with tempfile.TemporaryDirectory() as tmp:
            c = synth_cfg(tmp)
            w = MarketWorker(c)
            w.step()
            good = w.result
            self.assertEqual(good["summary"]["status"], "OK")
            real = w.provider.fetch_snapshot

            def blank(*a, **k):                  # e.g. a feed blanked overnight: every OI reset to 0
                s = real(*a, **k)
                return replace(s, contracts=[replace(x, open_interest=0.0) for x in s.contracts])
            w.provider.fetch_snapshot = blank
            w.step()
            self.assertIs(w.result, good)
            self.assertIn("unusable", w.health()["last_error"])
            w2 = MarketWorker(c)                 # restart: begins with the saved good result, marked
            self.assertEqual(w2.result["summary"]["status"], "OK")
            self.assertTrue(any("restored" in x for x in w2.result["summary"]["warnings"]))


class TestStaticSite(unittest.TestCase):
    def test_hosted_prune_keeps_recent_days(self):
        from datetime import datetime, timedelta, timezone

        from gexsys.component import _prune
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime.now(timezone.utc)
            days = {k: Path(tmp) / "NQ-OCC" / (now - timedelta(days=k)).strftime("%Y%m%d") for k in (0, 4, 6, 30)}
            for d in days.values():
                d.mkdir(parents=True)
            _prune(Path(tmp), 5)
            self.assertEqual({k for k, d in days.items() if d.exists()}, {0, 4})

    def test_build_writes_site_and_keeps_state_between_runs(self):
        from unittest import mock

        from gexpro import site
        # the synthetic chain is dated 2026-10-20; the hosted build drops days older than 5 by the wall clock,
        # which would empty the history between the two builds once that date is a week behind
        with tempfile.TemporaryDirectory() as tmp, mock.patch("gexsys.component._prune"), mock.patch("gexsys.storage.SnapshotStore.prune"):
            out, state = Path(tmp) / "site", Path(tmp) / "state"
            build = lambda: site.build([GexComponent([synth_cfg(tmp)]), FeedsComponent(_Empty(), _Empty(), _Empty(), _Empty())], out, state)
            res = build()
            self.assertEqual(res["NQ-SYNTHETIC"][1], "OK")
            html = (out / "index.html").read_text(encoding="utf-8")
            from gexsys.indicator import PINE
            ind = json.loads((out / "data" / "indicator.json").read_text(encoding="utf-8"))
            self.assertEqual(ind["code"], PINE.read_text(encoding="utf-8"))        # the hosted page gets the script
            self.assertIn("window.GEX_STATIC = true", html.split("const $ =")[0])     # flag set before the app script
            d = json.loads((out / "data" / "all.json").read_text(encoding="utf-8"))
            self.assertTrue(d["static"])
            self.assertEqual(json.loads((out / "data" / "news.json").read_text(encoding="utf-8"))["events"], [])
            pub = d["workers"][0]["published"]
            self.assertIsNotNone(pub)                                                   # latest slot published
            self.assertTrue((out / "data" / "pine-published-NQ.txt").read_text().startswith("GEX1;"))
            build()                                                                     # a fresh run, same state
            d2 = json.loads((out / "data" / "all.json").read_text(encoding="utf-8"))
            pub2 = d2["workers"][0]["published"]
            # not re-published within the same slot; two builds either side of a :00 / :30 slot rightly publish the
            # new one (CI failed so at 05:59:41 and 06:00:05 UTC on 2026-11-30)
            if pub2["slot_et"] == pub["slot_et"]:
                self.assertEqual(pub2["published_at"], pub["published_at"])
            else:
                self.assertGreater(pub2["slot_et"], pub["slot_et"])
            self.assertIsNotNone(d2["workers"][0]["result"]["delta"])                   # history carried over


class TestSensitivity(unittest.TestCase):
    def test_models_differ(self):
        out = sensitivity(make_chain("SPX"))
        self.assertEqual(set(out), {"conventional", "dealer_short_all", "dealer_long_all"})
        self.assertLess(out["dealer_short_all"]["net"], 0)
        self.assertGreater(out["dealer_long_all"]["net"], 0)


if __name__ == "__main__":
    unittest.main()


class TestSnapshotPrune(unittest.TestCase):
    def test_old_day_folders_go_recent_stay(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from gexsys.storage import SnapshotStore
        with tempfile.TemporaryDirectory() as tmp:
            st = SnapshotStore(tmp)
            now = datetime.now(timezone.utc)
            for back in (0, 5, 11, 13, 40):
                (Path(tmp) / "NQ-OCC" / (now - timedelta(days=back)).strftime("%Y%m%d")).mkdir(parents=True)
            (Path(tmp) / "NQ-OCC" / "notes").mkdir()
            self.assertEqual(st.prune("NQ-OCC", keep_days=12), 2)
            left = sorted(p.name for p in (Path(tmp) / "NQ-OCC").iterdir())
            self.assertEqual(len(left), 4)
            self.assertIn("notes", left)

    def test_tradier_and_smile_folders_are_never_pruned(self):
        """The owner, 6 Dec 2026: Tradier and OCC + LSE data must never be deleted (notes/prompts/tradier.md)."""
        import tempfile
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from gexsys.storage import SnapshotStore
        with tempfile.TemporaryDirectory() as tmp:
            st = SnapshotStore(tmp)
            now = datetime.now(timezone.utc)
            for key in ("NQ-TRADIER", "ES-TRADIER", "NQ-OCCLSE", "es-occlse"):
                for back in (0, 13, 400):
                    (Path(tmp) / key / (now - timedelta(days=back)).strftime("%Y%m%d")).mkdir(parents=True)
                self.assertEqual(st.prune(key, keep_days=12), 0)
                self.assertEqual(len(list((Path(tmp) / key).iterdir())), 3)
