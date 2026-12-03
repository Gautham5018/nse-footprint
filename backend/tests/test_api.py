import hashlib
from dataclasses import replace

from fastapi.testclient import TestClient

from app.api import build_app
from app.engine import Engine
from app.store import Store
from tests.helpers import NIFTY, settings


def client(tmp_path, pw="secret"):
    s = replace(settings(tmp_path), app_password_hash=hashlib.sha256(pw.encode()).hexdigest(), session_secret="k")
    e = Engine(s, Store(str(tmp_path / "a.db")))
    e.set_instruments([NIFTY])
    return TestClient(build_app(e, s), base_url="https://testserver"), e


def test_auth_required_and_login(tmp_path):
    c, _ = client(tmp_path)
    assert c.get("/health").status_code == 200
    assert c.get("/api/status").status_code == 401
    assert c.post("/api/login", json={"username": "gautham", "password": "nope"}).status_code == 401
    assert c.post("/api/login", json={"username": "gautham", "password": "secret"}).status_code == 200
    assert c.get("/api/status").json()["mode"] == "paper"


def test_live_needs_phrase_and_session(tmp_path):
    c, e = client(tmp_path)
    c.post("/api/login", json={"username": "gautham", "password": "secret"})
    r = c.post("/api/mode", json={"mode": "live"})
    assert r.status_code == 400 and "GO LIVE" in r.json()["detail"]
    r = c.post("/api/mode", json={"mode": "live", "confirm": "GO LIVE"})
    assert r.status_code == 409            # no Kite session today
    assert e.mode == "paper"


def test_websocket_rejects_without_cookie(tmp_path):
    c, _ = client(tmp_path)
    import pytest
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/ws?sym=NIFTY%20FUT&tf=3") as ws:
            ws.receive_json()
    assert e.value.code == 4401          # the page turns this into the login form


def test_pnl_and_backtest_endpoints(tmp_path):
    c, e = client(tmp_path)
    c.post("/api/login", json={"username": "gautham", "password": "secret"})
    pid = e.store.add_position(day="2026-12-02", sym="NIFTY FUT", setup="ABSORPTION", side="LONG", mode="paper", lots=1,
                               units=65, entry=100.0, stop=95.0, stop0=95.0, t1=107.5, t2=115.0, status="CLOSED", pnl=650.0,
                               closed="2026-12-02T10:00:00")
    r = c.get("/api/pnl?mode=paper").json()
    assert r["summary"]["pnl"] == 650.0 and r["daily"][0]["period"] == "2026-12-02" and r["monthly"][0]["period"] == "2026-12"
    assert c.get("/api/pnl?mode=live").json()["summary"]["trades"] == 0
    assert c.get("/api/backtest/days").json()["days"] == []
    assert c.post("/api/backtest", json={"days": ["2026-12-01"]}).status_code == 409
    assert c.get("/api/backtest").json()["status"]["state"] == "IDLE"
