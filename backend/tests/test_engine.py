from datetime import timedelta

from app.engine import Engine
from app.feeds import Tick, sim_universe
from app.store import Store
from tests.helpers import D0, dip_and_reclaim, settings


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def make(tmp_path, **cfg):
    clock = Clock(D0)
    e = Engine(settings(tmp_path), Store(str(tmp_path / "e.db")), clock=clock)
    base = dict(direction="long", entry_start="09:15", entry_end="13:30", min_stop_pct=0.0, max_stop_pct=50.0,
                universe="custom", custom_symbols="SIMA")
    base.update(cfg)
    e.update_config(base)
    e.set_universe(sim_universe())
    return e, clock


def play(e, clock, token, path, o=500.0):
    """Turn 5-minute candles into 1-minute ticks (o, h, l, c, c) with cumulative volume."""
    cum = 0
    for i, (bo, bh, bl, bc, bv) in enumerate(path):
        for j, px in enumerate((bo, bh, bl, bc, bc)):
            t = D0 + timedelta(minutes=5 * i + j, seconds=1)
            clock.t = t
            cum += bv / 5
            e.on_ticks([Tick(token, t, px, cum, px - 0.05, px + 0.05)])
            e.housekeeping()
    clock.t = clock.t + timedelta(minutes=1, seconds=10)
    e.housekeeping()


def test_paper_equity_trade_signal_entry_and_stop(tmp_path):
    e, clock = make(tmp_path)
    e.set_auto(True)
    st = e.universe.stocks["SIMA"]
    play(e, clock, st.token, dip_and_reclaim(500.0))
    sigs = e.store.signals()
    assert sigs and sigs[0]["side"] == "LONG" and sigs[0]["status"].startswith("TAKEN")
    pos = e.store.open_positions()
    assert len(pos) == 1 and pos[0]["instrument"] == "EQ" and pos[0]["mode"] == "paper" and pos[0]["qty"] > 0
    stop = pos[0]["stop"]
    clock.t += timedelta(minutes=1)
    e.on_ticks([Tick(st.token, clock.t, stop - 1, 10**9, stop - 1.05, stop - 0.95)])
    p = e.store.position(pos[0]["id"])
    assert p["status"] == "CLOSED" and p["exit_reason"] == "STOP" and p["pnl"] < 0 and p["charges"] > 0


def test_manual_mode_needs_take_and_option_leg(tmp_path):
    e, clock = make(tmp_path, instrument="OPT", margin_per_trade=50000)
    st = e.universe.stocks["SIMA"]
    # quotes for every SIMA call so the ATM one is priced
    for o in st.options:
        e.quotes[o.token] = (9.9, 10.0, 10.0)
    play(e, clock, st.token, dip_and_reclaim(500.0)[:10])
    s = e.store.signals()[0]
    assert s["status"] == "PENDING" and not e.store.open_positions()
    ok, msg = e.take_signal(s["id"])
    assert ok, msg
    p = e.store.open_positions()[0]
    assert p["instrument"] == "OPT" and p["tradingsymbol"].endswith("CE") and p["entry_px"] == 10.0
    assert p["qty"] == p["lots"] * p["lot_size"] and p["margin"] <= 50000
    e.quotes[p["token"]] = (12.0, 12.1, 12.0)
    ok, _ = e.exit_position(p["id"])
    p = e.store.position(p["id"])
    assert ok and p["status"] == "CLOSED" and p["gross"] == round(2.0 * p["qty"], 2)


def test_kill_switch_and_live_requires_session(tmp_path):
    e, clock = make(tmp_path)
    ok, msg = e.set_mode("live")
    assert not ok and "Kite" in msg
    e.kill()
    assert e.killed and e.mode == "paper" and e.store.get("auto") is False
    ok, msg = e.set_mode("live")
    assert not ok


def test_config_change_rebuilds_without_trading(tmp_path):
    e, clock = make(tmp_path, direction="short")
    e.set_auto(True)
    st = e.universe.stocks["SIMA"]
    play(e, clock, st.token, dip_and_reclaim(500.0))
    assert not e.store.signals()
    e.update_config({"direction": "long"})
    assert e.setups["SIMA"].signals and not e.store.open_positions()      # replayed, shown, not traded


def test_short_close_stop_ignores_wick_and_exits_on_close(tmp_path):
    e, clock = make(tmp_path, direction="short", short_ema_gap_pct=0.0)
    e.set_auto(True)
    st = e.universe.stocks["SIMA"]
    path = [(1000 - o, 1000 - l, 1000 - h, 1000 - c, v) for o, h, l, c, v in dip_and_reclaim(500.0)[:10]]
    play(e, clock, st.token, path)
    p = e.store.open_positions()[0]
    assert p["side"] == "SHORT"
    stop = p["stop"]
    t = clock.t + timedelta(seconds=30)
    clock.t = t
    e.on_ticks([Tick(st.token, t, stop + 1, 10**9, stop + 0.95, stop + 1.05)])   # wick through the stop
    assert e.store.position(p["id"])["status"] == "OPEN"
    for k in range(1, 6):                                                         # candle closes above the stop
        clock.t = t + timedelta(minutes=k)
        e.on_ticks([Tick(st.token, clock.t, stop + 2, 10**9 + k, stop + 1.95, stop + 2.05)])
        e.housekeeping()
    clock.t += timedelta(minutes=2)
    e.housekeeping()
    q = e.store.position(p["id"])
    assert q["status"] == "CLOSED" and q["exit_reason"] == "STOP_CLOSE"
