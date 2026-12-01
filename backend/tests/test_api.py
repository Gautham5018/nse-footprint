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
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws?sym=NIFTY%20FUT&tf=3") as ws:
            ws.receive_json()
