import hashlib
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.api import build_app
from app.backtest import BacktestJob
from app.engine import Engine
from app.feeds import sim_universe
from app.history import HistoryJob
from app.store import Store
from tests.helpers import settings


def client(tmp_path, pw="secret"):
    s = replace(settings(tmp_path), app_password_hash=hashlib.sha256(pw.encode()).hexdigest(), session_secret="k")
    store = Store(str(tmp_path / "a.db"))
    e = Engine(s, store)
    e.set_universe(sim_universe())
    app = build_app(e, s, HistoryJob(store, s), BacktestJob(store, s, lambda: e.universe))
    c = TestClient(app, base_url="https://testserver")
    return c, e


def login(c):
    assert c.post("/api/login", json={"username": "gautham", "password": "secret"}).status_code == 200


def test_auth_required_and_login(tmp_path):
    c, _ = client(tmp_path)
    assert c.get("/health").status_code == 200
    assert c.get("/api/status").status_code == 401
    assert c.post("/api/login", json={"username": "gautham", "password": "nope"}).status_code == 401
    login(c)
    s = c.get("/api/status").json()
    assert s["mode"] == "paper" and s["stocks"] == 6 and s["simulated"] is True


def test_live_needs_phrase_and_session(tmp_path):
    c, e = client(tmp_path)
    login(c)
    r = c.post("/api/mode", json={"mode": "live"})
    assert r.status_code == 400 and "GO LIVE" in r.json()["detail"]
    assert c.post("/api/mode", json={"mode": "live", "confirm": "GO LIVE"}).status_code == 409
    assert e.mode == "paper"


def test_config_roundtrip_and_validation(tmp_path):
    c, e = client(tmp_path)
    login(c)
    g = c.get("/api/config").json()
    assert g["config"]["tf"] == 5 and g["schema"] and "direction" in g["choices"]
    assert c.put("/api/config", json={"changes": {"direction": "short", "entry_end": "10:30"}}).json()["config"]["direction"] == "short"
    assert e.cfg.entry_end == "10:30" and e.store.get("strategy_config")["direction"] == "short"
    assert c.put("/api/config", json={"changes": {"direction": "up"}}).status_code == 400
    assert c.put("/api/config", json={"changes": {"nope": 1}}).status_code == 400


def test_backtest_and_history_endpoints(tmp_path):
    c, e = client(tmp_path)
    login(c)
    h = c.get("/api/history").json()
    assert h["state"] == "IDLE" and h["coverage"]["candles"] == 0 and h["universe"] == 6
    assert c.post("/api/history/download").status_code == 409             # no Kite session
    r = c.post("/api/backtest", json={"start": "2026-12-01", "end": "2026-12-05"})
    assert r.status_code == 409 and "history" in r.json()["detail"]
    assert c.post("/api/backtest", json={"start": "2026-12-05", "end": "2026-12-01"}).status_code == 400
    assert c.post("/api/backtest", json={"start": "2026-12-01", "end": "2026-12-05", "config": {"tf": 7}}).status_code == 400
    rid = e.store.add_run("t", e.cfg.to_dict(), {"trades": 1, "net": 5.0}, {"trades": [{"day": "2026-12-02", "sym": "X", "pnl": 5.0}]})
    assert c.get("/api/runs").json()["runs"][0]["id"] == rid
    assert "X" in c.get(f"/api/runs/{rid}/trades.csv").text
    assert c.delete(f"/api/runs/{rid}").json()["ok"] and c.get(f"/api/runs/{rid}").status_code == 404


def test_journal_and_websocket_auth(tmp_path):
    c, e = client(tmp_path)
    login(c)
    e.store.add_position(day="2026-12-02", sym="SIMA", side="LONG", mode="paper", instrument="EQ", qty=10, entry_spot=100,
                         stop0=98, stop=98, entry_px=100, exit_px=104, exit_spot=104, status="CLOSED", pnl=38.0,
                         closed="2026-12-02T10:00:00")
    j = c.get("/api/journal?mode=paper").json()
    assert j["pnl"]["summary"]["pnl"] == 38.0 and j["groups"][0]["avg_r"] == 2.0
    c2, _ = client(tmp_path / "x")
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as ex:
        with c2.websocket_connect("/ws") as ws:
            ws.receive_json()
    assert ex.value.code == 4401


def test_history_reports_why_backtest_is_blocked(tmp_path):
    c, e = client(tmp_path)
    login(c)
    h = c.get("/api/history").json()
    assert h["token_ok"] is False and h["coverage"]["candles"] == 0 and "feed_state" in h
