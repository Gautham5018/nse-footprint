"""HTTP + WebSocket API. Private by design: Kite market data must not be shown publicly, so every route except
/health and the login page needs a signed session cookie."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from .backtest import BacktestJob, recorded_days
from .reports import pnl_report, setup_stats
from .store import today

STATIC = Path(__file__).parent / "static"
COOKIE = "fp_session"
LIVE_PHRASE = "GO LIVE"


def _sign(secret: str, msg: str) -> str:
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


def make_cookie(secret: str, user: str, ttl=12 * 3600) -> str:
    msg = f"{user}|{int(time.time()) + ttl}"
    return base64.urlsafe_b64encode(f"{msg}|{_sign(secret, msg)}".encode()).decode()


def check_cookie(secret: str, raw: str | None) -> bool:
    if not raw:
        return False
    try:
        user, exp, sig = base64.urlsafe_b64decode(raw.encode()).decode().rsplit("|", 2)
    except Exception:
        return False
    return hmac.compare_digest(sig, _sign(secret, f"{user}|{exp}")) and int(exp) > time.time()


class Login(BaseModel):
    username: str
    password: str


class ModeReq(BaseModel):
    mode: str
    confirm: str = ""


class AutoReq(BaseModel):
    on: bool


class BacktestReq(BaseModel):
    days: list[str]
    setups: list[str] | None = None
    strategy_tf: int | None = None
    risk: dict | None = None


class OrderReq(BaseModel):
    sym: str
    side: str
    stop_rows: int = 6


def build_app(engine, settings, on_startup=None) -> FastAPI:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        if on_startup:
            on_startup()
        yield

    app = FastAPI(title="nse-footprint", docs_url=None, redoc_url=None, lifespan=lifespan)
    auth_on = bool(settings.app_password_hash)
    bt = BacktestJob(engine.store, settings)

    def authed(req_cookie):
        return (not auth_on) or check_cookie(settings.session_secret, req_cookie)

    def guard(request: Request):
        if not authed(request.cookies.get(COOKIE)):
            raise HTTPException(401, "login required")

    @app.get("/health")
    def health():
        return {"status": "ok", "feed": engine.feed_status.get("state")}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/static/{name}")
    def static(name: str):
        p = (STATIC / name).resolve()
        if p.parent != STATIC.resolve() or not p.exists():
            raise HTTPException(404)
        return FileResponse(p)

    @app.post("/api/login")
    def login(body: Login, response: Response):
        if not auth_on:
            return {"ok": True, "auth": False}
        ok_user = hmac.compare_digest(body.username, settings.app_username)
        ok_pw = hmac.compare_digest(hashlib.sha256(body.password.encode()).hexdigest(), settings.app_password_hash)
        if not (ok_user and ok_pw):
            time.sleep(1)
            raise HTTPException(401, "wrong username or password")
        response.set_cookie(COOKIE, make_cookie(settings.session_secret, body.username), httponly=True, samesite="strict",
                            secure=True, max_age=12 * 3600)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/me")
    def me(request: Request):
        return {"authed": authed(request.cookies.get(COOKIE)), "auth": auth_on}

    @app.get("/api/status")
    def status(request: Request):
        guard(request)
        return engine.status()

    @app.get("/api/snapshot")
    def snapshot(request: Request, sym: str, tf: int = 3, n: int = 150):
        guard(request)
        return engine.snapshot(sym, tf, n)

    @app.post("/api/mode")
    def mode(body: ModeReq, request: Request):
        guard(request)
        if body.mode not in ("paper", "live"):
            raise HTTPException(400, "mode must be paper or live")
        if body.mode == "live" and body.confirm.strip().upper() != LIVE_PHRASE:
            raise HTTPException(400, f"type {LIVE_PHRASE} to confirm live trading")
        ok, msg = engine.set_mode(body.mode)
        if not ok:
            raise HTTPException(409, msg)
        return {"ok": True, "mode": body.mode}

    @app.post("/api/auto")
    def auto(body: AutoReq, request: Request):
        guard(request)
        engine.set_auto(body.on)
        return {"ok": True, "auto": body.on}

    @app.post("/api/signals/{sid}/take")
    def take(sid: int, request: Request):
        guard(request)
        ok, msg = engine.take_signal(sid)
        if not ok:
            raise HTTPException(409, msg)
        return {"ok": True, "message": msg}

    @app.post("/api/signals/{sid}/skip")
    def skip(sid: int, request: Request):
        guard(request)
        engine.skip_signal(sid)
        return {"ok": True}

    @app.post("/api/order")
    def order(body: OrderReq, request: Request):
        guard(request)
        if body.side not in ("LONG", "SHORT") or not (1 <= body.stop_rows <= 30):
            raise HTTPException(400, "bad order")
        ok, msg = engine.manual_order(body.sym, body.side, body.stop_rows)
        if not ok:
            raise HTTPException(409, msg)
        return {"ok": True, "message": msg}

    @app.post("/api/positions/{pid}/exit")
    def exit_pos(pid: int, request: Request):
        guard(request)
        ok, msg = engine.exit_position(pid)
        if not ok:
            raise HTTPException(409, msg)
        return {"ok": True}

    @app.post("/api/kill")
    def kill(request: Request):
        guard(request)
        return {"ok": True, "closed": engine.kill()}

    @app.post("/api/resume")
    def resume(request: Request):
        guard(request)
        engine.resume()
        return {"ok": True}

    @app.get("/api/journal")
    def journal(request: Request):
        guard(request)
        pos = engine.store.closed_positions()
        return {"trades": list(reversed(pos))[:300], "stats": setup_stats(pos), "events": engine.store.events(60), "today": today()}

    @app.get("/api/pnl")
    def pnl(request: Request, mode: str = "paper"):
        """Daily / weekly / monthly P&L (gross, before charges) for paper or live trades."""
        guard(request)
        if mode not in ("paper", "live", "all"):
            raise HTTPException(400, "mode must be paper, live or all")
        return pnl_report(engine.store.closed_positions(None if mode == "all" else mode)) | {"mode": mode}

    @app.get("/api/backtest/days")
    def bt_days(request: Request):
        guard(request)
        return {"days": recorded_days(settings.data_dir), "setups": list(settings.enabled_setups)}

    @app.post("/api/backtest")
    def bt_start(body: BacktestReq, request: Request):
        guard(request)
        ok, msg = bt.start(body.days, body.setups, body.risk, body.strategy_tf)
        if not ok:
            raise HTTPException(409, msg)
        return {"ok": True}

    @app.post("/api/backtest/cancel")
    def bt_cancel(request: Request):
        guard(request)
        bt.cancel()
        return {"ok": True}

    @app.get("/api/backtest")
    def bt_get(request: Request):
        guard(request)
        return {"status": engine.store.get("backtest_status", {"state": "IDLE"}), "result": engine.store.get("backtest_result")}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        if not authed(sock.cookies.get(COOKIE)):
            await sock.close(code=4401)          # accepted first, so the browser sees 4401 and shows the login form
            return
        sym = sock.query_params.get("sym", "")
        tf = int(sock.query_params.get("tf", "3"))
        try:
            await sock.send_json({"type": "init", "snap": engine.snapshot(sym, tf, 150), "status": engine.status()})
            seen = engine.version
            k = 0
            while True:
                try:
                    msg = await asyncio.wait_for(sock.receive_json(), timeout=0.3)
                    if msg.get("sym"):
                        sym, tf = msg["sym"], int(msg.get("tf", tf))
                        await sock.send_json({"type": "init", "snap": engine.snapshot(sym, tf, 150), "status": engine.status()})
                        seen = engine.version
                        continue
                except asyncio.TimeoutError:
                    pass
                k += 1
                v = engine.version
                snap = engine.snapshot(sym, tf, 3 if v != seen else 0)
                payload = {"type": "tick", "snap": snap}
                if v != seen or k % 3 == 0:
                    payload["status"] = engine.status()
                seen = v
                await sock.send_json(payload)
        except WebSocketDisconnect:
            return
        except Exception:
            try:
                await sock.close()
            except Exception:
                pass

    return app
