"""The Levels chip says "live" only while the stream is: a newest trade over 5 minutes older than the calculation reads
"Vol from HH:MM ET (stream quiet)" (gate 3, 2 Dec: before, a stream that dropped at 10:59 still read "Vol live 10:59")."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "dashboard" / "assets" / "app.js").read_text(encoding="utf-8")


def line(head):
    return head + JS.split(head, 1)[1].split("\n", 1)[0]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Quiet(unittest.TestCase):
    def quiet(self, s):
        src = "\n".join([line("const liveVol = s =>"), line("const liveQuiet = s =>"),
                         f"console.log(JSON.stringify(liveQuiet({json.dumps(s)})))"])
        return json.loads(subprocess.run(["node"], input=src, capture_output=True, encoding="utf-8", check=True).stdout)

    def test_live_then_quiet(self):
        live = {"newest": "2026-12-02T15:00:00+00:00"}
        self.assertFalse(self.quiet({"asof": "2026-12-02T15:04:59+00:00", "smile": {"live": live}}))
        self.assertTrue(self.quiet({"asof": "2026-12-02T15:05:01+00:00", "smile": {"live": live}}))
        self.assertFalse(self.quiet({"asof": "2026-12-02T15:05:01+00:00", "smile": {}}))        # no live smile: no chip


if __name__ == "__main__":
    unittest.main()
