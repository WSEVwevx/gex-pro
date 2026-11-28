"""The local app has what only the hosted build makes (owner, 2026-11-28: "everything the github site had the local app
has it too"): the archive index, a fuller Bias replay, the track record's proof link, all from the hosted copy's public
files (gexsys/hosted.py), with a Data health row. The hosted build itself is unchanged. Synthetic data, no network."""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from gexpro import archive, components
from gexsys import hosted

ROOT = Path(__file__).resolve().parents[1]


def files(d):
    def get(url):
        name = url.rsplit("/", 1)[1]
        if name not in d:
            raise OSError(f"404 {name}")
        return json.dumps(d[name]).encode()
    return get


def tl(seen, market="ES", opens="2026-11-27T09:30:00-05:00"):
    return {"market": market, "session": {"open": opens}, "rows": [[0]] * len(seen), "seen": seen}


class Copy(unittest.TestCase):
    def test_cached_then_kept_on_a_failed_refresh_and_named_on_health(self):
        t = [1000.0]
        d = {"archive.json": {"markets": {}}}
        c = hosted.HostedCopy(get=files(d), clock=lambda: t[0])
        self.assertEqual(c.json("archive.json"), {"markets": {}})
        self.assertEqual(c.health_row()["error"], None)
        d.clear()
        t[0] += hosted.TTL_S - 1
        self.assertEqual(c.json("archive.json"), {"markets": {}})              # cached: no new request
        t[0] += 2
        self.assertEqual(c.json("archive.json"), {"markets": {}})              # failed refresh: last good copy
        self.assertIn("archive.json: OSError: 404 archive.json", c.health_row()["error"])
        self.assertIsNone(c.json("bias-history-NQ.json"))                     # never readable: nothing

    def test_the_urls_are_the_hosted_data_files(self):
        urls = []
        hosted.HostedCopy(get=lambda u: urls.append(u) or b"{}").json("archive.json")
        self.assertEqual(urls, ["https://wsevwevx.github.io/gex-pro/data/archive.json"])


class Bias(unittest.TestCase):
    def test_the_hosted_replay_only_when_it_saw_more_of_the_same_session(self):
        local = tl([1, 2])
        self.assertEqual(hosted.fuller_bias(local, tl([1, 2, 3]))["via"], "hosted build")
        self.assertIs(hosted.fuller_bias(local, tl([1])), local)                                   # saw less
        self.assertIs(hosted.fuller_bias(local, tl([1, 2, 3], opens="2026-11-26T09:30:00-05:00")), local)   # other day
        self.assertIs(hosted.fuller_bias(local, tl([1, 2, 3], market="NQ")), local)               # other market
        self.assertIs(hosted.fuller_bias(local, None), local)
        self.assertIs(hosted.fuller_bias(local, {"market": "ES"}), local)                          # unreadable shape

    def test_the_page_says_where_the_replay_came_from(self):
        js = (ROOT / "dashboard/assets/app.js").read_text(encoding="utf-8")
        self.assertIn("${b.via ? ` (from the ${b.via}: this PC saw less of it)` : \"\"}", js)


class Archive(unittest.TestCase):
    def test_the_local_app_shows_the_hosted_index_and_its_health_row(self):
        idx = {"markets": {"NQ": {"sessions": 5}}, "checked": "2026-11-28T21:00:00+00:00", "missing": [], "error": None,
               "last_ok": "2026-11-28T21:00:00+00:00", "first_day": "2026-11-18"}
        with mock.patch.object(hosted, "SHARED", hosted.HostedCopy(get=files({"archive.json": idx}))), \
                mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}):
            a = archive.ArchiveComponent()
            self.assertEqual(a.index()["via"], "from the hosted build")
            self.assertEqual(len(a.sources()), 1)

    def test_without_the_hosted_copy_it_says_why(self):
        with mock.patch.object(hosted, "SHARED", hosted.HostedCopy(get=files({}))), \
                mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}):
            a = archive.ArchiveComponent()
            self.assertIn("unavailable", a.index())
            self.assertEqual(a.sources(), [])

    def test_the_hosted_build_never_reads_its_own_copy(self):
        get = mock.Mock()
        with mock.patch.object(hosted, "SHARED", hosted.HostedCopy(get=get)), \
                mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            a = archive.ArchiveComponent()
            self.assertIn("unavailable", a.index())
        get.assert_not_called()


class Track(unittest.TestCase):
    def test_the_local_record_links_the_same_proof(self):
        with mock.patch.dict(os.environ, {"GEX_LSE": "", "GITHUB_ACTIONS": ""}):
            tr = next(c for c in components.default_components([]) if c.name == "trackrecord")
        self.assertEqual(tr.proof_url, "https://github.com/WSEVwevx/gex-pro/commits/track-record")


class Health(unittest.TestCase):
    def test_a_row_for_the_hosted_copy_on_this_pc_only(self):
        src = (ROOT / "gexsys/component.py").read_text(encoding="utf-8")
        self.assertIn('if not os.environ.get("GITHUB_ACTIONS"):\n            rows.append(hosted.SHARED.health_row())', src)



class Offline(unittest.TestCase):
    def test_tests_never_reach_the_hosted_site(self):
        with self.assertRaisesRegex(OSError, "tests never touch the network"):
            hosted._get("https://wsevwevx.github.io/gex-pro/data/archive.json")
        from gexsys import heatmap
        with self.assertRaisesRegex(OSError, "tests never touch the network"):
            heatmap._get_hosted("https://wsevwevx.github.io/gex-pro/data/heatmap-NQ-5m.json")


if __name__ == "__main__":
    unittest.main()
