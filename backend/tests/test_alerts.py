"""Alert-file backtests: parse a Chartink-style CSV and trade exactly those stocks and times."""
import pytest

from app import backtest
from app.config import Charges, StrategyConfig
from app.feeds import sim_universe
from app.store import Store
from tests.helpers import D0, bars, dip_and_reclaim
from tests.test_api import client, login
from tests.test_backtest import load

CSV = '﻿"Date","Symbol","Marketcapname","Sector"\n' \
      '"02-12-2026 9:40 am","SIMA","Largecap","Auto"\n' \
      '"02-12-2026 9:55 am","SIMA","Largecap","Auto"\n' \
      '"02-12-2026 1:10 pm","SIMB","Largecap","Auto"\n' \
      '"bad date","SIMC","",""\n'


def cfg(**kw):
    base = dict(direction="long", entry_start="09:15", entry_end="13:30", min_stop_pct=0.0, max_stop_pct=50.0,
                early_move_min_pct=0.0, early_move_max_pct=10.0)
    base.update(kw)
    return StrategyConfig().updated(base)


def test_parse_chartink_and_iso():
    rows, bad = backtest.parse_alerts(CSV)
    assert rows == [("2026-12-02", "SIMA", "09:40"), ("2026-12-02", "SIMA", "09:55"), ("2026-12-02", "SIMB", "13:10")]
    assert bad == 1
    rows, bad = backtest.parse_alerts("datetime,symbol\n2026-12-02T09:40:00,sima\n")
    assert rows == [("2026-12-02", "SIMA", "09:40")] and bad == 0
    with pytest.raises(ValueError):
        backtest.parse_alerts("when,what\n1,2\n")


def test_alert_backtest_enters_at_alert_candle_open_without_look_ahead():
    st = Store(":memory:")
    load(st, "SIMA", (0,), o=500.0)
    load(st, "SIMB", (0,), o=750.0)
    alerts, _ = backtest.parse_alerts(CSV)
    res = backtest.run(st, sim_universe(), cfg(), Charges(), "2026-12-02", "2026-12-02", 5, alerts=alerts,
                       alert_side="LONG")
    path = bars(dip_and_reclaim(500.0))
    e = next(i for i, b in enumerate(path) if b.t.strftime("%H:%M") == "09:40")
    t = [x for x in res["trades"] if x["sym"] == "SIMA"]
    assert len(t) == 1                                       # one trade per stock per day: first alert only
    t = t[0]
    assert t["entry_t"] == "09:40" and t["entry"] == path[e].o
    assert t["stop"] == min(b.l for b in path[:e])           # day low from candles closed before entry
    assert res["meta"]["alerts"]["rows"] == 3 and res["meta"]["stocks"] == 2
    res2 = backtest.run(st, sim_universe(), cfg(entry_end="10:00"), Charges(), "2026-12-02", "2026-12-02", 5,
                        alerts=alerts, alert_side="LONG")
    assert any(r["sym"] == "SIMB" and r["reason"] == "after entry window" for r in res2["rejected"])
    # filters still apply: an EMA-gap requirement nothing meets rejects the alert
    res = backtest.run(st, sim_universe(), cfg(long_ema_gap_pct=20.0), Charges(), "2026-12-02", "2026-12-02", 5,
                       alerts=alerts, alert_side="LONG")
    assert not [x for x in res["trades"] if x["sym"] == "SIMA"]


def test_alert_endpoints(tmp_path):
    c, e = client(tmp_path)
    login(c)
    p = c.post("/api/backtest/alerts/preview", json={"alerts_csv": CSV}).json()
    assert p["rows"] == 3 and p["stocks"] == 2 and p["bad_rows"] == 1 and p["from"] == "2026-12-02"
    assert c.post("/api/backtest/alerts/preview", json={"alerts_csv": "x,y\n"}).status_code == 400
    assert c.post("/api/backtest", json={"alerts_csv": CSV, "alert_side": "UP"}).status_code == 400
