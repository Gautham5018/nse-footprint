from datetime import timedelta

from app import costs
from app.engine import Engine
from app.risk import Risk
from app.store import Store
from app.strategies import Signal
from tests.helpers import D0, NIFTY, STOCK, Clock, settings, tick


def test_nifty_round_trip_charges_after_stt_hike(tmp_path):
    c = settings(tmp_path).risk
    rt = costs.round_trip("FUT", 26000, 26000, 65, c)
    assert 950 < rt < 1100                       # ~₹1,000 per lot: STT 0.05% of ₹16.9L alone is ₹845
    assert 14 < costs.per_unit("FUT", 26000, 65, c) < 17   # ≈ 15 NIFTY points per round trip


def test_cost_gate_rejects_tiny_stops(tmp_path):
    r = Risk(settings(tmp_path, min_r_to_cost=3.0, risk_per_trade=5000.0).risk)
    d = r.size(NIFTY, 24200, 24170)              # 30-pt stop vs ~14-pt cost -> rejected
    assert not d.ok and "COSTS" in d.reason
    d = r.size(NIFTY, 24200, 24150)              # 50-pt stop >= 3 × cost -> allowed
    assert d.ok and d.lots == 1
    d = r.size(STOCK, 1000, 997)                 # equity cost ≈ ₹0.36/share; ₹3 stop passes
    assert d.ok


def _engine(tmp_path, **risk):
    clock = Clock(D0 + timedelta(minutes=30))
    e = Engine(settings(tmp_path, **risk), Store(str(tmp_path / "t.db")), clock=clock)
    e.set_instruments([NIFTY, STOCK])
    return e, clock


def _feed(e, clock, px, vol):
    clock.t += timedelta(seconds=1)
    e.on_ticks([tick(clock.t, px, vol)])


def test_single_lot_books_full_t1_net_of_charges(tmp_path):
    e, clock = _engine(tmp_path, risk_per_trade=2000.0)
    _feed(e, clock, 24200.0, 1000)
    sid = e.store.add_signal("NIFTY FUT", 3, Signal("ABSORPTION", "LONG", 24200, 24170, 24245, 24290, "t", "x"), "PENDING")
    assert e.take_signal(sid)[0]
    p = e.store.open_positions()[0]
    assert p["lots"] == 1
    _feed(e, clock, 24246.0, 1100)
    p = e.store.position(p["id"])
    assert p["status"] == "CLOSED" and p["exit_reason"] == "T1"
    gross = (p["exit_px"] - p["entry"]) * 65
    assert 900 < gross - p["pnl"] < 1100         # charges deducted


def test_single_lot_breakeven_mode_still_available(tmp_path):
    e, clock = _engine(tmp_path, risk_per_trade=2000.0, single_lot_t1="BREAKEVEN")
    _feed(e, clock, 24200.0, 1000)
    sid = e.store.add_signal("NIFTY FUT", 3, Signal("ABSORPTION", "LONG", 24200, 24170, 24245, 24290, "t", "x"), "PENDING")
    e.take_signal(sid)
    _feed(e, clock, 24246.0, 1100)
    p = e.store.positions()[0]
    assert p["status"] == "OPEN" and p["t1_done"] == 1 and p["stop"] == p["entry"]
