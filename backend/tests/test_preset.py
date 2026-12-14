"""FRVP PE final preset: EMA-gap band, stop floor, weakest-first ranking (backtest + live), preset endpoint."""
from datetime import timedelta

from app import backtest
from app.config import PRESETS, Charges, StrategyConfig
from app.feeds import Tick, sim_universe
from app.risk import ret5_before
from app.store import Store
from app.strategy import DaySetup
from tests.helpers import D0, bars, dip_and_reclaim
from tests.test_api import client, login
from tests.test_backtest import load
from tests.test_engine import make

SHORT_PATH = [(2000 - (o - 1000) * 2, 2000 - (l - 1000) * 2, 2000 - (h - 1000) * 2, 2000 - (c - 1000) * 2, v)
              for o, h, l, c, v in dip_and_reclaim()]


def cfg(**kw):
    base = dict(direction="short", entry_start="09:15", entry_end="13:30", min_stop_pct=0.0, max_stop_pct=50.0)
    base.update(kw)
    return StrategyConfig().updated(base)


def first(c, seed=None):
    su = DaySetup("Y", c, ema_seed=seed)
    return [s for b in bars(SHORT_PATH) for s in su.on_bar(b)][0]


def test_preset_is_valid_and_never_touches_mode():
    p = PRESETS["frvp_pe_final"]["changes"]
    c = StrategyConfig().updated(p)
    assert c.direction == "short" and c.stop_floor_pct == 0.3 and c.short_ema_gap_max_pct == 1.5
    assert c.risk_per_trade == 500 and c.max_open_positions == 3 and c.max_daily_loss == 2500
    assert not c.short_stop_on_close and c.target_r == 0 and c.rank_weak_first
    assert not {"mode", "exec_mode", "auto", "live"} & set(p)


def test_gap_band_validation():
    StrategyConfig().updated({"short_ema_gap_pct": 0.75, "short_ema_gap_max_pct": 1.5})
    for bad in ({"short_ema_gap_pct": 0.75, "short_ema_gap_max_pct": 0.5}, {"stop_floor_pct": -1}):
        try:
            StrategyConfig().updated(bad)
            assert False, bad
        except ValueError:
            pass


def test_short_ema_gap_max_rejects_overextended_break():
    s = first(cfg(short_ema_gap_pct=0.75), seed=1900.0)
    gap = s.details["ema_gap_pct"]
    assert s.accepted and gap > 0.75
    assert first(cfg(short_ema_gap_pct=0.75, short_ema_gap_max_pct=gap + 0.5), seed=1900.0).accepted
    r = first(cfg(short_ema_gap_pct=0.5, short_ema_gap_max_pct=gap - 0.1), seed=1900.0)
    assert not r.accepted and ">" in r.reason


def test_stop_floor_sets_minimum_initial_distance_only():
    s0 = first(cfg())
    assert s0.stop == 2050.0                                   # day high
    same = first(cfg(stop_floor_pct=max(s0.stop_pct - 0.5, 0.1)))
    assert same.stop == s0.stop                                # day high already further away
    wide = first(cfg(stop_floor_pct=s0.stop_pct + 1.0))
    assert abs(wide.stop - s0.entry * (1 + (s0.stop_pct + 1.0) / 100)) <= 0.05
    assert wide.stop > s0.stop


def test_ret5_uses_only_closes_before_the_day():
    daily = [(f"2026-11-{d:02d}", 100.0 + d) for d in range(20, 28)] + [("2026-12-02", 1.0)]
    assert abs(ret5_before(daily, "2026-12-02") - (127 / 122 - 1)) < 1e-12
    assert ret5_before(daily[:4], "2026-12-02") is None


def _daily(store, sym, ret):
    days = [(D0 - timedelta(days=6 - i)).date().isoformat() for i in range(6)]
    store.save_daily(sym, [(d, 100.0 * (1 + ret * i / 5)) for i, d in enumerate(days)])


def test_backtest_ranks_same_candle_signals_weakest_first():
    st = Store(":memory:")
    u = sim_universe()
    for s, o, r in (("SIMA", 500.0, 0.03), ("SIMB", 750.0, -0.04), ("SIMC", 1000.0, 0.01)):
        load(st, s, (0,), o=o)
        _daily(st, s, r)
    base = dict(direction="long", entry_start="09:15", entry_end="13:30", min_stop_pct=0.0, max_stop_pct=50.0,
                max_open_positions=1, universe="custom", custom_symbols="SIMA,SIMB,SIMC")
    res = backtest.run(st, u, StrategyConfig().updated(base), Charges(), "2026-12-02", "2026-12-02", 5)
    assert [t["sym"] for t in res["trades"] if t["taken"]] == ["SIMA"]          # off: alphabetical
    res = backtest.run(st, u, StrategyConfig().updated({**base, "rank_weak_first": True}), Charges(),
                       "2026-12-02", "2026-12-02", 5)
    assert [t["sym"] for t in res["trades"] if t["taken"]] == ["SIMB"]          # weakest 5-day return


def test_live_auto_enters_weakest_same_candle_signal_first(tmp_path):
    e, clock = make(tmp_path, custom_symbols="SIMA,SIMB", max_open_positions=1, rank_weak_first=True)
    _daily(e.store, "SIMA", 0.03)
    _daily(e.store, "SIMB", -0.04)
    e.set_auto(True)
    ta, tb = e.universe.stocks["SIMA"].token, e.universe.stocks["SIMB"].token
    cum = 0
    for i, (bo, bh, bl, bc, bv) in enumerate(dip_and_reclaim(500.0)):
        for j, px in enumerate((bo, bh, bl, bc, bc)):
            t = D0 + timedelta(minutes=5 * i + j, seconds=1)
            clock.t = t
            cum += bv / 5
            e.on_ticks([Tick(ta, t, px, cum, px - 0.05, px + 0.05), Tick(tb, t, px, cum, px - 0.05, px + 0.05)])
            e.housekeeping()
    for _ in range(3):
        clock.t += timedelta(seconds=10)
        e.housekeeping()
    pos = e.store.open_positions()
    assert [p["sym"] for p in pos] == ["SIMB"]
    assert not e.auto_q


def test_preset_endpoint_paper_only(tmp_path):
    c, e = client(tmp_path)
    login(c)
    g = c.get("/api/config").json()
    assert "frvp_pe_final" in g["presets"]
    assert c.post("/api/config/preset", json={"name": "nope"}).status_code == 404
    r = c.post("/api/config/preset", json={"name": "frvp_pe_final"})
    assert r.status_code == 200 and r.json()["config"]["risk_per_trade"] == 500
    assert e.mode == "paper" and e.cfg.stop_floor_pct == 0.3
    e.store.set("exec_mode", "live")
    assert c.post("/api/config/preset", json={"name": "frvp_pe_final"}).status_code == 409
