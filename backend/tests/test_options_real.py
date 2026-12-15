"""Option premium trail, premium cap, illiquid-contract skip, real-Kite option pricing in backtests."""
from datetime import date, timedelta

from app import backtest
from app.backtest import Trade
from app.config import PRESETS, Charges, StrategyConfig
from app.feeds import Tick
from app.instruments import Opt, Stock, Universe
from app.optreal import MAX_EXPIRY_DAYS, price_trades, simulate
from app.risk import opt_lots, opt_trail_floor
from app.store import Store
from tests.helpers import dip_and_reclaim
from tests.test_engine import make, play

CFG = StrategyConfig().updated({"opt_trail_act_pct": 20.0, "opt_trail_keep_pct": 60.0, "opt_hard_stop_pct": 40.0})


def rows(day, start="09:35", prices=()):
    """prices: list of (o, h, l, c) one per minute from `start`."""
    h, m = int(start[:2]), int(start[3:])
    out = []
    for k, (o, hi, lo, c) in enumerate(prices):
        mm = m + k
        out.append((f"{day}T{h + mm // 60:02d}:{mm % 60:02d}:00", o, hi, lo, c, 100))
    return out


def test_trail_floor_and_premium_cap():
    assert opt_trail_floor(CFG, 100, 119) is None                  # not armed below +20%
    assert opt_trail_floor(CFG, 100, 130) == 118                    # keep 60% of the 30 gain
    assert opt_trail_floor(StrategyConfig(), 100, 200) is None       # off by default
    c = StrategyConfig().updated({"opt_sizing": "lots", "opt_lots": 2, "opt_max_premium": 33000})
    assert opt_lots(c, 20.0, 1000, 0.5, 0) == 1                     # 2 lots = 40k > cap → 1
    assert opt_lots(c, 40.0, 1000, 0.5, 0) == 0                     # 1 lot = 40k > cap → skip, never forced up


def test_simulate_trail_safety_and_underlying_exit():
    d = "2026-12-10"
    up_then_fade = rows(d, prices=[(100, 101, 99, 100), (100, 131, 100, 130), (130, 130, 125, 126), (126, 126, 117, 117)])
    s = simulate(up_then_fade, "09:35", "15:15", CFG)
    assert s["why"] == "OPT_TRAIL" and abs(s["X"] - 118.6) < 1e-9 and s["exit_at"] == "09:38"   # peak = high 131
    crash = rows(d, prices=[(100, 100, 95, 96), (96, 96, 50, 55)])
    s = simulate(crash, "09:35", "15:15", CFG)
    assert s["why"] == "SAFETY_STOP" and s["X"] == 60
    flat = rows(d, prices=[(100, 101, 99, 100)] * 10)
    s = simulate(flat, "09:35", "09:40", CFG)
    assert s["why"] == "UNDERLYING" and s["exit_at"] == "09:40"
    assert simulate(rows(d, start="09:40", prices=[(1, 1, 1, 1)]), "09:35", "15:15", CFG) is None   # illiquid


def _uni(expiry):
    opts = [Opt(f"ABC26DEC{100 + 10 * k}PE", 1000 + k, expiry, 100.0 + 10 * k, "PE", 500, 0.05) for k in range(-2, 3)]
    return Universe({"ABC": Stock("ABC", 7, 0.05, 500, opts)}, "2026-12-15")


def _trade(day="2026-12-10"):
    return Trade(day, "ABC", "SHORT", "09:35", 101.0, 102.0, 1.0, 101.5, 1.0, False, exit_t="15:15")


def test_price_trades_uses_cache_and_says_why_not():
    st = Store(":memory:")
    calls = []

    def fetch(token, day):
        calls.append((token, day))
        return rows(day, prices=[(10, 13, 10, 12.5), (12.5, 12.6, 11.5, 11.6)] + [(11.6, 11.7, 11.5, 11.6)] * 5)
    cfg = CFG.updated({"instrument": "OPT", "opt_sizing": "lots", "opt_lots": 1, "opt_slippage_pct": 0.0})
    t = _trade()
    n = price_trades([t], _uni("2026-12-29"), st, fetch, cfg, Charges())
    assert n["priced"] == 1 and t.opt_strike == 100.0 and t.opt_in == 10 and t.opt_note.startswith("REAL Kite · opt_trail")
    assert t.opt_out == 11.8 and t.opt_net < t.opt_gross                       # floor = 10 + 0.6 × 3
    price_trades([_trade()], _uni("2026-12-29"), st, fetch, cfg, Charges())
    assert len(calls) == 1                                                      # cached
    old = _trade("2026-11-03")                                                  # November contract is gone
    n = price_trades([old], _uni("2026-12-29"), st, fetch, cfg, Charges())
    assert n["expired_contract"] == 1 and old.opt_net == 0 and "expired" in old.opt_note
    assert (date(2026, 12, 29) - date(2026, 11, 3)).days > MAX_EXPIRY_DAYS


def test_backtest_with_kite_pricing_needs_a_session():
    st = Store(":memory:")
    from tests.test_backtest import load
    load(st, "SIMA", (0,), o=500.0)
    c = StrategyConfig().updated({**PRESETS["frvp_pe_options"]["changes"], "direction": "long", "custom_symbols": "SIMA",
                                  "universe": "custom", "short_ema_gap_pct": 0, "short_ema_gap_max_pct": 0})
    try:
        backtest.run(st, None, c, Charges(), "2026-12-01", "2026-12-05", 5)
        assert False
    except ValueError as e:
        assert "Kite session" in str(e)


def test_live_paper_option_trail_exits(tmp_path):
    e, clock = make(tmp_path, instrument="OPT", opt_sizing="lots", opt_lots=1, opt_trail_act_pct=20.0,
                    opt_trail_keep_pct=60.0)
    e.set_auto(True)
    st = e.universe.stocks["SIMA"]
    for o in st.options:
        e.quotes[o.token] = (9.9, 10.0, 10.0)
    play(e, clock, st.token, dip_and_reclaim(500.0)[:10])
    p = e.store.open_positions()[0]
    tok, entry = p["token"], p["entry_px"]
    clock.t += timedelta(seconds=30)
    e.on_ticks([Tick(tok, clock.t, entry * 1.5, 0, entry * 1.49, entry * 1.51)])      # peak +50%
    assert e.store.position(p["id"])["status"] == "OPEN" and e.store.position(p["id"])["opt_peak"] == entry * 1.5
    floor = entry + 0.6 * (entry * 0.5)
    clock.t += timedelta(seconds=30)
    e.on_ticks([Tick(tok, clock.t, floor - 0.1, 0, floor - 0.15, floor - 0.05)])
    c = e.store.position(p["id"])
    assert c["status"] == "CLOSED" and c["exit_reason"] == "OPT_TRAIL" and c["pnl"] > 0


def test_preset_options_valid():
    c = StrategyConfig().updated(PRESETS["frvp_pe_options"]["changes"])
    assert c.instrument == "OPT" and c.opt_pricing == "kite" and c.opt_max_premium == 33000 and c.max_daily_loss == 5000
