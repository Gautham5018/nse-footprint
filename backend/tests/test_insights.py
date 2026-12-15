"""Robustness/Monte Carlo, NIFTY gate (backtest + live), slippage tracker, watchlist, daily check, universe extras."""
from datetime import date, timedelta

from app import backtest
from app.config import Charges, StrategyConfig
from app.feeds import Tick, sim_universe
from app.insights import daily_check, slippage_report, watchlist
from app.instruments import INDEX_SYM, Universe
from app.robust import max_dd, robustness, streaks
from app.store import Store
from tests.helpers import D0, bars, dip_and_reclaim
from tests.test_api import client, login
from tests.test_backtest import load
from tests.test_engine import make, play


# ---------- robustness ----------
def test_robustness_and_monte_carlo_are_deterministic():
    trades = [(f"2026-11-{d:02d}", p) for d, p in zip(range(2, 28), [500, -200, -200, 3000, -200, 100] * 4 + [-200, 900])]
    r1, r2 = robustness(trades, 100000), robustness(trades, 100000)
    assert r1 == r2                                            # seeded → a saved run reproduces
    assert r1["trades"] == 26 and r1["net"] == sum(p for _, p in trades)
    assert sum(h["trades"] for h in r1["halves"]) == 26
    assert r1["concentration"]["ex_top1"] == r1["net"] - 3000
    mc = r1["monte_carlo"]
    assert mc["dd_worst"] <= mc["dd_p95"] <= mc["dd_median"] <= 0
    assert mc["net_p5"] <= mc["net_median"] <= mc["net_p95"]
    assert sum(b["n"] for b in mc["net_hist"]) == mc["sims"]
    assert max_dd([100, -50, -60, 20]) == -110 and streaks([1, -1, -1, -1, 2, 2]) == (3, 2)


def test_backtest_result_has_robustness():
    st = Store(":memory:")
    load(st, "SIMA", (0, 1), o=500.0)
    c = StrategyConfig().updated(dict(direction="long", entry_start="09:15", entry_end="13:30", min_stop_pct=0.0,
                                      max_stop_pct=50.0, custom_symbols="SIMA", universe="custom"))
    res = backtest.run(st, sim_universe(), c, Charges(), "2026-12-01", "2026-12-05", 5)
    assert res["robustness"]["trades"] == res["summary"]["trades"] == 2


# ---------- NIFTY gate ----------
def _nifty(st, day_offset, falling: bool):
    o = 20000.0
    path = [(o - (i * 10 if falling else -i * 10),) * 4 for i in range(40)]
    rows = [(b.t.strftime("%Y-%m-%dT%H:%M:%S"), b.o, b.h, b.l, b.c, 0) for b in bars(path, start=D0 + timedelta(days=day_offset))]
    st.save_candles(INDEX_SYM, rows)


def test_backtest_nifty_gate_uses_closed_index_candles_only():
    st = Store(":memory:")
    load(st, "SIMA", (0, 1), o=500.0)
    base = dict(direction="long", entry_start="09:15", entry_end="13:30", min_stop_pct=0.0, max_stop_pct=50.0,
                custom_symbols="SIMA", universe="custom", nifty_gate=True)
    _nifty(st, 0, falling=False)        # day 0: NIFTY above open → long allowed; day 1: no NIFTY data → rejected
    res = backtest.run(st, sim_universe(), StrategyConfig().updated(base), Charges(), "2026-12-01", "2026-12-05", 5)
    assert [t["day"] for t in res["trades"]] == [D0.date().isoformat()]
    assert any("no NIFTY 50 candles" in r["reason"] for r in res["rejected"])
    st2 = Store(":memory:")
    load(st2, "SIMA", (0,), o=500.0)
    _nifty(st2, 0, falling=True)
    res = backtest.run(st2, sim_universe(), StrategyConfig().updated(base), Charges(), "2026-12-01", "2026-12-05", 5)
    assert not res["trades"] and res["rejected"][-1]["reason"] == "NIFTY gate"
    # the index is never traded as a stock
    res = backtest.run(st2, None, StrategyConfig().updated({**base, "universe": "fno", "nifty_gate": False}),
                       Charges(), "2026-12-01", "2026-12-05", 5)
    assert INDEX_SYM not in {t["sym"] for t in res["trades"]}


def _feed_nifty(e, clock, up: bool):
    tok = e.universe.index_token
    for i in range(6):
        t = D0 + timedelta(minutes=i, seconds=5)
        clock.t = t
        e.on_ticks([Tick(tok, t, 20000 + (i if up else -i) * 5, 0)])
    clock.t = D0 + timedelta(minutes=6, seconds=10)
    e.housekeeping()


def test_live_nifty_gate_blocks_long_when_nifty_falls(tmp_path):
    e, clock = make(tmp_path, nifty_gate=True)
    e.set_auto(True)
    _feed_nifty(e, clock, up=False)
    ns = e.nifty_state()
    assert ns["open"] == 20000 and ns["below_open"] is True
    play(e, clock, e.universe.stocks["SIMA"].token, dip_and_reclaim(500.0))
    s = e.store.signals()[0]
    assert s["status"].startswith("REJECTED: NIFTY gate") and not e.store.open_positions()


def test_live_nifty_gate_without_index_data_rejects(tmp_path):
    e, clock = make(tmp_path, nifty_gate=True)
    e.set_auto(True)
    play(e, clock, e.universe.stocks["SIMA"].token, dip_and_reclaim(500.0))
    assert "no NIFTY 50 candles" in e.store.signals()[0]["status"]


# ---------- slippage ----------
def test_paper_trade_records_expected_prices_and_slippage(tmp_path):
    e, clock = make(tmp_path)
    e.set_auto(True)
    st = e.universe.stocks["SIMA"]
    play(e, clock, st.token, dip_and_reclaim(500.0))
    p = e.store.open_positions()[0]
    assert p["exp_entry"] and p["entry_spread_pct"] is not None and p["entry_slip_pct"] is not None
    # paper buy fills at the ask: worse than or equal to the signal close is measured, not assumed
    assert abs(p["entry_slip_pct"] - (p["entry_px"] - p["exp_entry"]) / p["exp_entry"] * 100) < 1e-3
    stop = p["stop"]
    clock.t += timedelta(minutes=1)
    e.on_ticks([Tick(st.token, clock.t, stop - 1, 10**9, stop - 1.05, stop - 0.95)])
    c = e.store.position(p["id"])
    assert c["status"] == "CLOSED" and c["exp_exit"] == stop
    assert abs(c["exit_slip_pct"] - (stop - c["exit_px"]) / stop * 100) < 1e-3       # sold below the stop = worse
    rep = slippage_report(e.store.closed_positions("paper"), 0.02)
    assert rep["summary"]["measured"] == 1 and rep["summary"]["assumed_round_trip_pct"] == 0.04
    assert rep["trades"][0]["round_trip_pct"] == round(c["entry_slip_pct"] + c["exit_slip_pct"], 4)


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE positions(id INTEGER PRIMARY KEY, day TEXT, sym TEXT)")
    db.commit()
    db.close()
    st = Store(str(path))
    cols = {r[1] for r in st.x("PRAGMA table_info(positions)").fetchall()}
    assert {"exp_entry", "exit_slip_pct", "slip_cost"} <= cols


# ---------- watchlist ----------
def test_watchlist_ranks_weakest_first_and_classifies_oi():
    st = Store(":memory:")
    u = sim_universe()
    days = [(date(2026, 12, 1) + timedelta(days=i)).isoformat() for i in range(8)]
    st.save_daily(INDEX_SYM, [(d, 20000 + i * 10) for i, d in enumerate(days)])
    for k, s in enumerate(["SIMA", "SIMB", "SIMC"]):
        drift = (-2, 0, 3)[k]
        st.save_daily_ohlc(s, [(d, 100 + i * drift, 101 + i * drift, 99 + i * drift, 100 + i * drift, 1000) for i, d in enumerate(days)])
    st.save_fut_daily("SIMA", [(days[-2], 100, 1000), (days[-1], 98, 1200)])
    st.save_fut_daily("SIMB", [(days[-2], 100, 1000), (days[-1], 99, 500)])
    w = watchlist(st, u, "2026-12-20", {"SIMA": (80.0, None)})
    syms = [r["sym"] for r in w["rows"]]
    assert syms == ["SIMA", "SIMB", "SIMC"] and w["rows"][0]["rank5"] == 0 and w["rows"][0]["pe_candidate"]
    a, b = w["rows"][0], w["rows"][1]
    assert a["buildup"] == "short buildup" and a["oi_chg_pct"] == 20.0
    assert b["rollover"] and b["buildup"] is None
    assert a["ltp"] == 80.0 and a["today_chg_pct"] is not None and w["ref_day"] == days[-1]
    assert w["rows"][2]["ltp"] is None                   # no live price → blank, never invented


# ---------- daily check ----------
def test_daily_check_matches_symbols():
    closed = [{"day": "2026-12-02", "sym": "A", "qty": 1, "pnl": 100, "slip_cost": 5},
              {"day": "2026-12-02", "sym": "B", "qty": 1, "pnl": -50, "slip_cost": 2}]
    bt = [{"day": "2026-12-02", "sym": "A", "taken": True, "pnl": 120}, {"day": "2026-12-02", "sym": "C", "taken": True, "pnl": 30},
          {"day": "2026-12-02", "sym": "D", "taken": False, "pnl": 999}]
    r = daily_check(closed, bt, ["2026-12-02"])[0]
    assert (r["trades"], r["net"], r["bt_trades"], r["bt_net"], r["diff"]) == (2, 50, 2, 150, -100)
    assert r["both"] == "A" and r["only_paper"] == "B" and r["only_backtest"] == "C"


def test_insight_endpoints(tmp_path):
    c, e = client(tmp_path)
    login(c)
    assert c.get("/api/slippage?mode=paper").json()["summary"]["trades"] == 0
    assert c.get("/api/slippage?mode=x").status_code == 400
    w = c.get("/api/watchlist").json()
    assert w["rows"] == [] and "nifty" in w
    assert c.get("/api/journal/daily?days=0").status_code == 400
    assert c.get("/api/journal/daily").json()["rows"] == []
    assert c.get("/api/journal/daily.csv").status_code == 200 and c.get("/api/slippage.csv").status_code == 200
    assert c.get("/api/status").json()["nifty"]["available"] in (True, False)


# ---------- universe ----------
def test_universe_picks_near_month_future_and_nifty_token(tmp_path):
    nse = [{"segment": "NSE", "instrument_type": "EQ", "tradingsymbol": "ABC", "instrument_token": 11, "tick_size": 0.05},
           {"segment": "INDICES", "instrument_type": "EQ", "tradingsymbol": "NIFTY 50", "instrument_token": 256265, "tick_size": 0}]
    nfo = [{"segment": "NFO-OPT", "name": "ABC", "expiry": date(2026, 12, 29), "strike": 100, "instrument_type": "PE",
            "tradingsymbol": "ABCP", "instrument_token": 5, "lot_size": 500, "tick_size": 0.05}]
    for i, e in enumerate((date(2027, 1, 26), date(2026, 12, 29))):
        nfo.append({"segment": "NFO-FUT", "name": "ABC", "expiry": e, "tradingsymbol": f"ABCFUT{i}", "instrument_token": 70 + i,
                    "lot_size": 500, "tick_size": 0.05})
    u = Universe.from_masters(nfo, nse, date(2026, 12, 10))
    assert u.index_token == 256265 and u.stocks["ABC"].fut_token == 71
    assert u.history_rows()[0] == (INDEX_SYM, 256265, 0) and u.history_rows()[1] == ("ABC", 11, 71)
    u.save(tmp_path / "u.json")
    u2 = Universe.load(tmp_path / "u.json")
    assert u2.index_token == 256265 and u2.stocks["ABC"].fut_symbol == "ABCFUT1"
