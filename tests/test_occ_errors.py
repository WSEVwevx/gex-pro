"""OccProvider's error paths, each with its named outcome (the v1 plan's D3: lines coverage found untested). No network:
every URL is answered here (tests/test_verify_smile.py's synthetic market)."""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_smile as V  # noqa: E402

from gexsys.providers.base import AuthError, ProviderError, ProviderUnavailable  # noqa: E402
from gexsys.providers.occ import OccProvider, parse_series  # noqa: E402
from tests.test_verify_smile import NOW, synthetic_raw  # noqa: E402

RAW = synthetic_raw()


def prov(opener=None, cache_dir=None, raw=RAW):
    return OccProvider(cache_dir=cache_dir, opener=opener or V.VM.opener_for(raw), clock=lambda: NOW.timestamp())


def failing(code=None, exc=None):
    def op(req, timeout=None):
        if code:
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(b""))
        raise exc
    return op


class Get(unittest.TestCase):
    def test_http_and_network_errors_are_named(self):
        url = "https://marketdata.theocc.com/series-search?symbolType=U&symbol=SPX"
        with self.assertRaisesRegex(AuthError, "HTTP 403: marketdata.theocc.com refused"):
            prov(failing(403))._get(url, "k")
        with self.assertRaisesRegex(ProviderUnavailable, "HTTP 500 from marketdata.theocc.com"):
            prov(failing(500))._get(url, "k")
        with self.assertRaisesRegex(ProviderUnavailable, "marketdata.theocc.com: .*down"):
            prov(failing(exc=urllib.error.URLError("down")))._get(url, "k")

    def test_a_fresh_cache_is_read_and_a_failed_cache_write_is_harmless(self):
        url = "https://marketdata.theocc.com/series-search?symbolType=U&symbol=SPX"
        with tempfile.TemporaryDirectory() as tmp:
            p = prov(cache_dir=tmp)
            first = p._get(url, "k")
            p.clock = lambda: os.path.getmtime(Path(tmp) / "k.txt") + 10          # ten seconds later
            p.opener = failing(500)
            self.assertEqual(p._get(url, "k"), first)                          # within the hour: from disk
            p.clock = lambda: os.path.getmtime(Path(tmp) / "k.txt") + 3601     # an hour later: asked again
            with self.assertRaises(ProviderUnavailable):
                p._get(url, "k")
        with tempfile.TemporaryDirectory() as tmp, mock.patch("os.replace", side_effect=OSError("disk full")):
            self.assertTrue(prov(cache_dir=tmp)._get(url, "k2").startswith("Series Search Results for SPX"))


class Price(unittest.TestCase):
    def meta_opener(self, meta):
        base = V.VM.opener_for(RAW)

        def op(req, timeout=None):
            if "range=1d" in req.full_url:
                return V.VM._Resp(json.dumps({"chart": {"result": [{"meta": meta}]}}).encode())
            return base(req, timeout)
        return op

    def test_a_missing_or_bad_price_is_refused(self):
        for meta in ({}, {"regularMarketPrice": "x", "chartPreviousClose": 1}, {"regularMarketPrice": float("nan"),
                     "chartPreviousClose": 7000}, {"regularMarketPrice": 0, "chartPreviousClose": 7000}):
            with self.subTest(meta=meta), self.assertRaisesRegex(ProviderUnavailable, r"no Yahoo price for \^GSPC"):
                prov(self.meta_opener(meta))._price("SPX")


class Snapshot(unittest.TestCase):
    def test_only_ndx_and_spx(self):
        with self.assertRaisesRegex(ProviderError, "covers NDX and SPX, not RUT"):
            prov().fetch_snapshot("RUT")

    def test_no_series_within_the_window_is_refused(self):
        raw = dict(RAW, occ_SPX=b"Series Search Results for SPX\n")
        with self.assertRaisesRegex(ProviderUnavailable, "OCC returned no usable SPX series within 45 days"):
            prov(raw=raw).fetch_snapshot("SPX", 45, True)

    def test_a_bad_date_line_is_skipped(self):
        rows = parse_series("SPXW\t\t2026\t02\t30\t7000\t000\tC P\t5\t6\t0\nSPXW\t\t2026\t12\t04\t7000\t500\tC P\t5\t6\t0\n")
        self.assertEqual(rows, [("SPXW", date(2026, 12, 4), 7000.5, 5.0, 6.0)])


if __name__ == "__main__":
    unittest.main()
