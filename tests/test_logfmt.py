"""Log lines are stamped in UTC with a Z (CLAUDE.md: store UTC), whatever the PC's time zone. Found 1 Dec 2026: the
local time with no zone (Central on this PC) misled a diagnosis by an hour."""
import json
import logging
import unittest

from gexsys.logfmt import UtcFormatter


class Utc(unittest.TestCase):
    def test_a_line_is_json_with_a_utc_time(self):
        r = logging.LogRecord("gexsys.x", logging.WARNING, __file__, 1, "refresh failed for NQ", None, None)
        r.created, r.msecs = 1_764_626_461.5, 500                      # 2025-12-01 22:01:01.500 UTC
        line = json.loads(UtcFormatter().format(r))
        self.assertEqual(line, {"t": "2025-12-01T22:01:01.500Z", "lvl": "WARNING", "log": "gexsys.x",
                                "msg": "refresh failed for NQ"})

    def test_every_entry_point_uses_it(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for p in ("gexpro/about.py", "gexpro/__main__.py", "gexsys/__main__.py"):
            text = (root / p).read_text(encoding="utf-8")
            self.assertNotIn("%(asctime)s", text, p)
            self.assertTrue("UtcFormatter" in text or "logfmt.basic" in text, p)


if __name__ == "__main__":
    unittest.main()
