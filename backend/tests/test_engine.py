from datetime import datetime, timedelta

from app.config import IST
from app.engine import Engine
from app.risk import Risk
from app.store import Store
from app.strategies import Signal
from tests.helpers import D0, NIFTY, STOCK, Clock, settings, tick


def mk(tmp_path, **risk):
    s = settings(tmp_path, **risk)
    clock = Clock(D0 + timedelta(minutes=30))
    e = Engine(s, Store(str(tmp_path / "t.db")), clock=clock)
    e.set_instruments([NIFTY, STOCK])
    return e, clock


def feed(e, clock, px, vol, token=1):
    clock.t = clock.t + timedelta(seconds=1)
    e.on_ticks([tick(clock.t, px, vol, token=token)])


def test_risk_sizing_never_forces_a_lot(tmp_path):
    r = Risk(settings(tmp_path, risk_per_trade=2000.0).risk)
    d = r.size(NIFTY, 24200, 24170)              # 30 pts × 65 = 1950 <= 2000
    assert d.ok and d.lots == 1 and d.units == 65
    d = r.size(NIFTY, 24200, 24160)              # 40 pts × 65 = 2600 > 2000
    assert not d.ok and "BELOW_ONE_LOT" in d.reason
    d = r.size(STOCK, 1000, 990)                  # 2000 / 10 = 200 shares, cap 74000*5/1000 = 370
    assert d.ok and d.units == 200


def test_paper_lifecycle_t1_breakeven_then_t2(tmp_path):
    e, clock = mk(tmp_path, risk_per_trade=4000.0)
    feed(e, clock, 24200.0, 1000)
    sid = e.store.add_signal("NIFTY FUT", 3, Signal("ABSORPTION", "LONG", 24200, 24170, 24245, 24290, "t", "x"), "PENDING")
    ok, msg = e.take_signal(sid)
    assert ok, msg
    p = e.store.open_positions()[0]
    assert p["mode"] == "paper" and p["lots"] == 2 and round(p["entry"], 2) == 24200.2   # ask + 1 tick slippage
    feed(e, clock, 24246.0, 1100)                 # T1: half off, stop -> breakeven
    p = e.store.position(p["id"])
    assert p["t1_done"] == 1 and p["open_units"] == 65 and p["stop"] == p["entry"]
    feed(e, clock, 24291.0, 1200)                 # T2: rest off
    p = e.store.position(p["id"])
    assert p["status"] == "CLOSED" and p["exit_reason"] == "T2" and p["pnl"] > 0


def test_paper_stop(tmp_path):
    e, clock = mk(tmp_path)
    feed(e, clock, 24200.0, 1000)
    sid = e.store.add_signal("NIFTY FUT", 3, Signal("ABSORPTION", "LONG", 24200, 24170, 24245, 24290, "t", "x"), "PENDING")
    assert e.take_signal(sid)[0]
    feed(e, clock, 24169.0, 1100)
    p = e.store.positions()[0]
    assert p["status"] == "CLOSED" and p["exit_reason"] == "STOP" and p["pnl"] < 0


def test_signal_moved_away_is_not_taken(tmp_path):
    e, clock = mk(tmp_path)
    feed(e, clock, 24250.0, 1000)                 # already past T1
    sid = e.store.add_signal("NIFTY FUT", 3, Signal("ABSORPTION", "LONG", 24200, 24170, 24245, 24290, "t", "x"), "PENDING")
    ok, _ = e.take_signal(sid)
    assert not ok and e.store.signal(sid)["status"] == "MOVED_AWAY"


def test_live_mode_blocked_without_kite_session(tmp_path):
    e, _ = mk(tmp_path)
    ok, msg = e.set_mode("live")
    assert not ok and "Kite" in msg and e.mode == "paper"


def test_kill_switch_flattens_and_blocks(tmp_path):
    e, clock = mk(tmp_path)
    feed(e, clock, 24200.0, 1000)
    sid = e.store.add_signal("NIFTY FUT", 3, Signal("ABSORPTION", "LONG", 24200, 24170, 24245, 24290, "t", "x"), "PENDING")
    e.take_signal(sid)
    e.set_auto(True)
    assert e.kill() == 1
    assert not e.store.open_positions() and e.mode == "paper" and not e.auto and e.killed
    ok, msg = e.manual_order("NIFTY FUT", "LONG", 4)
    assert not ok and "KILL_SWITCH" in msg


def test_entry_window_and_daily_limits(tmp_path):
    e, clock = mk(tmp_path, max_trades_per_day=1)
    clock.t = D0 + timedelta(minutes=2)          # 09:17 < 09:20
    feed(e, clock, 24200.0, 1000)
    assert e.manual_order("NIFTY FUT", "LONG", 4) == (False, "OUTSIDE_ENTRY_WINDOW")
    clock.t = D0 + timedelta(minutes=30)
    feed(e, clock, 24200.0, 1100)
    assert e.manual_order("NIFTY FUT", "LONG", 4)[0]
    feed(e, clock, 24179.0, 1200)                 # stopped out
    assert e.manual_order("NIFTY FUT", "LONG", 4) == (False, "MAX_TRADES_PER_DAY")


def test_auto_mode_trades_signal_on_bar_close(tmp_path):
    e, clock = mk(tmp_path)
    e.set_auto(True)
    from app.strategies import SETUPS
    fired = Signal("STACKED_IMBALANCE", "LONG", 24200, 24180, 24230, 24260, "t", "unit-test signal")
    SETUPS["STACKED_IMBALANCE"], orig = (lambda bars, cfg: fired), SETUPS["STACKED_IMBALANCE"]
    try:
        feed(e, clock, 24200.0, 1000)
        feed(e, clock, 24200.2, 1050)
        clock.t = clock.t + timedelta(minutes=3)
        feed(e, clock, 24200.4, 1100)              # first trade of the next bar closes the previous one
    finally:
        SETUPS["STACKED_IMBALANCE"] = orig
    pos = e.store.positions()
    assert pos and pos[0]["setup"] == "STACKED_IMBALANCE" and pos[0]["status"] == "OPEN"


def test_bars_survive_restart(tmp_path):
    e, clock = mk(tmp_path)
    feed(e, clock, 24200.0, 1000)
    feed(e, clock, 24201.0, 1100)
    clock.t = clock.t + timedelta(minutes=3)
    feed(e, clock, 24202.0, 1200)
    e2 = Engine(e.s, e.store, clock=clock)
    e2.set_instruments([NIFTY, STOCK])
    assert e2.by_name["NIFTY FUT"].builders[3].closed_bars()


def test_square_off(tmp_path):
    e, clock = mk(tmp_path)
    feed(e, clock, 24200.0, 1000)
    e.manual_order("NIFTY FUT", "LONG", 4)
    clock.t = datetime(2026, 12, 2, 15, 15, 1, tzinfo=IST)
    e.housekeeping()
    assert e.store.positions()[0]["exit_reason"] == "SQUARE_OFF"


def test_preopen_volume_is_not_booked_as_a_trade(tmp_path):
    e, clock = mk(tmp_path)
    e.on_ticks([tick(D0 - timedelta(minutes=10), 24150.0, 0)])
    e.on_ticks([tick(D0 - timedelta(minutes=7), 24180.0, 250_000)])     # pre-open auction volume
    e.on_ticks([tick(D0 + timedelta(seconds=2), 24182.0, 250_100)])
    b = e.by_name["NIFTY FUT"].builders[3].live
    assert b.volume == 100 and b.open == 24182.0


def test_kite_naive_timestamp_is_local_clock_converted_to_ist(monkeypatch):
    import os, time
    from datetime import datetime as dt
    from app.feeds import parse_kite
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        t = parse_kite({"instrument_token": 1, "last_price": 100.0, "volume_traded": 5,
                        "exchange_timestamp": dt(2026, 12, 2, 5, 5, 45)})        # what kiteconnect yields in a UTC container
        assert (t.ts.hour, t.ts.minute) == (10, 35) and t.ts.utcoffset() == timedelta(hours=5, minutes=30)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_old_mislabelled_records_are_repaired():
    from app.backtest import fix_ts
    bad = datetime(2026, 12, 2, 5, 5, 45, tzinfo=IST)
    assert fix_ts(bad) == datetime(2026, 12, 2, 10, 35, 45, tzinfo=IST)
    good = datetime(2026, 12, 2, 10, 35, 45, tzinfo=IST)
    assert fix_ts(good) == good


def test_warmup_rebuilds_bars_without_signals_or_orders(tmp_path):
    e, clock = mk(tmp_path)
    e.set_auto(True)
    from app.strategies import SETUPS
    fired = Signal("STACKED_IMBALANCE", "LONG", 24200, 24180, 24230, 24260, "t", "unit-test signal")
    SETUPS["STACKED_IMBALANCE"], orig = (lambda bars, cfg: fired), SETUPS["STACKED_IMBALANCE"]
    try:
        ticks = [tick(D0 + timedelta(seconds=20 * k), 24200.0 + (k % 3), 1000 + 10 * k) for k in range(60)]   # 20 minutes
        n = e.warmup(iter(ticks))
    finally:
        SETUPS["STACKED_IMBALANCE"] = orig
    assert n == 60
    assert len(e.by_name["NIFTY FUT"].builders[3].closed_bars()) >= 5
    assert e.store.signals() == [] and e.store.positions() == []
    assert not e.warming and e.clock is clock
