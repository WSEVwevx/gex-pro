"""LSE's live option-trade stream: one background WebSocket, local only, the newest trade per contract in memory.

wss://data-ws.londonstrategicedge.com (protocol of LSE's own client, github.com/londonstrategicedge/lse-data):
  server {"type": "welcome"} -> client {"action": "auth", "api_key": ...} -> server {"type": "authenticated", "tier",
  "max_subscriptions"} -> client {"action": "subscribe_options", "underlying": "SPXW"} per root -> server
  {"type": "tick", "symbol": "SPXW261201C07410000", "ts", "price", "volume", "underlying_price", "iv", "delta", ...}
  per trade; client {"action": "ping"} every PING_INTERVAL s. Refusals: {"type": "error", "code", "message"}.
Free plan (LSE's docs, read 2026-12-01): 16 subscriptions per account, one connection per key, 50 GiB a month of
streamed data. A chain sends no backlog: the first ticks are the contracts' next trades.

Rules (CLAUDE.md, "LSE data local only"; notes/prompts/v1-finish.md section 2):
  - never on GitHub's servers, in the hosted build or the archive writer (lse.why_not_here); the key from
    lse.read_key() only, never logged, never in an error;
  - streams only from 5 minutes before the open to 5 minutes after the close (marketcal), trading days only;
  - bytes received are counted per UTC month on disk (%LOCALAPPDATA%/gexsys/lse/stream-<yyyy-mm>.json); streaming
    stops at 80% of the 50 GiB allowance, with the reason in Data health;
  - refusals are named: QUOTA_EXCEEDED / INVALID_KEY / MISSING_KEY stop for the day, LIMIT_REACHED and
    TOO_MANY_CONNECTIONS wait 10 minutes; any other drop reconnects with backoff (5 s doubling to 5 minutes);
  - only the newest trade per contract of today is kept (no tick history); parsing runs in this thread and readers
    get a copy taken under a lock, so the web server never waits on the socket.
The WebSocket client is the standard library's (RFC 6455, text frames, no extensions): the app has no dependencies.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import logging
import os
import shutil
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from .. import atomic, marketcal
from . import lse

log = logging.getLogger(__name__)
URL = "wss://data-ws.londonstrategicedge.com"
ROOTS = ("NDXP", "NDX", "QQQ", "SPXW", "SPX", "SPY")
PING_INTERVAL = 25
EARLY = timedelta(minutes=5)
ALLOWANCE = 50 * 2 ** 30
STOP_SHARE = 0.80
DOWN_AFTER = timedelta(minutes=5)       # no tick this long in the session: the stream counts as down
KEEP_DAYS = 10                          # saved minutes (below) kept this many days
FATAL = ("QUOTA_EXCEEDED", "INVALID_KEY", "MISSING_KEY")
WAIT_LONG = ("LIMIT_REACHED", "TOO_MANY_CONNECTIONS")
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class Closed(Exception):
    pass


class WebSocket:
    """A minimal client socket: connect, send text, receive text (None on a read timeout). Pings are answered."""

    def __init__(self, url: str, timeout: float = 10.0, connect=socket.create_connection):
        u = urllib.parse.urlsplit(url)
        host, port = u.hostname, u.port or (443 if u.scheme == "wss" else 80)
        raw = connect((host, port), timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if u.scheme == "wss" else raw
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path or '/'} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: gexsys\r\n\r\n").encode())
        self.buf, self.received = bytearray(), 0
        while b"\r\n\r\n" not in self.buf:
            if not self._fill() or len(self.buf) > 65536:
                raise Closed("no handshake answer")
        head, _, rest = bytes(self.buf).partition(b"\r\n\r\n")
        self.buf = bytearray(rest)
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise Closed(f"handshake refused: {lines[0][:80]}")
        want = base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()
        got = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
        if got.get("sec-websocket-accept") != want:
            raise Closed("handshake answer does not match the key")
        self.parts: list = []

    def _fill(self) -> bool:
        try:
            b = self.sock.recv(65536)
        except socket.timeout:
            return False
        if not b:
            raise Closed("connection closed")
        self.received += len(b)
        self.buf += b
        return True

    def _frame(self) -> Optional[tuple[bool, int, bytes]]:
        b = self.buf
        if len(b) < 2:
            return None
        fin, op, masked, n, i = b[0] & 0x80, b[0] & 0x0F, b[1] & 0x80, b[1] & 0x7F, 2
        if n == 126:
            if len(b) < 4:
                return None
            n, i = struct.unpack(">H", b[2:4])[0], 4
        elif n == 127:
            if len(b) < 10:
                return None
            n, i = struct.unpack(">Q", b[2:10])[0], 10
        mask = None
        if masked:
            if len(b) < i + 4:
                return None
            mask, i = b[i:i + 4], i + 4
        if len(b) < i + n:
            return None
        data = bytes(b[i:i + n])
        if mask:
            data = bytes(c ^ mask[j % 4] for j, c in enumerate(data))
        del b[:i + n]
        return bool(fin), op, data

    def _send(self, op: int, data: bytes) -> None:
        n, mask = len(data), os.urandom(4)
        head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
                                     if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.sock.sendall(head + mask + bytes(c ^ mask[j % 4] for j, c in enumerate(data)))

    def send(self, text: str) -> None:
        self._send(0x1, text.encode())

    def recv(self) -> Optional[str]:
        while True:
            fr = self._frame()
            if fr is None:
                if not self._fill():
                    return None
                continue
            fin, op, data = fr
            if op == 0x9:
                self._send(0xA, data)
            elif op == 0x8:
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 1005
                raise Closed(f"closed by the server ({code}{': ' + data[2:].decode('utf-8', 'replace') if data[2:] else ''})")
            elif op in (0x1, 0x2, 0x0):
                self.parts.append(data)
                if fin:
                    out, self.parts = b"".join(self.parts), []
                    return out.decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self._send(0x8, struct.pack(">H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def _month_file(cache: Path, now: datetime) -> Path:
    return cache / f"stream-{now:%Y-%m}.json"


class LiveStream:
    """The background stream. latest() returns ({symbol: newest tick today}, state); health_row() for Data health."""

    def __init__(self, key: Callable[[], Optional[str]] = lse.read_key, cache: Optional[Path] = None,
                 connect: Callable[[], object] = lambda: WebSocket(URL), clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep):
        self._key, self._connect, self.clock, self._sleep = key, connect, clock, sleep
        self.cache = Path(cache) if cache else lse.default_cache_dir()
        self._lock = threading.Lock()
        self._ticks: dict = {}
        self._day = None
        self.connected_since: Optional[datetime] = None
        self.down_since: Optional[datetime] = None
        self.reason: Optional[str] = "starting: connects with the first refresh"
        self.stopped_for_day: Optional[object] = None
        self.tier, self.max_subs = None, None
        self._recent: deque = deque()      # receive times of the last minute's ticks, oldest first
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._month_bytes, self._month = 0, None
        self._saved_at: Optional[datetime] = None
        self._pruned = None

    # ------------------------------------------------------------------ readers (any thread)
    def now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    def latest(self) -> tuple[dict, dict]:
        """(a copy of {symbol: tick}, the state): state["live"] is True when ticks are flowing (one within 5 minutes)."""
        now = self.now()
        with self._lock:
            ticks = dict(self._ticks) if self._day == now.astimezone(marketcal.NY).date() else {}
            newest = max((t["_rx"] for t in ticks.values()), default=None)
            per_min = sum(1 for r in self._recent if r >= now - timedelta(minutes=1))
            state = {"connected_since": self.connected_since, "newest": newest, "per_minute": per_min,
                     "contracts": len(ticks), "reason": self.reason, "down_since": self.down_since,
                     "month_gib": round(self._month_bytes / 2 ** 30, 3)}
        state["live"] = bool(newest and now - newest <= DOWN_AFTER and self.connected_since)
        if not state["live"] and not state["reason"]:
            state["reason"] = "no trade received for 5 minutes" if newest else "no trade received yet"
        return ticks, state

    def health_row(self) -> dict:
        _, st = self.latest()
        now = self.now()
        w = self.window(now)
        open_now = bool(w and w[0] + EARLY + DOWN_AFTER <= now <= w[1] - EARLY)
        detail = (f"connected since {st['connected_since'].astimezone(marketcal.NY):%H:%M} ET, {st['per_minute']} trades "
                  f"in the last minute, {st['contracts']} contracts traded today, {st['month_gib']} GiB of 50 this month"
                  ) if st["live"] else None
        row = {"name": "Live option vol (LSE stream)", "provider": lse.CREDIT, "pages": ["Levels", "Live table", "Heatmap"],
               "last_ok": st["newest"].isoformat() if st["newest"] else None, "error": None, "note": None,
               "detail": detail}
        if st["live"]:
            row["fresh_h"] = 0.1
        elif open_now:
            row["error"] = st["reason"] + (f" (since {st['down_since'].astimezone(marketcal.NY):%H:%M} ET)"
                                           if st["down_since"] else "")
        else:
            # off by design outside the session: "Working", with when it last streamed (the newest saved minute)
            last = self.last_saved()
            row["last_ok"] = row["last_ok"] or (last.isoformat() if last else None)
            row["detail"] = ("streams in the session only (5 minutes before the open to 5 after the close)"
                             + (f"; last streamed {last.astimezone(marketcal.NY):%d %b %H:%M} ET" if last else ""))
        return row

    def last_saved(self) -> Optional[datetime]:
        """When the newest saved minute was written (UTC), or None when none is on disk."""
        try:
            files = list((self.cache / "stream").glob("*/*.json.gz"))
            t = max((f.stat().st_mtime for f in files), default=None)
        except OSError:
            return None
        return datetime.fromtimestamp(t, timezone.utc) if t else None

    # ------------------------------------------------------------------ the thread
    def start(self) -> "LiveStream":
        if self._thread is None or not self._thread.is_alive():
            if lse.why_not_here():
                self.reason = lse.why_not_here()
                return self
            self._stop.clear()
            self.reseed(self.now())
            self._thread = threading.Thread(target=self.run, name="lse-stream", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def window(self, now: datetime) -> Optional[tuple[datetime, datetime]]:
        """Today's streaming window (open - 5 min, close + 5 min) in UTC, or None on a non-trading day."""
        d = now.astimezone(marketcal.NY).date()
        if not marketcal.is_trading_day(d):
            return None
        return marketcal.rth_open_dt(d) - EARLY, marketcal.rth_close_dt(d) + EARLY

    def _down(self, why: str) -> None:
        with self._lock:
            self.reason = why
            if self.connected_since or not self.down_since:
                self.down_since = self.now()
            self.connected_since = None

    def run(self) -> None:
        backoff = 5.0
        while not self._stop.is_set():
            try:
                backoff = self._turn(backoff)
            except Exception as e:                           # noqa: BLE001 - a bug here must not end the stream for good
                log.exception("stream loop failed; retrying in 60 s")
                try:
                    self._down(f"stream loop failed ({type(e).__name__}); retrying in 60 s")
                except Exception:                            # noqa: BLE001
                    pass
                self._sleep(60)

    def _turn(self, backoff: float) -> float:
        """One pass of the loop: connect when in the window, else wait. Returns the next reconnect backoff."""
        now = self.now()
        w = self.window(now)
        if self.stopped_for_day == now.astimezone(marketcal.NY).date():
            self._sleep(60)
            return backoff
        if not w or not (w[0] <= now <= w[1]):
            self._down("outside the session (streams from 5 minutes before the open to 5 after the close)")
            self._sleep(60)
            return backoff
        if self._over_quota(now):
            self._sleep(300)
            return backoff
        try:
            wait = self.session(w[1])
            backoff = 5.0
        except Exception as e:                           # noqa: BLE001 - any drop reconnects; the key is never in e
            self._down(f"connection lost ({type(e).__name__}: {str(e)[:120]})")
            wait, backoff = backoff, min(backoff * 2, 300.0)
        if wait:
            self._sleep(wait)
        return backoff

    def _over_quota(self, now: datetime) -> bool:
        used = self._load_month(now)
        if used >= STOP_SHARE * ALLOWANCE:
            self._down(f"stopped at {used / 2 ** 30:.1f} GiB this month, 80% of LSE's free 50 GiB")
            return True
        return False

    def _load_month(self, now: datetime) -> int:
        m = f"{now:%Y-%m}"
        if self._month != m:
            try:
                self._month_bytes = int(json.loads(_month_file(self.cache, now).read_text(encoding="utf-8"))["bytes"])
            except (OSError, ValueError, KeyError, TypeError):
                self._month_bytes = 0
            self._month = m
        return self._month_bytes

    def _save_month(self, now: datetime) -> None:
        try:
            self.cache.mkdir(parents=True, exist_ok=True)
            # whole or not at all: a cut-off file read back as 0 bytes would undercount the 80% guard
            atomic.write_text(_month_file(self.cache, now), json.dumps({"bytes": self._month_bytes}))
        except OSError as e:
            log.warning("lse stream: byte count not saved (%s)", e)

    def session(self, until: datetime) -> float:
        """One connection until `until`, a stop or a refusal; the seconds to wait before the next one."""
        key = self._key()
        if not key:
            self._down("no LSE key on this computer")
            self.stopped_for_day = self.now().astimezone(marketcal.NY).date()
            return 0.0
        ws = self._connect()
        counted, last_save, last_ping = 0, self.clock(), self.clock()
        try:
            ws.send(json.dumps({"action": "auth", "api_key": key}))
            while not self._stop.is_set():
                now = self.now()
                if now > until:
                    self._down("the session is over")
                    return 0.0
                if self.clock() - last_ping >= PING_INTERVAL:
                    ws.send(json.dumps({"action": "ping"}))
                    last_ping = self.clock()
                raw = ws.recv()
                got = getattr(ws, "received", 0)
                self._month_bytes, counted = self._load_month(now) + got - counted, got
                if self.clock() - last_save >= 60:
                    self._save_month(now)
                    self.save_minute(now)
                    last_save = self.clock()
                    if self._month_bytes >= STOP_SHARE * ALLOWANCE:
                        self._over_quota(now)
                        return 0.0
                if raw is None:
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                wait = self.handle(msg, ws, now)
                if wait is not None:
                    return wait
            return 0.0
        finally:
            self._save_month(self.now())
            ws.close()

    def handle(self, msg: dict, ws, now: datetime) -> Optional[float]:
        """One message; None to go on, else the seconds to wait before reconnecting."""
        typ = msg.get("type")
        if typ == "tick":
            self._tick(msg, now)
        elif typ == "authenticated":
            self.tier, self.max_subs = msg.get("tier"), msg.get("max_subscriptions")
            for r in ROOTS:
                ws.send(json.dumps({"action": "subscribe_options", "underlying": r}))
            with self._lock:
                self.connected_since, self.reason, self.down_since = now, None, None
        elif typ == "error":
            code, text = str(msg.get("code") or ""), str(msg.get("message") or "")[:160]
            if code in FATAL:
                self._down(f"LSE refused: {code} {text}".strip() + "; stopped until tomorrow")
                self.stopped_for_day = now.astimezone(marketcal.NY).date()
                return 60.0
            if code in WAIT_LONG:
                self._down(f"LSE refused: {code} {text}".strip() + "; trying again in 10 minutes")
                return 600.0
            if not self.connected_since:
                self._down(f"LSE refused before authenticating: {code or 'error'} {text}".strip())
                return 300.0
            log.warning("lse stream: %s %s", code, text)
        return None

    def reseed(self, now: datetime) -> int:
        """Load today's saved minutes back into memory when the app starts mid-session. LSE resends no earlier trades
        (a chain has no backlog), so without this a restart at 11:00 would lose the morning's trades for the live smile.
        Each tick keeps the time it was saved as its receive time, so the stream does not look live before a real tick
        arrives. Returns the contracts loaded."""
        day = now.astimezone(marketcal.NY).date()
        loaded: dict = {}
        last = None
        for f in sorted((self.cache / "stream" / f"{day}").glob("*.json.gz")):
            try:
                with gzip.open(f, "rt", encoding="utf-8") as fh:
                    rec = json.load(fh)
                at = datetime.fromisoformat(rec["saved_at"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if at > now:
                break
            for sym, t in (rec.get("ticks") or {}).items():
                loaded[sym] = dict(t, _rx=at)
            last = at
        if not loaded:
            return 0
        with self._lock:
            if self._day != day:
                self._ticks, self._day = {}, day
            for sym, t in loaded.items():
                old = self._ticks.get(sym)
                if old is None or str(t.get("ts") or "") > str(old.get("ts") or ""):
                    self._ticks[sym] = t
        self._saved_at = max(self._saved_at or last, last)   # the next minute saves only what is new
        log.info("lse stream: %d contracts reloaded from today's saved minutes", len(loaded))
        return len(loaded)

    def save_minute(self, now: datetime) -> None:
        """The contracts that traded since the last save, gzipped, in %LOCALAPPDATA%/gexsys/lse/stream/<ET date>/:
        about 10-15 MB a session (a full copy each minute would be ~230 MB). replay() rebuilds any minute; kept
        KEEP_DAYS days. Local only: the folder is never in git (LSE data)."""
        day = now.astimezone(marketcal.NY).date()
        with self._lock:
            changed = {s: {k: v for k, v in t.items() if k != "_rx"} for s, t in self._ticks.items()
                       if self._saved_at is None or t["_rx"] > self._saved_at}
        self._saved_at = now
        try:
            if changed:
                folder = self.cache / "stream" / f"{day}"
                folder.mkdir(parents=True, exist_ok=True)
                # whole or absent: minutes are deltas, so a cut-off file would lose its trades for the recount
                atomic.write_gzip_text(folder / f"{now.astimezone(marketcal.NY):%H%M%S}.json.gz",
                                       json.dumps({"saved_at": now.isoformat(), "ticks": changed}, separators=(",", ":")))
            if self._pruned != day:
                self._pruned = day
                cut = f"{day - timedelta(days=KEEP_DAYS)}"
                for old in (self.cache / "stream").glob("*"):
                    if old.is_dir() and old.name < cut:
                        shutil.rmtree(old, ignore_errors=True)
        except OSError as e:
            log.warning("lse stream: minute not saved (%s)", e)

    def _tick(self, msg: dict, now: datetime) -> None:
        sym = msg.get("symbol")
        if not sym:
            return
        day = now.astimezone(marketcal.NY).date()
        t = {k: msg.get(k) for k in ("ts", "price", "volume", "iv", "underlying_price")}
        t["_rx"] = now
        with self._lock:
            if self._day != day:
                self._ticks, self._day = {}, day
            old = self._ticks.get(sym)
            if old is None or str(t["ts"] or "") >= str(old["ts"] or ""):
                self._ticks[sym] = t
            self._recent.append(now)
            cut = now - timedelta(minutes=1)
            while self._recent[0] < cut:
                self._recent.popleft()


def replay(cache: Path, day, until: Optional[datetime] = None) -> dict:
    """{symbol: newest tick} as the stream held it at `until` (default: the end of the day), rebuilt from the saved
    minutes of `day` (a date in ET): the raw input of the recount and of a replay. Local only."""
    out: dict = {}
    folder = Path(cache) / "stream" / f"{day}"
    for f in sorted(folder.glob("*.json.gz")):
        try:
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            continue
        if until is not None and datetime.fromisoformat(rec["saved_at"]) > until:
            break
        out.update(rec.get("ticks") or {})
    return out


_SHARED: Optional[LiveStream] = None
_SHARED_LOCK = threading.Lock()


def shared() -> LiveStream:
    """The app's one stream (one connection per key). Not started here: the OCC provider starts it on its first
    snapshot (OccProvider._live), so building a provider, a component or a test never opens a connection."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = LiveStream()
        return _SHARED
