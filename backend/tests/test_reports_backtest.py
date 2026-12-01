import json
from datetime import timedelta

from app.backtest import BacktestJob, recorded_days, run_day
from app.config import Settings
from app.feeds import SimFeed
from app.reports import pnl_report, setup_stats
from app.store import Store, TickRecorder


def P(day, pnl, setup="ABSORPTION", mode="paper", entry=100.0, stop0=95.0, units=10):
    return {"day": day, "pnl": pnl, "setup": setup, "mode": mode, "entry": entry, "stop0": stop0, "units": units,
            "closed": day + "T10:00:00"}


def test_pnl_report_periods_and_drawdown():
    rows = [P("2026-12-01", 500), P("2026-12-01", -200), P("2026-12-02", -400), P("2026-12-08", 900), P("2027-01-04", -100)]
    r = pnl_report(rows)
    assert [d["period"] for d in r["daily"]] == ["2026-12-01", "2026-12-02", "2026-12-08", "2027-01-04"]
    assert r["daily"][0] == r["daily"][0] | {"trades": 2, "wins": 1, "losses": 1, "pnl": 300.0, "cum": 300.0}
    assert [w["period"] for w in r["weekly"]] == ["2026-W49", "2026-W50", "2027-W01"]
    assert [m["pnl"] for m in r["monthly"]] == [800.0, -100.0]
    s = r["summary"]
    assert s["pnl"] == 700.0 and s["max_drawdown"] == -600.0 and s["profit_factor"] == round(1400 / 700, 2)


def test_setup_stats_avg_r_uses_original_stop():
    st = setup_stats([P("2026-12-01", 100), P("2026-12-01", -50)])
    assert st[0]["avg_r"] == round((100 / 50 - 50 / 50) / 2, 2) and st[0]["win_rate"] == 50.0


def _record_sim_day(tmp_path, minutes=150):
    """Write a SIMULATED session in the recorder's format so the backtester has input (tests only)."""
    from app.feeds import sim_instruments
    insts = sim_instruments()
    f = SimFeed(insts, lambda t: None, lambda *a: None)
    rec = TickRecorder(str(tmp_path / "ticks"), every=10**9)
    day = f.now.date().isoformat()
    end = f.now + timedelta(minutes=minutes)
    while f.now < end:
        f.now += timedelta(seconds=1)
        for i in insts:
            t = f._step(i)
            rec.buf.append({"token": t.token, "ts": t.ts.isoformat(), "ltp": t.ltp, "vol": t.volume, "oi": t.oi,
                            "tbq": t.total_buy_qty, "tsq": t.total_sell_qty, "lq": t.last_qty,
                            "bids": [list(x) for x in t.bids], "asks": [list(x) for x in t.asks]})
    rec.flush()
    (tmp_path / f"instruments-{day}.json").write_text(json.dumps([i.to_dict() for i in insts]))
    return day


def test_backtest_runs_engine_over_recorded_ticks(tmp_path):
    day = _record_sim_day(tmp_path)
    assert recorded_days(str(tmp_path))[0]["day"] == day
    s = Settings(data_dir=str(tmp_path), feed="replay")
    closed, signals = run_day(s, str(tmp_path), day)
    assert signals, "setups should fire on a 2.5h session"
    assert all(p["status"] == "CLOSED" and p["mode"] == "paper" for p in closed)


def test_backtest_job_stores_result(tmp_path):
    day = _record_sim_day(tmp_path, minutes=60)
    store = Store(str(tmp_path / "app.db"))
    job = BacktestJob(store, Settings(data_dir=str(tmp_path), feed="replay"))
    ok, _ = job.start([day, "1999-01-01"], ["STACKED_IMBALANCE"], {"risk_per_trade": 5000}, 3)
    assert ok
    job.thread.join(120)
    st, res = store.get("backtest_status"), store.get("backtest_result")
    assert st["state"] == "DONE" and res["params"]["days"] == [day]
    assert res["params"]["setups"] == ["STACKED_IMBALANCE"] and res["params"]["risk"]["risk_per_trade"] == 5000
    assert "RECORDED-TICK BACKTEST" in res["label"] and "daily" in res["report"]
    assert all(t["setup"] == "STACKED_IMBALANCE" for t in res["trades"])
    assert job.start(["1999-01-01"], None, None, None) == (False, "No recorded tick data for the selected days.")
