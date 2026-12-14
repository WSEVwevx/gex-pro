"""The permanent Tradier archive (notes/prompts/tradier.md "Keep every byte" and step 1b; the owner, 6 Dec 2026:
"make sure this data never gets deleted ... either within my computer or within the cloud through GitHub").

Outside the quiet hours (08:30 ET to the close + 15 min on a trading day) the app itself, never a scheduled task, takes every
complete ET day of %LOCALAPPDATA%/gexsys/tradier_raw/{NDX|SPX}/{YYYYMMDD}/ that is not yet verified and:
  pack     {SYM}-{YYYYMMDD}-verbatim.tar     every saved response, byte for byte (plus checks.jsonl)
           {SYM}-{YYYYMMDD}-compact.jsonl.xz each response's header and the fields the app reads (layer 2); kept on
                                             this PC for good in tradier_compact/
  V20      every chain response parses to the same contracts from the compact file as from the verbatim one
  upload   both files as release assets of the PRIVATE repo REPO, release "YYYY-MM" (at most 1,000 assets a
           release, each under 2 GiB: about 4 a day). Every gh call names the repo (-R / repos/REPO): without it gh
           would use this folder's repo, the PUBLIC gex-pro. Nothing uploads unless the repo says PRIVATE.
  V19      download each asset back and compare its SHA-256
  manifest manifest/YYYY-MM.json in the private repo's git: name, bytes, SHA-256, responses, code commit
An asset already there is verified, never replaced. A bad or unreadable response is kept, flagged in the manifest and
Data health, and never deleted. This module deletes nothing but its own staging copy of a tar after V19 passed.
V21 (disk) only reports: below FLOOR_GB free it turns Data health red and asks for the owner's decision (an external
drive) before any verbatim day may leave this PC (the prompt's rule); it never removes a day by itself.
LSE data never comes here (its own folder; LSE stays on this PC).
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import lzma
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from gexsys import atomic, marketcal
from gexsys.providers import tradier, tradier_raw

log = logging.getLogger("gexpro.tradier_archive")

REPO = "WSEVwevx/gex-pro-data"
QUIET_FROM = dtime(8, 30)            # ET: no uploads and no tape from here to the close + 15 min on a trading day
FLOOR_GB = 50.0                # V21: under this, Data health turns red; nothing is ever deleted for space
EVERY_S = 1800
PART_BYTES = 1_500_000_000      # a verbatim tar is split before this: GitHub refuses assets of 2 GiB and more
OPTION_KEYS = ("symbol", "root_symbol", "option_type", "strike", "expiration_date", "contract_size", "bid", "ask",
               "bidsize", "asksize", "bid_date", "ask_date", "last", "trade_date", "volume", "open_interest",
               "open", "high", "low", "close", "prevclose", "greeks")
QUOTE_KEYS = ("symbol", "last", "bid", "ask", "bidsize", "asksize", "bid_date", "ask_date", "trade_date", "prevclose",
              "open", "high", "low", "close", "volume", "type")


def quiet_hours(now: datetime) -> bool:
    """True from 08:30 ET to the close + 15 min on a trading day: the live map has the PC and the rate budget.
    Was 18:00-08:00 ET for uploads until 6 Dec: the app stops itself after the close when no window is open, so a
    PC started after 08:00 and closed at night would never have uploaded on a weekday."""
    et = now.astimezone(marketcal.NY)
    d = et.date()
    if not marketcal.is_trading_day(d):
        return False
    return datetime.combine(d, QUIET_FROM, marketcal.NY) <= et < marketcal.rth_close_dt(d) + timedelta(minutes=15)


def root(configs=None) -> Path:
    """The folder that holds tradier_raw/: beside the snapshots, as gexsys/config.py puts it."""
    if configs:
        return Path(os.path.expandvars(str(configs[0].storage.get("root", "data/snapshots")))).parent
    return Path(os.path.expandvars("%LOCALAPPDATA%")) / "gexsys"


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ---------------------------------------------------------------------------------------------- pack and V20
def _reduce(path: str, body: dict) -> dict:
    """The fields the app reads (and step 2 will), same structure; everything else in a chain row is dropped."""
    if path.endswith("/options/chains"):
        opts = (body.get("options") or {}).get("option")
        rows = opts if isinstance(opts, list) else ([opts] if opts else [])
        return {"options": {"option": [{k: o[k] for k in OPTION_KEYS if k in o} for o in rows]}}
    if path.endswith("/quotes"):
        qs = (body.get("quotes") or {}).get("quote")
        rows = qs if isinstance(qs, list) else ([qs] if qs else [])
        return {"quotes": {"quote": [{k: q[k] for k in QUOTE_KEYS if k in q} for q in rows]}}
    return body                                       # expirations and anything else: whole


def pack(day_dir: Path, sym: str, day: str, out: Path) -> dict:
    """Build the verbatim tar and the compact file of one underlying's ET day. Returns what the manifest needs."""
    out.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in day_dir.iterdir() if p.is_file())
    parts, size = [[]], 0
    for p in files:
        n = p.stat().st_size
        if parts[-1] and size + n > PART_BYTES:
            parts.append([])
            size = 0
        parts[-1].append(p)
        size += n
    tars = []
    for k, group in enumerate(parts, 1):
        tar_path = out / (f"{sym}-{day}-verbatim.tar" if len(parts) == 1 else f"{sym}-{day}-verbatim-{k}.tar")
        with tarfile.open(tar_path, "w", format=tarfile.PAX_FORMAT) as tf:
            for p in group:
                tf.add(p, arcname=f"{sym}/{day}/{p.name}", recursive=False)
        tars.append(tar_path)
    bad, n = [], 0
    compact = out / f"{sym}-{day}-compact.jsonl.xz"
    tmp = out / (compact.name + ".part")
    with open(tmp, "wb") as raw_f:                        # streamed: a trading day may not fit in memory
        with lzma.open(raw_f, "wb", preset=6) as xz:
            for p in files:
                if not p.name.endswith(".gz"):
                    continue
                n += 1
                try:
                    head, body = tradier_raw.read(p)
                    row = {"file": p.name, "head": head}
                    if body is not None and head.get("status") == 200:
                        try:
                            row["body"] = _reduce(head.get("path", ""), json.loads(body.decode("utf-8") or "{}"))
                        except ValueError:
                            # not one JSON document, e.g. the streaming /markets/events answer (one JSON object per
                            # line): kept as text, like a failure's body. Flagged "bad" it was missing from the compact
                            # file and V20 refused the day every night (OTHER 13 Dec 2026). A chain answer stored this
                            # way still fails V20 ("no body in the compact file"), as it should.
                            row["raw"] = body.decode("utf-8", errors="replace")
                    elif body is not None:
                        row["raw"] = body.decode("utf-8", errors="replace")
                    xz.write(json.dumps(row, separators=(",", ":")).encode("utf-8") + b"\n")
                except Exception as e:      # noqa: BLE001 - kept in the tar, flagged, never deleted
                    bad.append(f"{p.name}: {type(e).__name__}: {e}")
        raw_f.flush()
        os.fsync(raw_f.fileno())
    os.replace(tmp, compact)
    return {"responses": n, "bad": bad, "verbatim": tars, "compact": compact}


def v20(day_dir: Path, compact: Path) -> tuple[bool, str]:
    """Every readable response is in the compact file, and every chain response parses (the provider's own parser)
    to identical contracts from the compact file as from the verbatim one. Streams: one response at a time."""
    p = tradier.TradierProvider(token="unused")          # only its parser: nothing is fetched
    seen, checked = set(), 0
    with lzma.open(compact, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            c = json.loads(line)
            seen.add(c["file"])
            head, body = tradier_raw.read(day_dir / c["file"])
            if c["head"] != head:
                return False, f"{c['file']}: header differs"
            if body is None or head.get("status") != 200 or not head.get("path", "").endswith("/options/chains"):
                continue
            if "body" not in c:
                return False, f"{c['file']} has no body in the compact file"
            sym = (head.get("params") or {}).get("symbol", "")
            full = (json.loads(body).get("options") or {}).get("option") or []
            full = full if isinstance(full, list) else [full]
            if [p._contract(o, sym, 100) for o in full] != [p._contract(o, sym, 100) for o in c["body"]["options"]["option"]]:
                return False, f"{c['file']}: contracts differ"
            checked += 1
    for f in sorted(day_dir.glob("*.gz")):
        if f.name not in seen:
            try:
                tradier_raw.read(f)
            except Exception:           # noqa: BLE001 - unreadable: flagged by pack, kept in the tar
                continue
            return False, f"{f.name} missing from the compact file"
    return True, f"{checked} chain responses identical"


# ---------------------------------------------------------------------------------------------- GitHub (gh)
def names_repo(args: list) -> bool:
    """True when a gh call names the private repo: -R REPO, `repo view REPO`, or a repos/REPO/ API path."""
    return (("-R" in args[:-1] and args[args.index("-R") + 1] == REPO) or args[:3] == ["repo", "view", REPO]
            or any(a.startswith(f"repos/{REPO}/") for a in args))


class Gh:
    """Every call names the private repo. run(args) -> stdout; raises RuntimeError on a non-zero exit."""
    def __init__(self, run: Optional[Callable[[list], str]] = None):
        self._run = run or self._subprocess

    @staticmethod
    def _subprocess(args: list) -> str:
        exe = shutil.which("gh")
        if not exe:
            raise RuntimeError("gh (GitHub CLI) is not installed or not on PATH")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=1800, creationflags=flags)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or f"gh exit {r.returncode}").strip()[:300])
        return r.stdout

    def run(self, args: list) -> str:
        if not names_repo(args):
            raise RuntimeError(f"refused: a gh call that does not name {REPO}")      # never the public repo
        return self._run(args)

    def private(self) -> bool:
        return self.run(["repo", "view", REPO, "--json", "visibility", "-q", ".visibility"]).strip() == "PRIVATE"

    def assets(self, tag: str) -> Optional[dict]:
        """{name: size} of a release's assets, or None when the release doesn't exist."""
        info = self.asset_info(tag)
        return None if info is None else {n: a["size"] for n, a in info.items()}

    def asset_info(self, tag: str) -> Optional[dict]:
        """{name: {"size", "created_at"}} of a release's assets, created_at being GitHub's own upload time
        ("2026-12-07T23:31:03Z"), or None when the release doesn't exist."""
        try:
            out = self.run(["release", "view", tag, "-R", REPO, "--json", "assets"])
        except RuntimeError as e:
            if "not found" in str(e).lower():
                return None
            raise
        return {a["name"]: {"size": a.get("size"), "created_at": a.get("createdAt")}
                for a in json.loads(out or "{}").get("assets", [])}

    def create(self, tag: str) -> None:
        self.run(["release", "create", tag, "-R", REPO, "--title", f"Tradier archive {tag}",
                  "--notes", "Private. Every Tradier response of the month (verbatim tars) and the compact files."])

    def upload(self, tag: str, path: Path) -> None:
        self.run(["release", "upload", tag, str(path), "-R", REPO])               # no --clobber: never replaces

    def download(self, tag: str, name: str, dest: Path) -> Path:
        self.run(["release", "download", tag, "-R", REPO, "-p", name, "-D", str(dest)])
        return dest / name

    def get_file(self, path: str) -> tuple[Optional[str], Optional[str]]:
        try:
            out = self.run(["api", f"repos/{REPO}/contents/{path}"])
        except RuntimeError as e:
            if "not found" in str(e).lower() or "404" in str(e):
                return None, None
            raise
        d = json.loads(out)
        return base64.b64decode(d["content"]).decode("utf-8"), d["sha"]

    def put_file(self, path: str, text: str, sha: Optional[str], message: str) -> None:
        args = ["api", "-X", "PUT", f"repos/{REPO}/contents/{path}", "-f", f"message={message}",
                "-f", f"content={base64.b64encode(text.encode('utf-8')).decode()}"]
        if sha:
            args += ["-f", f"sha={sha}"]
        self.run(args)


# ---------------------------------------------------------------------------------------------- the nightly run
class TradierArchive:
    name = "tradier_archive"

    def __init__(self, base: Optional[Path] = None, gh: Optional[Gh] = None, clock: Callable[[], float] = time.time,
                 free_gb: Optional[Callable[[], float]] = None, commit: Optional[Callable[[], str]] = None):
        self.base = Path(base) if base else root()
        self.gh = gh or Gh()
        self.clock = clock
        self.free_gb = free_gb or (lambda: shutil.disk_usage(self.base if self.base.exists() else self.base.parent).free / 1e9)
        self.commit = commit or _commit
        self.state_path = self.base / "tradier_archive.json"
        self.state = self._load()
        self.started = False
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"days": {}, "last_run": None, "last_ok": None, "error": None}

    def _save(self) -> None:
        atomic.write_text(self.state_path, json.dumps(self.state, indent=1, sort_keys=True))

    def due(self, now: datetime) -> bool:
        return not quiet_hours(now)

    def busy(self) -> bool:
        """Keeps the app up (gexpro/server.py watch_idle) while an upload runs or a complete day waits for one and
        the last try did not fail: with no window open the app would otherwise stop after the close."""
        if self._lock.locked():
            return True
        if not self.started or self.state.get("error"):
            return False
        now = datetime.now(timezone.utc)
        return self.due(now) and bool(self.pending(now))

    def pending(self, now: datetime) -> list[tuple[str, str, Path]]:
        """(sym, YYYYMMDD, folder) of every complete ET day not yet verified, oldest first."""
        today = now.astimezone(marketcal.NY).strftime("%Y%m%d")
        raw = self.base / "tradier_raw"
        out = []
        for sym_dir in sorted(raw.iterdir()) if raw.exists() else []:
            for d in sorted(sym_dir.iterdir()) if sym_dir.is_dir() else []:
                if d.is_dir() and d.name.isdigit() and d.name < today \
                        and not (self.state["days"].get(f"{sym_dir.name}-{d.name}") or {}).get("verified"):
                    out.append((sym_dir.name, d.name, d))
        return out

    def run_once(self, now: Optional[datetime] = None) -> dict:
        now = now or datetime.fromtimestamp(self.clock(), timezone.utc)
        with self._lock:
            try:
                self.state["free_gb"] = round(self.free_gb(), 1)
                todo = self.pending(now)
                if todo:
                    if not self.gh.private():
                        raise RuntimeError(f"{REPO} is not private: nothing uploaded")
                    failed = []
                    for sym, day, folder in todo:          # one bad day never holds up the others
                        try:
                            self._one(sym, day, folder)
                        except Exception as e:     # noqa: BLE001 - this day is retried next time
                            log.exception("tradier archive %s %s", sym, day)
                            failed.append(f"{sym} {day}: {e}")
                    if failed:
                        raise RuntimeError("; ".join(failed))
                self.state["error"] = None
                self.state["last_ok"] = now.isoformat()
            except Exception as e:     # noqa: BLE001 - shown in Data health, retried next time
                log.exception("tradier archive")
                self.state["error"] = f"{type(e).__name__}: {e}"[:300]
            self.state["last_run"] = now.isoformat()
            self._save()
            return dict(self.state)

    def _one(self, sym: str, day: str, folder: Path) -> None:
        key = f"{sym}-{day}"
        tag = f"{day[:4]}-{day[4:6]}"
        stage = self.base / "tradier_archive_staging"
        p = pack(folder, sym, day, stage)
        ok, why = v20(folder, p["compact"])
        if not ok:
            self.state["days"][key] = {"verified": False, "v20": why, "bad": p["bad"]}
            raise RuntimeError(f"V20 failed for {key}: {why}")
        have = self.gh.assets(tag)
        if have is None:
            self.gh.create(tag)
            have = {}
        entry = {"responses": p["responses"], "bad": p["bad"], "v20": why, "commit": self.commit(), "files": {}}
        for f in (*p["verbatim"], p["compact"]):
            sha = _sha(f)
            if f.name not in have:
                self.gh.upload(tag, f)
            with tempfile.TemporaryDirectory(dir=stage) as tmp:      # V19: download back, compare
                got = _sha(self.gh.download(tag, f.name, Path(tmp)))
            if got != sha:
                self.state["days"][key] = dict(entry, verified=False)
                raise RuntimeError(f"V19 failed: {f.name} on GitHub differs from this PC (never replaced; check by hand)")
            entry["files"][f.name] = {"bytes": f.stat().st_size, "sha256": sha}
        keep = self.base / "tradier_compact" / sym
        keep.mkdir(parents=True, exist_ok=True)
        os.replace(p["compact"], keep / p["compact"].name)                     # the compact copy stays here for good
        for t in p["verbatim"]:
            t.unlink()                                                        # a staging copy; the originals stay
        self._manifest(tag, entry)
        entry.update(verified=True, verified_at=datetime.now(timezone.utc).isoformat())
        self.state["days"][key] = entry
        self._save()

    def _manifest(self, tag: str, entry: dict) -> None:
        path = f"manifest/{tag}.json"
        text, sha = self.gh.get_file(path)
        m = json.loads(text) if text else {"repo": REPO, "assets": {}}
        for name, f in entry["files"].items():
            m["assets"][name] = dict(f, responses=entry["responses"], bad=entry["bad"], commit=entry["commit"])
        self.gh.put_file(path, json.dumps(m, indent=1, sort_keys=True) + "\n", sha, f"manifest {tag}")

    # ------------------------------------------------------------------------------------------ app component
    def routes(self) -> dict:
        return {}

    def start(self) -> None:
        if tradier.why_not_here() or not tradier.enabled():
            return
        self.started = True

        def loop():
            while not self._stop.wait(60 if not self.state.get("last_ok") else EVERY_S):
                try:
                    if self.due(datetime.now(timezone.utc)):
                        self.run_once()
                except Exception:          # noqa: BLE001 - the loop must outlive any error
                    log.exception("tradier archive loop")
        threading.Thread(target=loop, daemon=True, name="tradier-archive").start()

    def stop(self) -> None:
        self._stop.set()

    def build_static(self, data, state) -> dict:
        return {}

    def sources(self) -> list:
        if not self.started:
            return []
        st = self.state
        days = dict(st.get("days", {}))          # a copy: the nightly thread may be adding a day
        done = [k for k, v in days.items() if v.get("verified")]
        gb = sum(f["bytes"] for k in done for f in days[k].get("files", {}).values()) / 1e9
        bad = sum(len(v.get("bad") or []) for v in days.values())
        try:
            free = self.free_gb()
        except OSError:
            free = st.get("free_gb")
        err = st.get("error")
        if free is not None and free < FLOOR_GB:
            err = (err + "; " if err else "") + (f"this PC has {free:.0f} GB free (under {FLOOR_GB:.0f}): nothing is deleted; "
                                                 "the owner decides about an external drive before any day leaves this PC")
        waiting = len(self.pending(datetime.now(timezone.utc)))
        detail = (f"{len(done)} days verified on GitHub ({gb:.2f} GB), {waiting} waiting"
                  + (f"; this PC {free:.0f} GB free" if free is not None else "")
                  + ". Every Tradier response is kept for good: on this PC and, each night, uploaded to the private "
                    "repo and downloaded back to check it; the compact copy must rebuild the same contracts")   # checks V19, V20
        return [{"name": "Tradier archive (private GitHub repo)", "provider": f"GitHub release assets, {REPO} (private)",
                 "pages": [], "last_ok": st.get("last_ok"), "error": err, "fresh_h": 36, "detail": detail,
                 "note": f"{bad} unreadable responses kept and flagged" if bad else None}]

    def restore(self, sym: str, day: str, dest: Path) -> list[Path]:
        """Download one day's verbatim tar(s) from the private repo, check each against the manifest's SHA-256 and
        unpack into dest/{SYM}/{YYYYMMDD}/ (never over this PC's own tradier_raw). Returns the files unpacked."""
        tag = f"{day[:4]}-{day[4:6]}"
        text, _ = self.gh.get_file(f"manifest/{tag}.json")
        if not text:
            raise RuntimeError(f"no manifest for {tag}")
        want = {n: a for n, a in json.loads(text)["assets"].items()
                if n.startswith(f"{sym}-{day}-verbatim") and n.endswith(".tar")}
        if not want:
            raise RuntimeError(f"{sym} {day} is not in the archive")
        dest = Path(dest)
        if (self.base / "tradier_raw").resolve() in [dest.resolve(), *dest.resolve().parents]:
            raise RuntimeError("restore goes to its own folder, never into tradier_raw")
        dest.mkdir(parents=True, exist_ok=True)
        out = []
        with tempfile.TemporaryDirectory() as tmp:
            for name, a in sorted(want.items()):
                got = self.gh.download(tag, name, Path(tmp))
                if _sha(got) != a["sha256"]:
                    raise RuntimeError(f"{name}: SHA-256 differs from the manifest")
                with tarfile.open(got) as tf:
                    for m in tf.getmembers():
                        if not m.isfile() or m.name.startswith(("/", "..")) or ".." in Path(m.name).parts:
                            raise RuntimeError(f"{name}: unexpected member {m.name!r}")
                    tf.extractall(dest, filter="data")
                    out += [dest / m.name for m in tf.getmembers()]
        return out


def _commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10,
                              cwd=Path(__file__).resolve().parent.parent,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip() or "?"
    except Exception:              # noqa: BLE001
        return "?"
