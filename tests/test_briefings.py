"""NY AM and Asia briefings: schedule, text, storage, catch-up."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from briefings import schedule as sch
from briefings.component import BriefingsComponent
from briefings.compose import compose
from briefings.weekly import recap
from gexsys.marketcal import is_trading_day

NY = sch.NY


def et(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=NY)


def ctx(now, regime="NEGATIVE", zg=30000.0):
    return {"now": now.astimezone(timezone.utc).isoformat(),
            "markets": [{"market": "NQ", "price": 29100.0, "asof": now.isoformat(), "quality": "DL", "options": "NDX+QQQ",
                         "regime": regime, "net": -1e10, "zero_gamma": zg, "call_wall": 29800.0, "put_wall": 28980.0,
                         "abs_gamma": 28980.0, "nearest": {"label": "0DTE", "zero_gamma": 29900.0, "call_wall": 29700.0, "put_wall": 29000.0},
                         "em": {"anchor": 29050.0, "daily": 400.0, "weekly": 700.0, "weekly_expiry": "2026-10-23"},
                         "bias": {"bias": "Bearish", "confidence": "Medium", "day_type": "Trend / expansion", "target": 28800.0,
                                  "range": [28600.0, 29400.0], "summary": "x"},
                         "delta": {"zero_gamma": -12.5, "net_change": -1e8, "regime_changed": False, "prev_regime": regime}}],
            "events": [{"title": "CPI m/m", "country": "USD", "time": "2026-10-20T08:30:00-04:00", "impact": "High", "forecast": "0.3%", "previous": "0.4%"},
                       {"title": "Tiny thing", "country": "USD", "time": "2026-10-20T10:00:00-04:00", "impact": "Low"},
                       {"title": "BOJ Policy Rate", "country": "JPY", "time": "2026-10-20T23:00:00-04:00", "impact": "High"},
                       {"title": "Retail Sales", "country": "USD", "time": "2026-10-21T08:30:00-04:00", "impact": "High"}],
            "posts": [{"time": (now - timedelta(hours=2)).isoformat(), "text": "TARIFFS on China!", "market_words": ["china", "tariff"],
                       "tone": "bearish", "url": "https://x.example/1"},
                      {"time": (now - timedelta(hours=1)).isoformat(), "text": "Happy birthday", "market_words": [], "tone": None}]}


def week_bars(closes, start=date(2026, 10, 23), gap=None):
    """closes[0] is the Friday before; the rest are Monday onward. gap = (index, open) overrides that day's open."""
    days = [start] + [start + timedelta(days=3 + i) for i in range(len(closes) - 1)]
    out = {}
    for i, (d, c) in enumerate(zip(days, closes)):
        o = closes[i - 1] if i else c
        if gap and gap[0] == i:
            o = gap[1]
        out[d.isoformat()] = {"open": o, "high": max(o, c) + 1, "low": min(o, c) - 1, "close": c}
    return out


def week_input(**kw):
    idx = {"S&P 500": week_bars([100, 101, 102, 103, 102, 98], gap=(5, 99)), "Nasdaq-100": week_bars([200, 202, 204, 206, 204, 190]),
           "Dow": week_bars([300, 300, 300, 300, 300, 303]), "Russell 2000": week_bars([400, 400, 400, 400, 400, 396]),
           "VIX": week_bars([15, 15, 15, 16, 17, 20])}
    idx.update(kw)
    return {"indexes": idx}


class TestWeekly(unittest.TestCase):
    END = date(2026, 10, 30)

    def test_recap_states_the_measured_week(self):
        now = et(2026, 10, 30, 17, 5)
        b = recap(week_input(), self.END, et(2026, 10, 30, 17), now)
        t = b["headline"]
        self.assertIn("The S&P 500 fell 2.0% to 98 this week, and the Nasdaq-100 fell 5.0% to 190.", t)
        self.assertIn("The Dow rose 1.0% to 303, and the Russell 2000 fell 1.0% to 396.", t)
        self.assertIn("3 up days out of 5", t)
        self.assertIn("best session on Monday (+1.0%) and its worst on Friday (-3.9%)", t)
        self.assertIn("near the bottom of that range", t)                     # low 97, high 104, close 98
        self.assertIn("biggest opening gap was Friday, -2.9%", t)             # 102 to 99
        self.assertIn("The VIX rose from 15.0 to 20.0.", t)
        self.assertLess(b["sentences"], 10)
        self.assertEqual(t.count(". ") + 1, b["sentences"])
        self.assertEqual([x["name"] for x in b["indexes"]], ["S&P 500", "Nasdaq-100", "Dow", "Russell 2000", "VIX"])

    def test_reasons_come_from_weights_timing_and_calendars(self):
        data = week_input()
        flat = {d: b["close"] for d, b in week_bars([100, 100, 100, 100, 100, 100]).items()}
        fri = "2026-10-30"
        closes = {f"S{i}": dict(flat) for i in range(110)}
        closes["AAA"] = dict(flat, **{fri: 80.0})                             # -20% on Friday, 10% of the index
        closes["BBB"] = dict(flat, **{fri: 90.0})                             # -10%, 5% of the index
        closes["CCC"] = dict(flat, **{fri: 110.0})                            # +10%, 1%
        weights = dict({f"S{i}": 0.5 for i in range(110)}, AAA=10.0, BBB=5.0, CCC=1.0)
        data.update(weights={"S&P 500": weights, "Nasdaq-100": weights}, closes=closes,
                    sectors={k: week_bars([100, 100, 100, 100, 100, c]) for k, c in (("Energy", 104), ("Tech", 92), ("Banks", 100), ("Health", 101))},
                    markets={"10-year yield": week_bars([4.0, 4, 4, 4, 4, 4.25]), "oil": week_bars([80, 80, 80, 80, 80, 84])},
                    earnings=[{"date": "2026-10-29", "symbol": "AAA", "time": "time-after-hours", "surprise": -6.0},
                              {"date": fri, "symbol": "CCC", "time": "time-pre-market", "surprise": 3.0},
                              {"date": "2026-10-28", "symbol": "ZZZ", "time": "time-pre-market", "surprise": 1.0}],
                    economy=[{"date": fri, "title": "CPI y/y", "actual": "3.1%", "consensus": "2.9%"}],
                    headlines=lambda d: [{"day": d.isoformat(), "title": "Stocks slide", "source": "Wire", "url": "https://x.example"}],
                    positioning={m: {"asof": "2026-10-27", "groups": [{"key": "lev_money", "rank": r}]} for m, r in (("NQ", 80), ("ES", 12))})
        b = recap(data, self.END, et(2026, 10, 30, 17), et(2026, 10, 30, 17, 5))
        t = b["headline"]
        self.assertIn("AAA (-20.0%) and BBB (-10.0%) accounted for about -2.50 points of the Nasdaq-100's -5.0% and -2.50 of the S&P 500's -2.0%", t)   # 10 x -20% + 5 x -10%
        self.assertIn("1 of 113 S&P 500 stocks rose", t)
        self.assertIn("By sector, Energy did best (+4.0%) and Tech did worst (-8.0%).", t)
        self.assertIn("AAA fell 20.0% on Friday after earnings that missed estimates by 6%", t)                  # after hours Thursday
        self.assertIn("CCC rose 10.0% on Friday after earnings that beat estimates by 3%", t)
        self.assertNotIn("ZZZ", t)
        self.assertIn("CPI y/y came in at 3.1% against 2.9% expected on Friday", t)
        self.assertIn("the 10-year yield went from 4.00% to 4.25%", t)
        two = dict(data, economy=[dict(data["economy"][0], title="CPI"), dict(data["economy"][0], title="CPI", actual="0.6%", consensus="0.5%")])
        self.assertIn("CPI came in at 3.1% against 2.9% expected and 0.6% against 0.5% expected on Friday.",
                      recap(two, self.END, et(2026, 10, 30, 17), et(2026, 10, 30, 17, 5))["headline"])      # one name, two figures
        self.assertIn("oil rose 5.0%", t)
        self.assertIn("; leveraged funds' net position was above 12% in ES and 80% in NQ of the past 3 years (CFTC, Oct 27).", t)
        self.assertLess(b["sentences"], 10)
        self.assertEqual([h["day"] for h in b["headlines"]], [fri, "2026-10-26"])                                # worst and best days
        self.assertEqual([x["title"] for x in b["sections"]], ["Price action", "What was behind it", "Backdrop"])
        self.assertEqual(" ".join(x["text"] for x in b["sections"]), t)                                          # nothing lost in the split

    def test_calendars_switched_off_here_read_unavailable(self):
        data = dict(week_input(), calendars_off="api.nasdaq.com is switched off on this computer (GEX_OFF_HOSTS)")
        t = recap(data, self.END, et(2026, 10, 30, 17), et(2026, 10, 30, 17, 5))["headline"]
        self.assertIn("Earnings and economic data are unavailable: api.nasdaq.com is switched off on this computer (GEX_OFF_HOSTS).", t)
        self.assertNotIn("unavailable", recap(week_input(), self.END, et(2026, 10, 30, 17), et(2026, 10, 30, 17, 5))["headline"])

    def test_two_tickers_of_one_company_count_once(self):
        data = week_input()
        flat = {d: b["close"] for d, b in week_bars([100, 100, 100, 100, 100, 100]).items()}
        fri = "2026-10-30"
        closes = dict({f"S{i}": dict(flat) for i in range(20)}, GOOGL=dict(flat, **{fri: 90.0}), GOOG=dict(flat, **{fri: 90.0}))
        weights = dict({f"S{i}": 1.0 for i in range(20)}, GOOGL=3.0, GOOG=3.0)
        data.update(weights={"S&P 500": weights, "Nasdaq-100": weights}, closes=closes,
                    earnings=[{"date": fri, "symbol": s, "time": "time-not-supplied", "surprise": -2.0} for s in ("GOOGL", "GOOG")])
        t = recap(data, self.END, et(2026, 10, 30, 17), et(2026, 10, 30, 17, 5))["headline"]
        self.assertIn("GOOGL (-10.0%)", t)
        self.assertIn("about -0.60 points", t)                                # 6 x -10%: both tickers' weight, one company
        self.assertNotIn("GOOG (", t)
        self.assertIn("GOOGL fell 10.0% on Friday around earnings that missed estimates by 2%", t)      # no report time: not "after"

    def test_waits_for_the_final_bar_and_survives_missing_extras(self):
        slot, now = et(2026, 10, 30, 17), et(2026, 10, 30, 17, 5)
        short = week_input()
        short["indexes"]["S&P 500"] = week_bars([100, 101, 102, 103, 102])      # Friday's bar not in yet
        self.assertIsNone(recap(short, self.END, slot, now))
        self.assertIsNone(recap(None, self.END, slot, now))
        b = recap({"indexes": {k: week_input()["indexes"][k] for k in ("S&P 500", "Nasdaq-100")}, "stocks": []}, self.END, slot, now)
        self.assertNotIn("VIX", b["headline"])
        self.assertLess(b["sentences"], 10)

    def test_due_on_the_weeks_last_trading_day_only(self):
        self.assertIsNone(sch.due("weekly", et(2026, 10, 30, 16, 59), lambda d: False))
        self.assertEqual(sch.next_slot("weekly", et(2026, 10, 28, 12), is_trading_day), et(2026, 10, 30, 17))
        self.assertEqual(sch.due("weekly", et(2026, 11, 1, 12), is_trading_day), (et(2026, 10, 30, 17), date(2026, 10, 30)))
        # Good Friday 2026: the week ends on Thursday
        self.assertEqual(sch.next_slot("weekly", et(2026, 3, 31, 12), is_trading_day), et(2026, 4, 2, 17))

    def test_component_writes_once_and_keeps_recaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def data(end):
                calls.append(end)
                return week_input()
            now = [et(2026, 11, 1, 12)]
            c = BriefingsComponent(lambda: {"markets": []}, is_trading_day, store_dir=tmp, clock=lambda: now[0], week_data=data)
            self.assertEqual(c.tick(), ["2026-10-30-weekly"])
            self.assertEqual(c.tick(), [])
            self.assertEqual(calls, [date(2026, 10, 30)])
            self.assertEqual(c.payload()["latest"]["weekly"]["kind"], "weekly")
            stored = c._load("2026-10-30-weekly")                                 # an older version's recap is rewritten once
            c._save("2026-10-30-weekly", dict(stored, version=1))
            c._week_try = None
            self.assertEqual(c.tick(), ["2026-10-30-weekly"])
            self.assertEqual(c._load("2026-10-30-weekly")["version"], stored["version"])
            for i in range(45):                                                  # older daily briefings are pruned, recaps are not
                c._save(f"2026-09-{i + 10:02d}-nyam", {"kind": "nyam"})
            self.assertTrue(c._path("2026-10-30-weekly").exists())

    def test_opening_the_page_never_waits_for_the_recap(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            c = BriefingsComponent(lambda: {"markets": []}, is_trading_day, store_dir=tmp, clock=lambda: et(2026, 11, 1, 12),
                                   week_data=lambda end: calls.append(end) or week_input())
            code, body = c.routes()["/api/briefings"]({})
            self.assertEqual((code, calls, body["latest"]["weekly"]), (200, [], None))     # the page loads at once
            self.assertEqual(c.tick(), ["2026-10-30-weekly"])                               # the background check writes it

    def test_retries_slowly_while_prices_are_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            now = [et(2026, 10, 30, 17, 5)]
            c = BriefingsComponent(lambda: {"markets": []}, is_trading_day, store_dir=tmp, clock=lambda: now[0], week_data=lambda end: calls.append(1) or {})
            c.tick(); c.tick()
            self.assertEqual(len(calls), 1)
            now[0] += timedelta(minutes=31)
            c.tick()
            self.assertEqual(len(calls), 2)


class TestSchedule(unittest.TestCase):
    def test_nyam(self):
        self.assertEqual(sch.due("nyam", et(2026, 10, 20, 9, 5), is_trading_day), (et(2026, 10, 20, 9), date(2026, 10, 20)))
        self.assertEqual(sch.due("nyam", et(2026, 10, 20, 15, 59), is_trading_day)[0], et(2026, 10, 20, 9))   # late catch-up
        self.assertIsNone(sch.due("nyam", et(2026, 10, 20, 16, 0), is_trading_day))                        # window closed
        self.assertIsNone(sch.due("nyam", et(2026, 10, 20, 8, 59), is_trading_day))
        self.assertIsNone(sch.due("nyam", et(2026, 10, 24, 10), is_trading_day))                           # Saturday
        self.assertEqual(sch.next_slot("nyam", et(2026, 10, 23, 10), is_trading_day), et(2026, 10, 26, 9))

    def test_nyam_window_ends_at_an_early_close(self):
        # defect 27 (1 Dec): the window ended at 16:00 even on the day after Thanksgiving, which closes at 13:00
        from gexsys import marketcal
        close = lambda d: datetime.combine(d, marketcal.rth_close(d), marketcal.NY)
        self.assertEqual(sch.due("nyam", et(2026, 11, 27, 12, 59), is_trading_day, close)[1], date(2026, 11, 27))
        self.assertIsNone(sch.due("nyam", et(2026, 11, 27, 13, 30), is_trading_day, close))         # after the close
        self.assertIsNotNone(sch.due("nyam", et(2026, 11, 27, 13, 30), is_trading_day))             # without it: 16:00
        self.assertIsNone(sch.due("nyam", et(2026, 10, 20, 16, 0), is_trading_day, close))          # a full day: 16:00

    def test_asia(self):
        self.assertEqual(sch.due("asia", et(2026, 10, 22, 19, 30), is_trading_day), (et(2026, 10, 22, 19), date(2026, 10, 23)))
        self.assertEqual(sch.due("asia", et(2026, 10, 23, 8, 59), is_trading_day)[1], date(2026, 10, 23))  # valid until 09:00
        self.assertIsNone(sch.due("asia", et(2026, 10, 23, 9, 0), is_trading_day))                         # NY AM takes over
        self.assertIsNone(sch.due("asia", et(2026, 10, 23, 20), is_trading_day))                            # Friday: no Saturday session
        self.assertEqual(sch.due("asia", et(2026, 10, 25, 19, 1), is_trading_day)[1], date(2026, 10, 26))   # Sunday night -> Monday
        self.assertIsNone(sch.due("asia", et(2026, 11, 25, 19, 30), is_trading_day))                        # before Thanksgiving
        self.assertEqual(sch.due("asia", et(2026, 11, 26, 19, 30), is_trading_day)[1], date(2026, 11, 27))


class TestCompose(unittest.TestCase):
    def test_nyam(self):
        slot = et(2026, 10, 20, 9)
        b = compose("nyam", ctx(slot + timedelta(minutes=1)), slot, date(2026, 10, 20))
        m = b["markets"][0]                                  # the five-block brief: tests/test_morning_brief.py
        self.assertEqual(b["version"], 2)
        self.assertEqual(m["regime_line"], "NQ 29,100.00 is in negative gamma, 2.2σ below zero gamma 30,000.00.")
        self.assertIn("28,650.00 to 29,450.00", m["range"]["text"])
        self.assertEqual([e["title"] for e in b["calendar"][0]["items"]], ["CPI m/m"])          # USD, high/med, today only
        self.assertIn("CPI m/m 8:30 AM", b["headline"])
        self.assertFalse(b["late"])

    def test_asia_is_the_same_brief_for_the_next_session(self):
        slot = et(2026, 10, 20, 19)
        c = ctx(slot, zg=30000.0)
        c["markets"][0]["prev"] = {"day": "2026-10-20", "zero_gamma": 29900.0, "call_wall": 29800.0, "put_wall": 28980.0,
                                   "regime": "POSITIVE", "em": 400.0}
        b = compose("asia", c, slot, date(2026, 10, 21))
        m = b["markets"][0]
        self.assertEqual((b["kind"], b["version"], b["session"]), ("asia", 2, "2026-10-21"))
        self.assertEqual(m["changes"], {"since": "Tue Oct 20", "items": ["Regime: positive gamma → negative gamma.",
                                                                         "Zero gamma 29,900.00 → 30,000.00 (+100.00).",
                                                                         "Unchanged: call wall, put wall and the expected move."]})
        self.assertIn("Expected range next session 28,650.00 to 29,450.00", m["range"]["text"])
        overnight, us = b["calendar"]
        self.assertEqual([e["title"] for e in overnight["items"]], ["BOJ Policy Rate"])
        self.assertEqual([e["title"] for e in us["items"]], ["Retail Sales"])


class TestComponent(unittest.TestCase):
    def test_writes_once_waits_for_levels_and_notifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [et(2026, 10, 20, 9, 1)]
            data = {"ctx": {"now": now[0].isoformat(), "markets": [], "events": [], "posts": []}}
            toasts = []
            c = BriefingsComponent(context=lambda: data["ctx"], is_trading_day=is_trading_day,
                                   notify=lambda t, b: toasts.append(t), store_dir=tmp, clock=lambda: now[0])
            self.assertEqual(c.tick(), [])                                  # no GEX levels yet: wait
            data["ctx"] = ctx(now[0])
            self.assertEqual(c.tick(), ["2026-10-20-nyam"])
            self.assertEqual(c.tick(), [])                                  # written once
            self.assertEqual(toasts, ["GEX PRO NY AM briefing"])
            now[0] = et(2026, 10, 20, 19, 2)
            data["ctx"] = ctx(now[0], zg=30050.0)
            self.assertEqual(c.tick(), ["2026-10-20-asia"])
            p = c.payload()
            self.assertEqual([h["kind"] for h in p["history"]], ["asia", "nyam"])   # newest first
            self.assertEqual((p["latest"]["asia"]["version"], p["latest"]["asia"]["session"]), (2, "2026-10-21"))
            self.assertEqual(p["next"]["nyam"], et(2026, 10, 21, 9).isoformat())
            status, body = c.routes()["/api/briefings"]({})
            self.assertEqual((status, body["latest"]["nyam"]["session"]), (200, "2026-10-20"))

    def test_no_zero_gamma_does_not_hold_a_brief(self):
        # 22 Nov 2026: the backup found no crossing in NQ or ES, and the Asia brief waited for hours
        import json
        with tempfile.TemporaryDirectory() as tmp:
            now = et(2026, 10, 20, 9, 1)
            c = BriefingsComponent(context=lambda: ctx(now, zg=None), is_trading_day=is_trading_day, store_dir=tmp, clock=lambda: now)
            self.assertEqual(c.tick(), ["2026-10-20-nyam"])
            self.assertIn("with no zero-gamma crossing near price", json.dumps(c.payload()["latest"]["nyam"]))      # said, not left out

    def test_mirror_fills_gaps_and_never_overwrites(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            now = [et(2026, 10, 20, 9, 1)]
            c = BriefingsComponent(context=lambda: ctx(now[0]), is_trading_day=is_trading_day, store_dir=tmp, clock=lambda: now[0])
            c.tick()                                                         # writes 2026-10-20-nyam here
            mine = c._load("2026-10-20-nyam")
            remote = {"by_id": {
                "2026-10-20-nyam": dict(mine, headline="someone else's"),
                "2026-10-19-asia": dict(mine, kind="asia", slot=et(2026, 10, 19, 19).isoformat(), headline="from the site"),
                "2026-10-18-asia": {"kind": "asia", "slot": et(2026, 10, 17, 19).isoformat()},   # id and slot disagree: skipped
                "junk": "x"}}
            got = c.mirror("https://example.test/b.json", fetch=lambda u: json.dumps(remote).encode())
            self.assertEqual(got, ["2026-10-19-asia"])
            self.assertEqual(c._load("2026-10-20-nyam")["headline"], mine["headline"])   # the local one wins
            self.assertEqual(c.mirror("x", fetch=lambda u: (_ for _ in ()).throw(OSError("offline"))), [])

    def test_catch_up_is_marked_late(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = et(2026, 10, 20, 13, 0)
            c = BriefingsComponent(context=lambda: ctx(now), is_trading_day=is_trading_day, store_dir=tmp, clock=lambda: now)
            c.tick()
            self.assertTrue(c.payload()["latest"]["nyam"]["late"])

    def test_after_the_open_a_late_brief_is_rebuilt_from_what_was_saved_before_it_and_never_graded(self):
        # upgrade plan 3.4: this PC slept through 9:00 AM; at 1:00 PM it reads the 9:20 AM cloud capture, not live data
        with tempfile.TemporaryDirectory() as tmp:
            now, sealed = et(2026, 10, 20, 13, 0), et(2026, 10, 20, 9, 20)
            pre = dict(ctx(sealed), now=now.astimezone(timezone.utc).isoformat())
            pre["markets"][0]["capture"] = "cloud"
            live = lambda: (_ for _ in ()).throw(AssertionError("a brief rebuilt after the open never reads live data"))
            c = BriefingsComponent(context=live, is_trading_day=is_trading_day, store_dir=tmp, clock=lambda: now,
                                   before_open=lambda d: pre, record=lambda: [{"session": "2026-10-20", "market": "NQ",
                                   "plan": {}, "outcome": {"high": 29500.0, "low": 28700.0, "close": 29000.0}}])
            c.tick()
            b = c.payload()["latest"]["nyam"]
            self.assertEqual(b["markets"][0]["asof"], sealed.isoformat())
            self.assertEqual(b["rebuilt"]["text"], "Rebuilt at 1:00 PM ET, after the open: this brief was not written "
                             "before the open, so it is built from the calculations saved before it (NQ 9:20 AM ET (the "
                             "cloud capture)), never from live data, and it is not graded.")
            self.assertEqual(c.grade_due(), [])                      # its session has an outcome: still never graded

    def test_a_close_the_main_record_corrected_still_regrades_an_older_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = et(2026, 10, 20, 9, 0)
            c = BriefingsComponent(context=lambda: ctx(now), is_trading_day=is_trading_day, store_dir=tmp, clock=lambda: now)
            c.tick()
            o = {"high": 29500.0, "low": 28700.0, "close": 29000.0}
            c.record = lambda: [{"session": "2026-10-20", "market": "NQ", "plan": {}, "outcome": o}]
            c.grade_due()
            first = c._current_grades()
            fixed = dict(o, close=29450.0)
            c.record = lambda: []                                    # the lead record has no such session
            c.corrections = lambda: [{"session": "2026-10-20", "market": "NQ", "correction": {"close": "official"}, "outcome": fixed}]
            again = c._current_grades()
            self.assertTrue(first and all(not g.get("corrected") for g in first))
            sc = c.payload()["score"]                                # the span the score covers, with its as-of session
            self.assertEqual((sc["briefs"], sc["first"], sc["newest"]), (1, "2026-10-20", "2026-10-20"))
            self.assertTrue(again and all(g.get("corrected") for g in again))

    def test_after_the_open_with_nothing_saved_before_it_no_brief_and_data_health_says_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = et(2026, 10, 20, 13, 0)
            pre = {"now": now.astimezone(timezone.utc).isoformat(), "markets": [], "events": [], "posts": []}
            live = lambda: (_ for _ in ()).throw(AssertionError("never live data after the open"))
            c = BriefingsComponent(context=live, is_trading_day=is_trading_day, store_dir=tmp, clock=lambda: now,
                                   before_open=lambda d: pre)
            c.tick()
            self.assertIsNone(c.payload()["latest"]["nyam"])
            self.assertIn("NY AM briefing for Tue 9:00 AM ET (no calculation was saved before the open, and this brief "
                          "never uses live data)", c.sources()[0]["error"])


if __name__ == "__main__":
    unittest.main()
