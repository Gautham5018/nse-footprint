from app.config import StrategyConfig
from app.strategy import Bar, DaySetup, Exits, Profile, row_size
from tests.helpers import D0, bars, dip_and_reclaim


def cfg(**kw):
    base = dict(entry_start="09:15", entry_end="13:30", min_stop_pct=0.0, max_stop_pct=50.0)
    base.update(kw)
    return StrategyConfig().updated(base)


def test_row_size_and_profile_poc():
    assert row_size(1000, 0.05, 0.05) == 0.5
    assert row_size(190, 0.05, 0.01) == 0.1
    p = Profile(1.0)
    p.add(Bar(D0, 100, 104, 100, 103, 500))     # 5 rows × 100
    p.add(Bar(D0, 102, 102, 102, 102, 300))     # all on row 102
    assert p.poc() == 102.5
    lo, hi = p.value_area()
    assert lo <= 102 < hi


def test_long_signal_on_reclaim_of_poc():
    su = DaySetup("X", cfg(direction="long"))
    fired = []
    for b in bars(dip_and_reclaim()):
        fired += su.on_bar(b)
    assert len(fired) == 1
    s = fired[0]
    assert s.side == "LONG" and s.accepted
    assert s.move_pct >= 2.0
    assert s.stop == 975.0                       # day low so far
    prev_poc = s.poc
    assert s.entry > prev_poc                    # closed above the POC that stood before the candle


def test_short_is_mirror_of_long():
    path = [(2000 - (o - 1000) * 2, 2000 - (l - 1000) * 2, 2000 - (h - 1000) * 2, 2000 - (c - 1000) * 2, v)
            for o, h, l, c, v in dip_and_reclaim()]
    su = DaySetup("Y", cfg(direction="short"))
    fired = [s for b in bars(path) for s in su.on_bar(b)]
    assert len(fired) == 1 and fired[0].side == "SHORT" and fired[0].stop == 2050.0


def test_filters_window_and_stop_band():
    late = cfg(direction="long", entry_end="09:45")
    su = DaySetup("X", late)
    out = [s for b in bars(dip_and_reclaim()) for s in su.on_bar(b)]
    assert out and not out[0].accepted and "after entry window" in out[0].reason
    tight = cfg(direction="long", max_stop_pct=1.0)
    su = DaySetup("X", tight)
    out = [s for b in bars(dip_and_reclaim()) for s in su.on_bar(b)]
    assert out and not out[0].accepted and "stop" in out[0].reason


def test_small_early_move_gives_no_setup():
    su = DaySetup("X", cfg(early_move_min_pct=5.0))
    assert not [s for b in bars(dip_and_reclaim()) for s in su.on_bar(b)]


def test_no_look_ahead_signal_uses_only_past_candles():
    """Feeding the same candles one by one gives the same signal as the full day; a candle never changes the POC
    used for its own break."""
    su = DaySetup("X", cfg(direction="long"))
    full = [s for b in bars(dip_and_reclaim()) for s in su.on_bar(b)]
    path = dip_and_reclaim()
    k = next(i for i, b in enumerate(bars(path)) if b.t.isoformat() == full[0].bar_t)
    su2 = DaySetup("X", cfg(direction="long"))
    part = [s for b in bars(path[:k + 1]) for s in su2.on_bar(b)]
    assert part[0].entry == full[0].entry and part[0].poc == full[0].poc


def test_exits_stop_target_breakeven_trail():
    c = cfg(target_r=2.0, breakeven_r=1.0)
    ex = Exits("LONG", 100.0, 98.0, c)
    assert ex.target == 104.0
    assert ex.hit(101, 99) is None
    ex.on_bar_close(Bar(D0, 100, 102.5, 100, 102, 1))      # 1.25R → stop to entry
    assert ex.stop == 100.0
    assert ex.hit(101, 99.5, 101)[1] == "TRAIL"
    ex2 = Exits("SHORT", 100.0, 102.0, cfg(trail_mode="r", trail_r=1.0, short_stop_on_close=False))
    ex2.on_bar_close(Bar(D0, 100, 100, 96, 97, 1))
    assert ex2.stop == 98.0                                  # best 96 + 1R
    ex2.on_bar_close(Bar(D0, 97, 99, 97, 98.5, 1))
    assert ex2.stop == 98.0                                  # never loosens
    assert ex2.hit(98.5, 97) == (98.0, "TRAIL")
    ex3 = Exits("LONG", 100.0, 98.0, c)
    assert ex3.hit(105, 97, 99) == (98.0, "STOP")            # both touched: stop assumed
    assert ex3.hit(99, 95, 96) == (96, "STOP")               # gap through the stop exits at the open


def test_config_validation():
    import pytest
    with pytest.raises(ValueError):
        StrategyConfig().updated({"direction": "sideways"})
    with pytest.raises(ValueError):
        StrategyConfig().updated({"entry_end": "16:00"})
    with pytest.raises(ValueError):
        StrategyConfig().updated({"eq_leverage": 8})
    c = StrategyConfig().updated({"tf": "15", "require_strong": "true", "custom_symbols": "sbin, infy"})
    assert c.tf == 15 and c.require_strong is True and c.symbols() == ["SBIN", "INFY"]


def test_universe_from_masters_keeps_fno_stocks_only():
    from datetime import date
    from app.instruments import Universe
    nse = [{"segment": "NSE", "instrument_type": "EQ", "tradingsymbol": "ABC", "instrument_token": 11, "tick_size": 0.05},
           {"segment": "NSE", "instrument_type": "EQ", "tradingsymbol": "NOFNO", "instrument_token": 12, "tick_size": 0.05}]
    nfo = []
    for i, e in enumerate(("2026-12-29", "2027-01-26", "2027-02-23")):
        for k in (90, 100, 110):
            for t in ("CE", "PE"):
                nfo.append({"segment": "NFO-OPT", "name": "ABC", "expiry": date.fromisoformat(e), "strike": k, "instrument_type": t,
                            "tradingsymbol": f"ABC{i}{k}{t}", "instrument_token": 1000 + i * 100 + k + (t == "PE"),
                            "lot_size": 500, "tick_size": 0.05})
    nfo.append({"segment": "NFO-OPT", "name": "NIFTY", "expiry": date(2026, 12, 29), "strike": 1, "instrument_type": "CE",
                "tradingsymbol": "N", "instrument_token": 1, "lot_size": 75, "tick_size": 0.05})
    u = Universe.from_masters(nfo, nse, date(2026, 12, 10))
    assert list(u.stocks) == ["ABC"]
    s = u.stocks["ABC"]
    assert s.lot_size == 500 and s.strike_step() == 10 and s.expiries() == ["2026-12-29", "2027-01-26"]
    o = s.pick_option("SHORT", 103, date(2026, 12, 27), 3)
    assert o.kind == "PE" and o.strike == 100 and o.expiry == "2027-01-26"     # rolled: Dec expiry 2 days away


def test_short_ema_gap_filter():
    path = [(2000 - (o - 1000) * 2, 2000 - (l - 1000) * 2, 2000 - (h - 1000) * 2, 2000 - (c - 1000) * 2, v)
            for o, h, l, c, v in dip_and_reclaim()]
    def run(seed, gap):
        su = DaySetup("Y", cfg(direction="short", short_ema_gap_pct=gap), ema_seed=seed)
        return [s for b in bars(path) for s in su.on_bar(b)][0]
    s = run(1900.0, 0.75)                      # EMA far below (carried over from a lower close yesterday)
    assert s.accepted and s.details["ema_gap_pct"] >= 0.75
    s = run(2100.0, 0.75)                      # EMA above the break candle → rejected
    assert not s.accepted and s.reason.startswith("EMA gap")
    assert run(2100.0, 0.0).accepted           # filter off


def test_short_stop_triggers_on_close_only():
    ex = Exits("SHORT", 100.0, 102.0, cfg())  # short_stop_on_close defaults to True
    assert ex.hit(103, 99.5, 100) is None      # wick above the stop: no exit
    assert ex.close_hit(Bar(D0, 100, 103, 99.5, 101.5, 1)) is None
    assert ex.close_hit(Bar(D0, 101.5, 103, 101, 102.6, 1)) == (102.6, "STOP_CLOSE")
    assert ex.safety_stop() == 104.0           # exchange SL 1R beyond for live equity
    lng = Exits("LONG", 100.0, 98.0, cfg())
    assert lng.hit(101, 97.5, 100) == (98.0, "STOP")   # longs unchanged: touch


def _zone_path(break_vol):
    """30 min of balance around 1000 (the high-volume zone), then a candle that closes below it on `break_vol`."""
    bal = [(1000, 1003, 997, 1001, 5000), (1001, 1003, 998, 999, 5000), (999, 1002, 997, 1000, 5000),
           (1000, 1003, 998, 1002, 5000), (1002, 1003, 998, 999, 5000), (999, 1002, 997, 1001, 5000),
           (1001, 1002, 998, 1000, 5000)]
    return bal + [(1000, 1000, 990, 991, break_vol)]


def zcfg(**kw):
    return cfg(setup="zone_break", short_ema_gap_pct=0.0, short_ema_gap_max_pct=0.0, stop_floor_pct=0.0, **kw)


def test_zone_break_short_needs_volume_and_uses_prior_profile():
    c = zcfg(zone_vol_mult=1.5, stop_mode="zone")
    d = DaySetup("X", c)
    sigs = [s for b in bars(_zone_path(12000)) for s in d.on_bar(b)]
    assert len(sigs) == 1 and sigs[0].side == "SHORT" and sigs[0].accepted
    s = sigs[0]
    assert s.details["vol_x"] >= 2 and s.details["val"] < 1000 < s.details["vah"]
    assert s.entry == 991 and abs(s.stop - s.poc) < 1e-6 and s.stop > s.entry       # stop back at the POC
    d2 = DaySetup("X", c)
    assert not [s for b in bars(_zone_path(6000)) for s in d2.on_bar(b)]             # same break, weak volume → nothing


def test_zone_break_poc_level_and_validation():
    d = DaySetup("X", zcfg(zone_level="poc", zone_vol_mult=1.5))
    sigs = [s for b in bars(_zone_path(12000)) for s in d.on_bar(b)]
    assert sigs and sigs[0].side == "SHORT"
    import pytest
    with pytest.raises(ValueError):
        cfg(stop_mode="zone")                                                         # zone stop needs the zone setup
