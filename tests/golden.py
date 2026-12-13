"""The golden case (notes/prompts/verify-all.md, Phase 1.2): tests/fixtures/golden/chain.json run through the app's own
pipeline. tests/test_golden.py compares the result with expected.json, whose numbers were computed by the `verifier`
subagent's own code from chain.json and docs/METHODOLOGY.md alone (it never read gexsys/)."""
import json
from datetime import datetime
from pathlib import Path

from gexsys import pipeline
from gexsys.config import from_dict
from gexsys.models import ChainSnapshot, OptionContract, OptionType, Quality, SourceKind
from gexsys.providers.common import merge_etf

HERE = Path(__file__).parent / "fixtures" / "golden"
CONFIG = {"market": "ES", "source": "SPX", "provider": {"name": "synthetic"},
          "engine": {"positioning": "conventional", "unit": "usd_per_1pct", "include_0dte": True, "max_dte": 45,
                     "grid_pct": 0.05, "grid_steps": 201, "recompute_greeks": "always", "max_spot_age_s": 1800,
                     "forward_math": False},
          "levels": {"top_n": 6, "min_share": 0.04}}


def raw() -> dict:
    return json.loads((HERE / "chain.json").read_text(encoding="utf-8"))


def snapshot(d: dict = None) -> ChainSnapshot:
    d = d or raw()
    at = datetime.fromisoformat
    asof, ix, etf = at(d["asof"]), d["index"], d["etf"]
    exps = {k: at(v) for k, v in d["expirations"].items()}

    def make(r, mult):
        e = exps[r["exp"]]
        return OptionContract(symbol=f"{r['root']}{e:%y%m%d}{r['type']}{int(r['strike'] * 1000):08d}", root=r["root"],
                              underlying=ix["symbol"] if r["root"] != etf["symbol"] else etf["symbol"],
                              option_type=OptionType(r["type"]), strike=float(r["strike"]), expiration=e,
                              multiplier=float(mult), open_interest=float(r["oi"]), iv=r["iv"], gamma=None,
                              volume=float(r["volume"]), quote_quality=Quality.SYNTHETIC,
                              oi_quality=Quality.SYNTHETIC, greeks_quality=Quality.MISSING)
    index = [make(r, ix["multiplier"]) for r in d["contracts"] if r["root"] != etf["symbol"]]
    etfs = [make(r, etf["multiplier"]) for r in d["contracts"] if r["root"] == etf["symbol"]]
    ratio = ix["spot"] / etf["spot"]
    merged = merge_etf(index, etfs, ratio, ix["symbol"], float(ix["multiplier"]), etf_spot=etf["spot"], asof=asof,
                       etf_q=etf["div_yield"])
    return ChainSnapshot(underlying=ix["symbol"], source_kind=SourceKind.INDEX, spot=ix["spot"],
                         spot_time=at(ix["spot_time"]), spot_quality=Quality.SYNTHETIC, contracts=index + merged,
                         source="golden", fetched_at=asof, rate=ix["rate"], div_yield=ix["div_yield"])


class _Provider:
    label = "GOLDEN"

    def __init__(self, snap):
        self.snap = snap

    def fetch_snapshot(self, *a, **k):
        return self.snap


def run(d: dict = None) -> dict:
    d = d or raw()
    f = d["futures_ref"]
    return pipeline.run_once(from_dict(CONFIG), _Provider(snapshot(d)), store=None,
                             futures_ref=(f["price"], datetime.fromisoformat(f["time"])))
