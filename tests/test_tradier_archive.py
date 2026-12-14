"""The Tradier archive (gexpro/tradier_archive.py; notes/prompts/tradier.md step 1b, checks V19-V21). GitHub is faked:
nothing here touches the network or the real private repo."""
import hashlib
import json
import lzma
import os
import shutil
import tarfile
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from gexpro import tradier_archive as ta
from gexsys.providers import tradier_raw

DAY = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)          # Mon 7 Dec, 10:00 ET
NIGHT_AFTER = datetime(2026, 12, 8, 5, 30, tzinfo=timezone.utc)   # Tue 8 Dec, 00:30 ET: Monday is complete
OPT = {"symbol": "NDXP261207C21000000", "root_symbol": "NDXP", "option_type": "call", "strike": 21000.0,
       "expiration_date": "2026-12-07", "contract_size": 100, "bid": 10.5, "ask": 11.0, "bidsize": 3, "asksize": 4,
       "bid_date": 1796659200000, "ask_date": 1796659200000, "last": 10.8, "trade_date": 1796659100000,
       "volume": 12, "open_interest": 345, "description": "NDXP Dec 7 2026 $21000.00 Call", "exch": "C",
       "type": "option", "change": None, "average_volume": 0, "last_volume": 1, "week_52_high": 0.0,
       "greeks": {"delta": 0.5, "gamma": 0.001, "mid_iv": 0.2, "smv_vol": 0.21, "updated_at": "2026-12-07 14:59:00"}}


class FakeGh:
    """Records every gh call; release assets live in a dict, the manifest in another."""
    def __init__(self, visibility="PRIVATE"):
        self.calls, self.assets, self.files = [], {}, {}
        self.visibility = visibility
        self.tamper = set()

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["repo", "view"]:
            return self.visibility + "\n"
        if args[:2] == ["release", "view"]:
            if args[2] not in self.assets:
                raise RuntimeError("release not found")
            return json.dumps({"assets": [{"name": n, "size": len(b)} for n, b in self.assets[args[2]].items()]})
        if args[:2] == ["release", "create"]:
            self.assets[args[2]] = {}
            return ""
        if args[:2] == ["release", "upload"]:
            p = Path(args[3])
            assert p.name not in self.assets[args[2]] and "--clobber" not in args
            self.assets[args[2]][p.name] = p.read_bytes()
            return ""
        if args[:2] == ["release", "download"]:
            name, dest = args[args.index("-p") + 1], Path(args[args.index("-D") + 1])
            data = self.assets[args[2]][name]
            (dest / name).write_bytes(data + (b"x" if name in self.tamper else b""))
            return ""
        if args[0] == "api":
            path = [a for a in args if a.startswith("repos/")][0].split("/contents/")[1]
            if "-X" not in args:
                if path not in self.files:
                    raise RuntimeError("gh: Not Found (HTTP 404)")
                import base64
                return json.dumps({"content": base64.b64encode(self.files[path].encode()).decode(), "sha": "s1"})
            import base64
            content = [a for a in args if a.startswith("content=")][0][8:]
            self.files[path] = base64.b64decode(content).decode()
            return "{}"
        raise AssertionError(args)


def save_day(root: Path, sym="NDX", when=DAY, extra=None):
    st = tradier_raw.RawStore(root / "tradier_raw")
    chain = {"options": {"option": [OPT, dict(OPT, symbol="NDXP261207P21000000", option_type="put", bid=None)]}}
    st.save(sym, "/markets/options/chains", {"symbol": sym, "expiration": "2026-12-07", "greeks": "true"}, 200,
            {"Date": "Mon, 07 Dec 2026 15:00:00 GMT"}, json.dumps(chain).encode(), now=when)
    st.save(sym, "/markets/options/chains", {"symbol": sym, "expiration": "2026-12-07", "greeks": "true"}, 200,
            {}, json.dumps(chain).encode(), now=when.replace(minute=1))                  # same_as: no body
    st.save(sym, "/markets/quotes", {"symbols": sym}, 200, {},
            json.dumps({"quotes": {"quote": {"symbol": sym, "last": 21000.5, "description": "x"}}}).encode(), now=when)
    st.save(sym, "/markets/options/expirations", {"symbol": sym}, 200, {},
            b'{"expirations":{"date":["2026-12-07"]}}', now=when)
    st.save(sym, "/markets/quotes", {"symbols": sym}, 502, {}, b"<html>bad gateway</html>", now=when.replace(minute=2))
    for k, v in (extra or {}).items():
        (root / "tradier_raw" / sym / when.astimezone(ta.marketcal.NY).strftime("%Y%m%d") / k).write_bytes(v)
    return root / "tradier_raw" / sym / when.astimezone(ta.marketcal.NY).strftime("%Y%m%d")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.gh = FakeGh()
        self.arc = ta.TradierArchive(base=self.tmp, gh=ta.Gh(self.gh), free_gb=lambda: 400.0, commit=lambda: "abc1234")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class Pack(Base):
    def test_compact_keeps_what_the_app_reads_and_v20_passes(self):
        d = save_day(self.tmp)
        p = ta.pack(d, "NDX", "20261207", self.tmp / "stage")
        self.assertEqual(p["responses"], 5)
        self.assertEqual(p["bad"], [])
        rows = [json.loads(x) for x in lzma.decompress(p["compact"].read_bytes()).decode().splitlines() if x]
        chain = [r for r in rows if "body" in r and "options" in r["body"]][0]["body"]["options"]["option"][0]
        self.assertNotIn("description", chain)
        self.assertNotIn("week_52_high", chain)
        self.assertEqual(chain["greeks"], OPT["greeks"])                    # all greeks kept
        self.assertEqual(sum("same_as" in r["head"] for r in rows), 1)      # the reference is kept too
        self.assertEqual([r["raw"] for r in rows if "raw" in r], ["<html>bad gateway</html>"])  # failures kept
        ok, why = ta.v20(d, p["compact"])
        self.assertTrue(ok, why)
        self.assertIn("1 chain responses identical", why)
        with tarfile.open(p["verbatim"][0]) as tf:                          # the tar holds every file byte for byte
            got = {m.name: tf.extractfile(m).read() for m in tf.getmembers()}
        self.assertEqual(got, {f"NDX/20261207/{f.name}": f.read_bytes() for f in d.iterdir()})

    def test_v20_fails_when_the_compact_file_loses_a_field_the_parser_reads(self):
        d = save_day(self.tmp)
        with mock.patch.object(ta, "OPTION_KEYS", tuple(k for k in ta.OPTION_KEYS if k != "open_interest")):
            p = ta.pack(d, "NDX", "20261207", self.tmp / "stage")
        ok, why = ta.v20(d, p["compact"])
        self.assertFalse(ok)
        self.assertIn("contracts differ", why)

    def test_an_unreadable_response_is_kept_in_the_tar_and_flagged(self):
        d = save_day(self.tmp, extra={"999999_000000_9.gz": b"not gzip"})
        p = ta.pack(d, "NDX", "20261207", self.tmp / "stage")
        self.assertEqual(len(p["bad"]), 1)
        with tarfile.open(p["verbatim"][0]) as tf:
            self.assertIn("NDX/20261207/999999_000000_9.gz", tf.getnames())

    def test_a_streamed_answer_is_kept_as_text_and_v20_passes(self):
        # OTHER, 13 Dec 2026: /v1/markets/events answers one JSON object per line; json.loads refused it, pack
        # flagged it "bad", and V20 failed the day every night with "... missing from the compact file"
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        lines = b'{"type":"heartbeat"}\n{"type":"quote","symbol":"SPY","bid":708.05,"ask":708.17}\n'
        st.save("", "/v1/markets/events", {"symbols": "SPY", "linebreak": "true"}, 200, {}, lines, now=DAY)
        d = self.tmp / "tradier_raw" / "OTHER" / "20261207"
        p = ta.pack(d, "OTHER", "20261207", self.tmp / "stage")
        self.assertEqual((p["responses"], p["bad"]), (1, []))
        rows = [json.loads(x) for x in lzma.decompress(p["compact"].read_bytes()).decode().splitlines() if x]
        self.assertEqual(rows[0]["raw"], lines.decode())
        self.assertTrue(ta.v20(d, p["compact"])[0])

    def test_a_chain_answer_that_does_not_parse_still_fails_v20(self):
        st = tradier_raw.RawStore(self.tmp / "tradier_raw")
        st.save("NDX", "/markets/options/chains", {"symbol": "NDX"}, 200, {}, b'{"options":1}\n{"x":2}', now=DAY)
        d = self.tmp / "tradier_raw" / "NDX" / "20261207"
        p = ta.pack(d, "NDX", "20261207", self.tmp / "stage")
        ok, why = ta.v20(d, p["compact"])
        self.assertFalse(ok)
        self.assertIn("has no body in the compact file", why)

    def test_a_big_day_is_split_below_githubs_asset_limit(self):
        d = save_day(self.tmp)
        with mock.patch.object(ta, "PART_BYTES", 300):
            p = ta.pack(d, "NDX", "20261207", self.tmp / "stage")
        self.assertGreater(len(p["verbatim"]), 1)
        names = set()
        for t in p["verbatim"]:
            with tarfile.open(t) as tf:
                names |= set(tf.getnames())
        self.assertEqual(names, {f"NDX/20261207/{f.name}" for f in d.iterdir()})


class Upload(Base):
    def test_a_complete_day_is_uploaded_checked_and_listed(self):
        d = save_day(self.tmp)
        before = {f.name: f.read_bytes() for f in d.iterdir()}
        st = self.arc.run_once(NIGHT_AFTER)
        self.assertIsNone(st["error"])
        self.assertEqual(set(self.gh.assets["2026-12"]), {"NDX-20261207-verbatim.tar", "NDX-20261207-compact.jsonl.xz"})
        self.assertTrue(st["days"]["NDX-20261207"]["verified"])
        m = json.loads(self.gh.files["manifest/2026-12.json"])
        for name, data in self.gh.assets["2026-12"].items():
            self.assertEqual(m["assets"][name]["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(m["assets"][name]["commit"], "abc1234")
        self.assertEqual({f.name: f.read_bytes() for f in d.iterdir()}, before)          # originals untouched
        self.assertTrue((self.tmp / "tradier_compact" / "NDX" / "NDX-20261207-compact.jsonl.xz").exists())
        self.assertEqual(list((self.tmp / "tradier_archive_staging").glob("*.tar")), [])
        n = len(self.gh.calls)
        self.arc.run_once(NIGHT_AFTER)                                     # done days are not sent again
        self.assertEqual([c[:2] for c in self.gh.calls[n:]], [])

    def test_every_gh_call_names_the_private_repo(self):
        save_day(self.tmp)
        self.arc.run_once(NIGHT_AFTER)
        self.assertTrue(self.gh.calls)
        for c in self.gh.calls:
            self.assertTrue(ta.names_repo(c), c)
        with self.assertRaises(RuntimeError):
            ta.Gh(self.gh).run(["release", "list"])                        # would default to this folder's PUBLIC repo
        with self.assertRaises(RuntimeError):
            ta.Gh(self.gh).run(["release", "list", "-R", "WSEVwevx/gex-pro"])
        with self.assertRaises(RuntimeError):
            ta.Gh(self.gh).run(["repo", "view", "WSEVwevx/gex-pro"])
        with self.assertRaises(RuntimeError):
            ta.Gh(self.gh).run(["api", "repos/WSEVwevx/gex-pro/contents/x", "-f", f"m=repos/{ta.REPO}/"])

    def test_nothing_uploads_unless_the_repo_is_private(self):
        save_day(self.tmp)
        self.gh.visibility = "PUBLIC"
        st = self.arc.run_once(NIGHT_AFTER)
        self.assertIn("not private", st["error"])
        self.assertEqual(self.gh.assets, {})
        self.assertIsNone(st["last_ok"])

    def test_todays_folder_waits_until_the_day_is_over(self):
        save_day(self.tmp)
        self.arc.run_once(DAY)
        self.assertEqual(self.gh.assets, {})
        self.assertEqual(self.arc.pending(DAY), [])
        self.assertEqual(len(self.arc.pending(NIGHT_AFTER)), 1)

    def test_v19_a_download_that_differs_fails_and_nothing_is_replaced(self):
        save_day(self.tmp)
        self.gh.tamper.add("NDX-20261207-verbatim.tar")
        st = self.arc.run_once(NIGHT_AFTER)
        self.assertIn("V19 failed", st["error"])
        self.assertFalse(st["days"]["NDX-20261207"]["verified"])
        self.assertNotIn("manifest/2026-12.json", self.gh.files)
        self.gh.tamper.clear()
        uploads = sum(c[:2] == ["release", "upload"] for c in self.gh.calls)
        st = self.arc.run_once(NIGHT_AFTER)                                 # next night: verified, not re-uploaded
        self.assertIsNone(st["error"])
        self.assertEqual(sum(c[:2] == ["release", "upload"] for c in self.gh.calls), uploads + 1)  # only the compact
        self.assertTrue(all("--clobber" not in c for c in self.gh.calls))

    def test_one_bad_day_does_not_hold_up_the_others(self):
        save_day(self.tmp, extra={"bad.gz": b"x"})
        save_day(self.tmp, sym="SPX")
        with mock.patch.object(ta, "v20", side_effect=lambda d, c: (d.parent.name != "NDX", "forced")):
            st = self.arc.run_once(NIGHT_AFTER)
        self.assertIn("NDX 20261207", st["error"])
        self.assertTrue(st["days"]["SPX-20261207"]["verified"])
        self.assertFalse(st["days"]["NDX-20261207"]["verified"])

    def test_runs_outside_0830_to_close_plus_15_on_trading_days(self):
        self.assertFalse(self.arc.due(DAY))                                 # Mon 10:00 ET
        self.assertTrue(self.arc.due(datetime(2026, 12, 7, 21, 20, tzinfo=timezone.utc)))   # Mon 16:20 ET
        self.assertFalse(self.arc.due(datetime(2026, 12, 8, 13, 45, tzinfo=timezone.utc)))  # Tue 08:45 ET
        self.assertTrue(self.arc.due(NIGHT_AFTER))                          # Tue 00:30 ET
        self.assertTrue(self.arc.due(datetime(2026, 12, 8, 0, 30, tzinfo=timezone.utc)))   # Mon 19:30 ET
        self.assertTrue(self.arc.due(datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)))   # Tue 07:00 ET
        self.assertTrue(self.arc.due(datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc)))   # Sunday noon ET


class KeepsTheAppUp(Base):
    def test_busy_while_a_complete_day_waits_and_not_after_a_failure(self):
        save_day(self.tmp)
        self.assertFalse(self.arc.busy())                                   # not started: never holds the app
        self.arc.started = True
        with mock.patch.object(ta, "datetime", wraps=datetime) as dt:
            dt.now.return_value = NIGHT_AFTER
            self.assertTrue(self.arc.busy())
            self.arc.state["error"] = "gh: auth"
            self.assertFalse(self.arc.busy())                               # a failing job never keeps it up
            self.arc.state["error"] = None
            self.arc.run_once(NIGHT_AFTER)
            self.assertFalse(self.arc.busy())                               # nothing left
            dt.now.return_value = DAY
            save_day(self.tmp, when=datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc))
            self.assertFalse(self.arc.busy())                               # quiet hours (Mon 10:00 ET)


class Restore(Base):
    def test_a_day_comes_back_byte_for_byte(self):
        d = save_day(self.tmp)
        self.arc.run_once(NIGHT_AFTER)
        out = self.arc.restore("NDX", "20261207", self.tmp / "restored")
        self.assertEqual(len(out), len(list(d.iterdir())))
        for f in d.iterdir():
            self.assertEqual((self.tmp / "restored" / "NDX" / "20261207" / f.name).read_bytes(), f.read_bytes())

    def test_restore_never_writes_into_tradier_raw_and_checks_the_manifest(self):
        save_day(self.tmp)
        self.arc.run_once(NIGHT_AFTER)
        with self.assertRaises(RuntimeError):
            self.arc.restore("NDX", "20261207", self.tmp / "tradier_raw" / "x")
        self.gh.tamper.add("NDX-20261207-verbatim.tar")
        with self.assertRaises(RuntimeError):
            self.arc.restore("NDX", "20261207", self.tmp / "restored")


class Health(Base):
    def test_no_row_unless_running_and_red_under_the_disk_floor(self):
        self.assertEqual(self.arc.sources(), [])
        self.arc.started = True
        save_day(self.tmp)
        self.arc.run_once(NIGHT_AFTER)
        row = self.arc.sources()[0]
        self.assertIsNone(row["error"])
        self.assertIn("1 days verified", row["detail"])
        self.arc.free_gb = lambda: 30.0
        row = self.arc.sources()[0]
        self.assertIn("nothing is deleted", row["error"])

    def test_start_does_nothing_on_github_or_without_tradier(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            self.arc.start()
        self.assertFalse(self.arc.started)
        with mock.patch.dict(os.environ, {"GEX_TRADIER": "0"}, clear=False):
            os.environ.pop("GITHUB_ACTIONS", None)
            self.arc.start()
        self.assertFalse(self.arc.started)

    def test_the_cli_status_runs(self):
        import io
        import contextlib
        from tools import tradier_archive as cli
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["--base", str(self.tmp), "status"]), 0)
        self.assertIn("Tradier archive", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
