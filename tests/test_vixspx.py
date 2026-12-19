"""VIX vs S&P 500, five years: the hosted site only (owner, 8 Dec 2026). The numbers on fixtures, an independent
recount of each from the raw rows (statistics module, not the module's code; tolerance 1e-9 fixed before running),
the backup and "unavailable" paths, and proof that the local app never has the component, the route or the card,
and never asks cboe.com."""
import json
import os
import re
import statistics
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from feeds import hostswitch
from gexpro import vixspx as V
from gexsys import hosted
from trackrecord import component as trc

ROOT = Path(__file__).resolve().parents[1]
TOL = 1e-9
NOW = datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc)


def cboe_csv(rows):
    return ("DATE,OPEN,HIGH,LOW,CLOSE\n" + "".join(f"{d:%m/%d/%Y},1,1,1,{c}\n" for d, c in rows)).encode()


def yahoo_json(rows):
    # Yahoo stamps a daily bar at the 9:30 AM ET open: 14:30 UTC in winter
    ts = [int(datetime(d.year, d.month, d.day, 14, 30, tzinfo=timezone.utc).timestamp()) for d, _ in rows]
    return json.dumps({"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [{"close": [c for _, c in rows]}]}}]}}).encode()


D = [date(2026, 12, 1) + timedelta(days=i) for i in range(8)]
VIX = [(D[0], 20.0), (D[1], 22.5), (D[2], 18.0), (D[3], 25.0), (D[4], 19.0), (D[5], 18.0), (D[7], 21.0)]   # no D[6]
SPX = [(D[0], 7000.0), (D[1], 6930.0), (D[2], 7010.0), (D[3], 6900.0), (D[5], 7050.0), (D[6], 7060.0), (D[7], 7040.0)]  # no D[4]


class Numbers(unittest.TestCase):
    def setUp(self):
        self.v, self.s = V.parse_cboe(cboe_csv(VIX)), V.parse_yahoo(yahoo_json(SPX))
        self.r = V.compute(self.v, self.s)

    def test_parsers(self):
        self.assertEqual(self.v[D[3]], 25.0)
        self.assertEqual(self.s[D[0]], 7000.0)                    # the 14:30 UTC stamp is that ET day
        self.assertEqual(V.parse_cboe(b"DATE,OPEN,HIGH,LOW,CLOSE\nbad,1,1,1,x\n01/02/2026,1,1,1,17.5\n"), {date(2026, 1, 2): 17.5})
        with self.assertRaises(ValueError):
            V.parse_cboe(b"DATE,OPEN,HIGH,LOW,CLOSE\n")

    def test_join_and_hand_values(self):
        r = self.r
        self.assertEqual([x[0] for x in r["series"]], [d.isoformat() for d in (D[0], D[1], D[2], D[3], D[5], D[7])])
        self.assertEqual(r["n"], 6)
        self.assertEqual(r["dropped"], {"vix_only": 1, "spx_only": 1})
        st = r["stats"]
        self.assertEqual((st["vix_min"], st["vix_min_date"]), (18.0, D[2].isoformat()))   # the earlier of two 18.0 lows
        self.assertEqual((st["vix_max"], st["vix_max_date"]), (25.0, D[3].isoformat()))
        self.assertEqual(st["vix_median"], 20.5)                                           # (20 + 21) / 2
        self.assertEqual(st["vix_pct"], 66.7)                                              # 4 of 6 closes <= 21
        self.assertEqual(st["spx_change_pct"], 0.6)                                        # 7040 / 7000 - 1
        self.assertEqual(st["corr_n"], 5)

    def test_independent_recount(self):
        both = sorted(set(self.v) & set(self.s))
        v = [self.v[d] for d in both]
        s = [self.s[d] for d in both]
        x = [b / a - 1 for a, b in zip(s, s[1:])]
        y = [b - a for a, b in zip(v, v[1:])]
        st = self.r["stats"]
        self.assertLess(abs(st["corr"] - round(statistics.correlation(x, y), 3)), TOL)
        self.assertLess(abs(st["vix_median"] - statistics.median(v)), TOL)
        self.assertEqual((st["vix_min"], st["vix_max"]), (min(v), max(v)))
        self.assertLess(abs(st["vix_pct"] - round(100 * sum(a <= v[-1] for a in v) / len(v), 1)), TOL)
        self.assertLess(st["corr"], 0)                     # these rows: stocks down, VIX up

    def test_window_is_five_years_and_counts_trading_days(self):
        end = date(2026, 12, 8)
        days = [end - timedelta(days=i) for i in range(0, 5 * 366 + 20)]
        v = {d: 20.0 + (i % 7) for i, d in enumerate(days)}
        s = {d: 7000.0 + i for i, d in enumerate(days)}
        r = V.compute(v, s)
        self.assertEqual(r["window"]["end"], "2026-12-08")
        self.assertEqual(r["window"]["start"], "2021-12-09")                 # after 8 Dec 2021, five years earlier
        self.assertTrue(1250 <= r["window"]["trading_days"] <= 1260)       # marketcal's NYSE days in five years
        self.assertEqual(V.years_before(date(2024, 2, 29), 5), date(2019, 2, 28))


class Fetching(unittest.TestCase):
    def fake(self, fail=()):
        def get(url):
            if any(f in url for f in fail):
                raise OSError("refused")
            if "cboe" in url:
                return cboe_csv(VIX)
            return yahoo_json(VIX if "VIX" in url else SPX)
        return get

    def test_cboe_first(self):
        p = V.payload(self.fake(), NOW)
        self.assertEqual(p["sources"]["vix"], "Cboe (VIX daily history)")
        self.assertNotIn("unavailable", p)
        self.assertEqual(p["asof"], {"vix": D[7].isoformat(), "spx": D[7].isoformat()})

    def test_yahoo_backup_when_cboe_fails(self):
        p = V.payload(self.fake(fail=("cboe",)), NOW)
        self.assertIn("backup", p["sources"]["vix"])
        self.assertIn("Cboe: OSError", p["status"]["vix"]["error"])
        self.assertEqual(p["n"], 6)

    def test_unavailable_never_numbers(self):
        p = V.payload(self.fake(fail=("GSPC",)), NOW)
        self.assertIn("Yahoo ^GSPC: OSError: refused", p["unavailable"])
        self.assertNotIn("series", p)
        self.assertNotIn("stats", p)

    def test_component_writes_the_file_and_health_rows(self):
        c = V.VixSpxComponent(get=self.fake())
        with tempfile.TemporaryDirectory() as d:
            c.build_static(Path(d), Path(d))
            data = json.loads((Path(d) / "vix-spx.json").read_text(encoding="utf-8"))
        self.assertEqual(data["n"], 6)
        self.assertEqual(c.routes(), {})
        self.assertEqual([r["name"] for r in c.sources()], ["VIX daily history", "S&P 500 daily history"])
        self.assertTrue(all(r["last_ok"] and not r["error"] for r in c.sources()))


class HostedOnly(unittest.TestCase):
    def comps(self, github):
        from gexsys import config as cfgmod
        from gexpro.__main__ import FREE_CONFIGS
        from gexpro.components import default_components
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        if github:
            env.update(GITHUB_ACTIONS="true", GEX_NO_LSE="1")
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, dict(env, LOCALAPPDATA=d), clear=True):
            return default_components([cfgmod.load(p) for p in FREE_CONFIGS])

    def test_local_app_has_no_component_and_no_route(self):
        local = self.comps(False)
        self.assertFalse([c for c in local if isinstance(c, V.VixSpxComponent)])
        routes = {r for c in local for r in (c.routes() if hasattr(c, "routes") else {})}
        self.assertFalse([r for r in routes if "vix" in r.lower()])
        hosted_build = self.comps(True)
        self.assertEqual(len([c for c in hosted_build if isinstance(c, V.VixSpxComponent)]), 1)
        health = hosted_build[-1]
        self.assertTrue(any(isinstance(c, V.VixSpxComponent) for c in health.components))

    def test_fetch_refuses_off_github(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GITHUB_ACTIONS", None)
            with self.assertRaisesRegex(OSError, "GitHub's servers only"):
                V._get(V.CBOE_VIX)

    def test_card_is_hidden_unless_hosted(self):
        html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertRegex(html, r'<section class="card mt-3" data-help="vixspx" id="vxCard" hidden[ >]')
        js = (ROOT / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn('$("vxCard").hidden = !STATIC;', js)
        self.assertIn("...(STATIC ? [loadVix()] : [])", js)
        local_api = re.search(r"\n\s+: \{all: \"/api/all\".*?\};", js).group(0)
        self.assertNotIn("vix", local_api)


class CboeOffOnThisPC(unittest.TestCase):
    def test_cboe_and_subdomains_off_unless_github(self):
        env = {k: v for k, v in os.environ.items() if k not in ("GEX_OFF_HOSTS", "GITHUB_ACTIONS")}
        urls = (V.CBOE_VIX, "https://www.cboe.com/delayed_quotes/", "https://cboe.com/")
        with mock.patch.dict(os.environ, env, clear=True):
            for u in urls:
                for f in (hostswitch.why_off, hosted.host_off, trc.host_off):
                    self.assertIn("switched off", f(u) or "", (f, u))
            self.assertIsNone(hostswitch.why_off("https://notcboe.com/x"))     # a suffix, not a substring
            with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                self.assertEqual([f(V.CBOE_VIX) for f in (hostswitch.why_off, hosted.host_off, trc.host_off)], [None] * 3)

    def test_start_bat_and_window_switch_it_off(self):
        self.assertIn('set "GEX_OFF_HOSTS=api.nasdaq.com,cboe.com"', (ROOT / "START.bat").read_text(encoding="utf-8"))
        self.assertIn('env["GEX_OFF_HOSTS"] = "api.nasdaq.com,cboe.com"', (ROOT / "gexpro" / "window.py").read_text(encoding="utf-8"))

    def test_the_lookup_guard_refuses_a_subdomain(self):
        import socket
        with mock.patch.dict(os.environ, {"GEX_OFF_HOSTS": "cboe.com"}):
            real = socket.getaddrinfo
            try:
                socket.getaddrinfo = lambda *a, **k: (_ for _ in ()).throw(AssertionError("reached the network"))
                hostswitch.install()
                with self.assertRaisesRegex(OSError, "cdn.cboe.com is switched off"):
                    socket.getaddrinfo("cdn.cboe.com", 443)
            finally:
                socket.getaddrinfo = real
