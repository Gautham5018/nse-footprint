from datetime import timedelta

from app import backtest
from app.config import Charges, StrategyConfig
from app.feeds import sim_universe
from app.optpricing import bs, last_tuesday, modelled_expiry, realised_vol
from app.store import Store
from tests.helpers import D0, bars, dip_and_reclaim


def cfg(**kw):
    base = dict(direction="long", entry_start="09:15", entry_end="13:30", min_stop_pct=0.0, max_stop_pct=50.0)
    base.update(kw)
    return StrategyConfig().updated(base)


def load(store, sym, day_offsets=(0,), o=1000.0):
    rows = []
    for d in day_offsets:
        path = dip_and_reclaim(o) + [(o + 5, o + 30, o + 4, o + 28)] * 3 + [(o + 28, o + 29, o + 20, o + 22)] * 60
        for b in bars(path, start=D0 + timedelta(days=d)):
            rows.append((b.t.strftime("%Y-%m-%dT%H:%M:%S"), b.o, b.h, b.l, b.c, b.v))
    store.save_candles(sym, rows)
    store.save_daily(sym, [((D0 - timedelta(days=30 - i)).date().isoformat(), o * (1 + 0.01 * ((-1) ** i))) for i in range(30)])


def test_aggregate_to_15m():
    rows = [(b.t.strftime("%Y-%m-%dT%H:%M:%S"), b.o, b.h, b.l, b.c, b.v) for b in bars(dip_and_reclaim())]
    days = backtest.aggregate(rows, 5, 15)
    d = days[D0.date().isoformat()]
    assert len(d) == 4 and d[0].v == 30000 + 4000 + 4000 and d[0].l == 1000 - 18


def test_backtest_runs_end_to_end_with_both_instruments():
    st = Store(":memory:")
    u = sim_universe()
    load(st, "SIMA", (0, 1), o=500.0)
    res = backtest.run(st, u, cfg(custom_symbols="SIMA", universe="custom"), Charges(), "2026-12-01", "2026-12-05", 5)
    assert res["signals"]["taken"] == 2
    t = res["trades"][0]
    assert t["side"] == "LONG" and t["eq_qty"] > 0 and t["eq_net"] > 0
    assert t["opt_kind"] == "CE" and t["opt_lots"] >= 0
    assert res["summary"]["trades"] == 2 and res["curve"][-1]["cum"] == round(res["summary"]["net"], 2)
    assert res["meta"]["options_modelled"] is True
    assert {"by_side", "by_time", "by_stop", "by_exit", "top_symbols"} <= set(res)


def test_portfolio_limits_apply():
    st = Store(":memory:")
    u = sim_universe()
    for s, o in (("SIMA", 500.0), ("SIMB", 750.0), ("SIMC", 1000.0)):
        load(st, s, (0,), o=o)
    c = cfg(max_open_positions=1, universe="custom", custom_symbols="SIMA,SIMB,SIMC")
    res = backtest.run(st, u, c, Charges(), "2026-12-02", "2026-12-02", 5)
    assert res["signals"]["passed_filters"] == 3 and res["signals"]["taken"] == 1
    assert res["signals"]["skipped_by_risk"] == {"MAX_OPEN_POSITIONS": 2}
    c2 = c.updated({"max_open_positions": 5, "capital": 30000, "margin_per_trade": 25000})
    res = backtest.run(st, u, c2, Charges(), "2026-12-02", "2026-12-02", 5)
    assert res["signals"]["skipped_by_risk"] == {"CAPITAL_IN_USE": 2}


def test_option_budget_below_one_lot_is_skipped_not_forced():
    st = Store(":memory:")
    load(st, "SIMB", (0,), o=750.0)
    c = cfg(instrument="OPT", margin_per_trade=1000, universe="custom", custom_symbols="SIMB")
    res = backtest.run(st, sim_universe(), c, Charges(), "2026-12-02", "2026-12-02", 5)
    assert res["signals"]["taken"] == 0 and res["signals"]["skipped_by_risk"] == {"OPTION_BUDGET_BELOW_ONE_LOT": 1}


def test_tf_must_be_multiple_of_history():
    import pytest
    with pytest.raises(ValueError):
        backtest.run(Store(":memory:"), None, cfg(tf=3), Charges(), "2026-12-01", "2026-12-02", 5)


def test_option_model_basics():
    p, d = bs(100, 100, 30 / 365, 0.3, "PE")
    c, dc = bs(100, 100, 30 / 365, 0.3, "CE")
    assert 3 < p < 4 and -0.5 < d < -0.4 and 0.5 < dc < 0.6 and c > p
    assert last_tuesday(2026, 12).isoformat() == "2026-12-29"
    assert modelled_expiry(D0.date().replace(day=28), 3).isoformat() == "2027-01-26"
    assert 0.1 < realised_vol([100 * (1.01 if i % 2 else 1) for i in range(25)]) < 0.3


def test_ema_warmup_uses_days_before_start():
    st = Store(":memory:")
    load(st, "SIMA", (-1, 0), o=500.0)
    c = cfg(universe="custom", custom_symbols="SIMA")
    res = backtest.run(st, sim_universe(), c, Charges(), "2026-12-02", "2026-12-02", 5)
    assert {t["day"] for t in res["trades"]} == {"2026-12-02"}
