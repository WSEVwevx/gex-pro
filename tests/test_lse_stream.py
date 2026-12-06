"""LSE's live stream (gexsys/providers/lse_stream.py) on fake sockets: no test reaches the network, and no LSE value
sits in the repo (the ticks are synthetic, shaped like the 2026-12-01 probe's)."""
import json
import os
import struct
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from gexsys import marketcal
from gexsys.providers import lse_stream as LS

UTC = timezone.utc
KEY = "synthetic-key-123"
IN = datetime(2026, 12, 1, 19, 30, tzinfo=UTC)            # Tuesday 14:30 ET


def tick(sym="SPXW261201C07410000", ts="2026-12-01T19:29:59+00:00", iv=0.15, price=3.2):
    return {"type": "tick", "symbol": sym, "ts": ts, "price": price, "bid": None, "ask": None, "volume": 3,
            "underlying_price": 7405.8, "iv": iv, "delta": 0.37, "gamma": 0.03, "theta": -48.1, "vega": 0.33}


class FakeWs:
    """Answers recv() from a script; records what was sent; `received` grows as LSE's byte count would."""

    def __init__(self, script, clock=None, step=0.0):
        self.script, self.sent, self.closed, self.received = list(script), [], False, 0
        self.clock, self.step = clock, step

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self):
        if self.clock:
            self.clock.t += self.step
        if not self.script:
            raise LS.Closed("connection closed")
        m = self.script.pop(0)
        if m is None:
            return None
        raw = json.dumps(m)
        self.received += len(raw) + 4
        return raw

    def close(self):
        self.closed = True


class Clock:
    def __init__(self, at):
        self.t = at.timestamp()

    def __call__(self):
        return self.t


def stream(tmp, at=IN, script=(), key=KEY, step=0.0):
    clk = Clock(at)
    ws = FakeWs(script, clk, step)
    s = LS.LiveStream(key=lambda: key, cache=Path(tmp), connect=lambda: ws, clock=clk, sleep=lambda s: None)
    return s, ws, clk


class Protocol(unittest.TestCase):
    def test_auth_then_six_option_roots_and_ticks_kept_newest_per_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, ws, _ = stream(tmp, script=[{"type": "welcome"}, {"type": "authenticated", "tier": "registered",
                                                                    "max_subscriptions": 16},
                                           tick(ts="2026-12-01T19:29:50+00:00", price=3.0),
                                           tick(ts="2026-12-01T19:29:59+00:00", price=3.2),
                                           tick(ts="2026-12-01T19:29:55+00:00", price=3.1),     # late, older trade
                                           tick(sym="NDXP261202P27000000")])
            with self.assertRaises(LS.Closed):
                s.session(IN + timedelta(hours=1))
            self.assertEqual(ws.sent[0], {"action": "auth", "api_key": KEY})
            self.assertEqual([m["underlying"] for m in ws.sent[1:]], list(LS.ROOTS))
            self.assertTrue(all(m["action"] == "subscribe_options" for m in ws.sent[1:]))
            self.assertLessEqual(len(LS.ROOTS), 16)
            ticks, st = s.latest()
            self.assertEqual(ticks["SPXW261201C07410000"]["price"], 3.2)
            self.assertEqual(len(ticks), 2)
            self.assertTrue(st["live"])
            self.assertEqual(st["per_minute"], 4)
            self.assertTrue(ws.closed)

    def test_the_key_is_never_in_state_health_or_saved_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _, _ = stream(tmp, script=[{"type": "authenticated"}, tick(),
                                          {"type": "error", "code": "SOMETHING", "message": "bad"}])
            with self.assertRaises(LS.Closed):
                s.session(IN + timedelta(hours=1))
            blob = json.dumps([s.latest()[1], s.health_row()], default=str) + "".join(
                p.read_text(encoding="utf-8") for p in Path(tmp).iterdir())
            self.assertNotIn(KEY, blob)

    def test_a_new_day_starts_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _, clk = stream(tmp, script=[{"type": "authenticated"}, tick()])
            with self.assertRaises(LS.Closed):
                s.session(IN + timedelta(hours=1))
            clk.t = (IN + timedelta(days=1)).timestamp()
            self.assertEqual(s.latest()[0], {})


class Refusals(unittest.TestCase):
    def run_error(self, code, authed=True):
        with tempfile.TemporaryDirectory() as tmp:
            s, ws, _ = stream(tmp, script=([{"type": "authenticated"}] if authed else [])
                              + [{"type": "error", "code": code, "message": "refused"}])
            wait = s.session(IN + timedelta(hours=1))
            return s, wait, ws

    def test_quota_and_bad_keys_stop_for_the_day(self):
        for code in ("QUOTA_EXCEEDED", "INVALID_KEY", "MISSING_KEY"):
            s, wait, ws = self.run_error(code)
            self.assertEqual(s.stopped_for_day, date(2026, 12, 1), code)
            self.assertIn(code, s.latest()[1]["reason"])
            self.assertTrue(ws.closed)

    def test_limits_wait_ten_minutes(self):
        for code in ("LIMIT_REACHED", "TOO_MANY_CONNECTIONS"):
            s, wait, _ = self.run_error(code)
            self.assertEqual(wait, 600.0, code)
            self.assertIsNone(s.stopped_for_day)
            self.assertFalse(s.latest()[1]["live"])

    def test_an_error_before_authenticating_waits_five_minutes(self):
        s, wait, _ = self.run_error("WHATEVER", authed=False)
        self.assertEqual(wait, 300.0)

    def test_no_key_means_no_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, ws, _ = stream(tmp, key=None, script=[{"type": "authenticated"}])
            s.session(IN + timedelta(hours=1))
            self.assertEqual(ws.sent, [])
            self.assertIn("no LSE key", s.latest()[1]["reason"])

    def test_drops_reconnect_with_growing_backoff_and_never_spin(self):
        with tempfile.TemporaryDirectory() as tmp:
            waits, n = [], [0]
            clk = Clock(IN)

            def connect():
                n[0] += 1
                if n[0] > 4:
                    s.stop()
                raise OSError("network down")
            s = LS.LiveStream(key=lambda: KEY, cache=Path(tmp), connect=connect, clock=clk, sleep=waits.append)
            s.run()
            self.assertEqual(waits[:4], [5.0, 10.0, 20.0, 40.0])
            self.assertIn("connection lost", s.latest()[1]["reason"])


class Window(unittest.TestCase):
    def test_streams_from_five_before_the_open_to_five_after_the_close(self):
        s = LS.LiveStream(key=lambda: KEY, cache=Path("."), connect=None)
        w = s.window(IN)
        self.assertEqual(w, (marketcal.rth_open_dt(date(2026, 12, 1)) - timedelta(minutes=5),
                             marketcal.rth_close_dt(date(2026, 12, 1)) + timedelta(minutes=5)))
        self.assertIsNone(s.window(datetime(2026, 11, 26, 18, 0, tzinfo=UTC)))          # Thanksgiving
        early = s.window(datetime(2026, 11, 27, 16, 0, tzinfo=UTC))
        self.assertEqual(early[1].astimezone(marketcal.NY).strftime("%H:%M"), "13:05")  # early close

    def test_outside_the_window_it_never_connects(self):
        with tempfile.TemporaryDirectory() as tmp:
            sleeps = []
            clk = Clock(datetime(2026, 12, 1, 22, 0, tzinfo=UTC))                      # 17:00 ET
            s = LS.LiveStream(key=lambda: KEY, cache=Path(tmp), connect=lambda: self.fail("connected"), clock=clk,
                              sleep=lambda x: (sleeps.append(x), s.stop()))
            s.run()
            self.assertEqual(sleeps, [60])
            self.assertIn("outside the session", s.latest()[1]["reason"])

    def test_the_session_ends_at_the_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, ws, _ = stream(tmp, script=[{"type": "authenticated"}] + [tick()] * 5, step=60.0)
            self.assertEqual(s.session(IN + timedelta(minutes=2)), 0.0)
            self.assertTrue(ws.closed)
            self.assertIn("session is over", s.latest()[1]["reason"])

    def test_health_says_down_in_the_session_and_waiting_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _, clk = stream(tmp)
            row = s.health_row()
            self.assertTrue(row["error"])
            self.assertEqual(row["name"], "Live option vol (LSE stream)")
            clk.t = datetime(2026, 12, 1, 23, 0, tzinfo=UTC).timestamp()
            row = s.health_row()
            self.assertIsNone(row["error"])
            self.assertIn("session only", row["detail"])

    def test_no_tick_for_five_minutes_is_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _, clk = stream(tmp, script=[{"type": "authenticated"}, tick()])
            with self.assertRaises(LS.Closed):
                s.session(IN + timedelta(hours=1))
            s.connected_since = IN
            self.assertTrue(s.latest()[1]["live"])
            clk.t += 5 * 60 + 1
            st = s.latest()[1]
            self.assertFalse(st["live"])


class Quota(unittest.TestCase):
    def test_bytes_are_counted_per_month_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, ws, _ = stream(tmp, script=[{"type": "authenticated"}] + [tick()] * 50, step=2.0)
            with self.assertRaises(LS.Closed):
                s.session(IN + timedelta(hours=1))
            saved = json.loads((Path(tmp) / "stream-2026-12.json").read_text(encoding="utf-8"))["bytes"]
            self.assertEqual(saved, ws.received)
            s2, ws2, _ = stream(tmp, script=[{"type": "authenticated"}, tick()])
            with self.assertRaises(LS.Closed):
                s2.session(IN + timedelta(hours=1))
            self.assertEqual(json.loads((Path(tmp) / "stream-2026-12.json").read_text())["bytes"], saved + ws2.received)

    def test_it_stops_at_80_percent_of_the_allowance(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "stream-2026-12.json").write_text(json.dumps({"bytes": int(0.8 * LS.ALLOWANCE)}))
            sleeps = []
            clk = Clock(IN)
            s = LS.LiveStream(key=lambda: KEY, cache=Path(tmp), connect=lambda: self.fail("connected"), clock=clk,
                              sleep=lambda x: (sleeps.append(x), s.stop()))
            s.run()
            self.assertEqual(sleeps, [300])
            self.assertIn("80%", s.latest()[1]["reason"])


class FakeSock:
    """A raw socket for the WebSocket class: the server's handshake answer, then the frames given."""

    def __init__(self, frames, accept=True):
        self.out, self.inbox, self.accept, self.frames = b"", [], accept, frames

    def sendall(self, b):
        self.out += b
        if b.startswith(b"GET "):
            import base64, hashlib
            key = [ln.split(b": ")[1] for ln in b.split(b"\r\n") if ln.startswith(b"Sec-WebSocket-Key")][0]
            acc = base64.b64encode(hashlib.sha1(key + LS._GUID.encode()).digest()) if self.accept else b"wrong"
            self.inbox = [b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          b"Sec-WebSocket-Accept: " + acc + b"\r\n\r\n" + self.frames[0]] + self.frames[1:]

    def recv(self, n):
        return self.inbox.pop(0) if self.inbox else b""

    def close(self):
        pass


def frame(op, data, fin=True):
    n = len(data)
    head = bytes([(0x80 if fin else 0) | op]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n))
    return head + data


class Frames(unittest.TestCase):
    def ws(self, frames, accept=True):
        sock = FakeSock(frames, accept)
        return LS.WebSocket("ws://example.invalid/", connect=lambda addr, timeout: sock), sock

    def test_text_fragments_pings_and_close(self):
        big = json.dumps(tick()).encode() * 2
        ws, sock = self.ws([frame(0x1, b'{"type":"welcome"}') + frame(0x9, b"hi"),
                            frame(0x1, big[:100], fin=False), frame(0x0, big[100:]),
                            frame(0x8, struct.pack(">H", 1000) + b"bye")])
        self.assertEqual(ws.recv(), '{"type":"welcome"}')
        self.assertEqual(ws.recv(), big.decode())
        self.assertIn(bytes([0x8A, 0x80 | 2]), sock.out)        # the ping was answered with a masked pong
        with self.assertRaises(LS.Closed) as e:
            ws.recv()
        self.assertIn("1000", str(e.exception))
        self.assertGreater(ws.received, len(big))

    def test_a_wrong_handshake_is_refused(self):
        with self.assertRaises(LS.Closed):
            self.ws([b""], accept=False)

    def test_sent_frames_are_masked_text(self):
        ws, sock = self.ws([b""])
        sock.out = b""
        ws.send('{"action":"ping"}')
        self.assertEqual(sock.out[0], 0x81)
        self.assertEqual(sock.out[1], 0x80 | 17)
        mask, body = sock.out[2:6], sock.out[6:]
        self.assertEqual(bytes(c ^ mask[i % 4] for i, c in enumerate(body)), b'{"action":"ping"}')


class Saved(unittest.TestCase):
    """The per-minute save (v1-finish §2, required since v13): the raw input of gate 2's recount."""

    def feed(self, s, at, *ticks):
        for t in ticks:
            s._tick(t, at)

    def test_each_minute_saves_only_what_traded_and_replay_rebuilds_any_minute(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _, _ = stream(tmp)
            a, b = IN, IN + timedelta(minutes=1)
            self.feed(s, a, tick(sym="SPXW261201C07410000", price=3.0), tick(sym="SPXW261201P07400000", price=2.0))
            s.save_minute(a)
            self.feed(s, b, tick(sym="SPXW261201C07410000", ts="2026-12-01T19:30:30+00:00", price=3.5))
            s.save_minute(b)
            s.save_minute(b + timedelta(minutes=1))                     # nothing traded: no file
            files = sorted((Path(tmp) / "stream" / "2026-12-01").glob("*.json.gz"))
            self.assertEqual([f.name for f in files], ["143000.json.gz", "143100.json.gz"])
            import gzip
            with gzip.open(files[1], "rt", encoding="utf-8") as fh:
                self.assertEqual(list(json.load(fh)["ticks"]), ["SPXW261201C07410000"])   # only the contract that traded
            at_a = LS.replay(Path(tmp), date(2026, 12, 1), a)
            self.assertEqual(at_a["SPXW261201C07410000"]["price"], 3.0)
            end = LS.replay(Path(tmp), date(2026, 12, 1))
            self.assertEqual((end["SPXW261201C07410000"]["price"], end["SPXW261201P07400000"]["price"]), (3.5, 2.0))
            self.assertNotIn("_rx", end["SPXW261201P07400000"])
            self.assertNotIn(KEY, "".join(gzip.open(f, "rt").read() for f in files))

    def test_a_restart_mid_session_reloads_the_morning(self):
        # LSE resends no earlier trades: without the reload, an app restarted at 14:32 would lose every trade before it
        with tempfile.TemporaryDirectory() as tmp:
            s, _, _ = stream(tmp)
            a = IN
            self.feed(s, a, tick(sym="SPXW261201C07410000", price=3.0), tick(sym="SPXW261201P07400000", price=2.0))
            s.save_minute(a)
            later = IN + timedelta(minutes=2)
            fresh, _, _ = stream(tmp, at=later)                       # a new process: empty memory
            self.assertEqual(fresh.reseed(later), 2)
            ticks, state = fresh.latest()
            self.assertEqual(sorted((k, v["price"]) for k, v in ticks.items()),
                             [("SPXW261201C07410000", 3.0), ("SPXW261201P07400000", 2.0)])
            self.assertFalse(state["live"])                            # not live until a real tick arrives
            self.assertEqual(state["newest"], a)                       # the time it was saved, not now
            self.feed(fresh, later, tick(sym="SPXW261201C07410000", ts="2026-12-01T19:31:50+00:00", price=3.4))
            fresh.save_minute(later)
            files = sorted((Path(tmp) / "stream" / "2026-12-01").glob("*.json.gz"))
            import gzip
            with gzip.open(files[-1], "rt", encoding="utf-8") as fh:
                self.assertEqual(list(json.load(fh)["ticks"]), ["SPXW261201C07410000"])   # only the new trade
            self.assertEqual(LS.replay(Path(tmp), date(2026, 12, 1))["SPXW261201C07410000"]["price"], 3.4)

    def test_reseed_ignores_other_days_and_later_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _, _ = stream(tmp)
            s._tick(tick(), IN)
            s.save_minute(IN)
            fresh, _, _ = stream(tmp, at=IN - timedelta(minutes=5))
            self.assertEqual(fresh.reseed(IN - timedelta(minutes=5)), 0)   # saved after "now": never read ahead
            nextday, _, _ = stream(tmp, at=IN + timedelta(days=1))
            self.assertEqual(nextday.reseed(IN + timedelta(days=1)), 0)

    def test_old_days_are_kept_for_good(self):
        """The owner, 6 Dec 2026: "make sure this data never gets deleted" (saved minutes used to go after 10 days)."""
        with tempfile.TemporaryDirectory() as tmp:
            for d in ("2026-01-02", "2026-11-20", "2026-11-21", "2026-11-25"):
                (Path(tmp) / "stream" / d).mkdir(parents=True)
            s, _, _ = stream(tmp)
            self.feed(s, IN, tick())
            s.save_minute(IN)
            self.assertEqual(sorted(p.name for p in (Path(tmp) / "stream").iterdir()),
                             ["2026-01-02", "2026-11-20", "2026-11-21", "2026-11-25", "2026-12-01"])

    def test_the_session_saves_every_minute(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _, _ = stream(tmp, script=[{"type": "authenticated"}] + [tick()] * 4, step=31.0)
            with self.assertRaises(LS.Closed):
                s.session(IN + timedelta(hours=1))
            self.assertTrue(list((Path(tmp) / "stream" / "2026-12-01").glob("*.json.gz")))


class Local(unittest.TestCase):
    def test_never_on_github_or_in_the_hosted_build(self):
        for env in ({"GITHUB_ACTIONS": "true"}, {"GEX_NO_LSE": "1"}):
            with mock.patch.dict(os.environ, env):
                s = LS.LiveStream(key=lambda: KEY, cache=Path("."), connect=lambda: self.fail("connected"))
                s.start()
                self.assertIsNone(s._thread)
                self.assertIn("local only", s.latest()[1]["reason"])

    def test_building_the_shared_stream_does_not_connect(self):
        with mock.patch.object(LS, "_SHARED", None), mock.patch.object(LS.LiveStream, "start") as start:
            LS.shared()
            start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
