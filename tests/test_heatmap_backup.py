"""Heatmap with the Tradier chain in use: where Tradier saved nothing, the backup's snapshots fill in (8 Dec 2026:
Tradier refused the key all day, the OCC + LSE backup saved every pass under NQ-OCCLSE, and the page showed the whole
session as "no saved GEX"). Tradier's own columns always win; each filled column names its source."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from gexsys import heatmap

UTC = timezone.utc


def put(root, folder, hhmm, provider):
    day = root / folder / "20261208"
    day.mkdir(parents=True, exist_ok=True)
    t = datetime(2026, 12, 8, int(hhmm[:2]), int(hhmm[2:]), tzinfo=UTC)
    (day / f"{hhmm}00_0.json").write_text(json.dumps({
        "asof": t.isoformat(), "status": "OK", "provider": provider, "heat": {"base": 100.0, "w": 5.0, "v": [1.0, -2.0]},
        "zero_gamma": 101.0, "call_wall": 110.0, "put_wall": 90.0}))
    return int(t.timestamp())


class FillFromBackup(unittest.TestCase):
    def test_gaps_only_labelled_and_occlse_first(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            t_tr = put(root, "NQ-TRADIER", "1000", "TRADIER")           # Tradier answered at 10:00 UTC, then refused
            near = put(root, "NQ-OCCLSE", "1005", "OCCLSE")              # within 10 min of Tradier: not used
            late = put(root, "NQ-OCCLSE", "1500", "OCCLSE")              # the refused session: fills in
            put(root, "NQ-OCC", "1500", "OCC")                           # the same moment: OCC + LSE wins
            only = put(root, "NQ-OCC", "1600", "OCC")
            since = datetime(2026, 12, 8, tzinfo=UTC)
            mine = heatmap.columns_from(root / "NQ-TRADIER", since, provider="TRADIER")
            cols = heatmap.fill_from_backup(mine, root, "NQ", "NQ-TRADIER", since)
        self.assertEqual([c["t"] for c in cols], [t_tr, late, only])
        self.assertNotIn(near, [c["t"] for c in cols])
        self.assertFalse(cols[0].get("backup"))
        self.assertEqual(cols[1]["src"], "this PC: OCC + previous session's smile (Tradier had nothing then)")
        self.assertEqual(cols[2]["src"], "this PC: OCC estimate (Tradier had nothing then)")
        self.assertTrue(cols[1]["backup"] and cols[2]["backup"])

    def test_nothing_else_saved_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            put(root, "NQ-TRADIER", "1000", "TRADIER")
            since = datetime(2026, 12, 8, tzinfo=UTC)
            mine = heatmap.columns_from(root / "NQ-TRADIER", since, provider="TRADIER")
            self.assertEqual(heatmap.fill_from_backup(mine, root, "NQ", "NQ-TRADIER", since), mine)
