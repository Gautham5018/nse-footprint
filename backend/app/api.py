"""HTTP + WebSocket API. Private by design: Kite market data must not be shown publicly, so every route except
/health and the login page needs a signed session cookie."""
from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import hmac
import io
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from . import backtest as bt
from .backtest import parse_alerts
from .insights import daily_check, recent_days, slippage_report, watchlist
from .config import CHOICES, IST, PRESETS, SCHEMA, StrategyConfig
from .reports import group_stats, pnl_report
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


class ConfigReq(BaseModel):
    changes: dict


class PresetReq(BaseModel):
    name: str


class BacktestReq(BaseModel):
    start: str = ""             # blank with an alert file → the file's first/last day
    end: str = ""
    name: str = ""
    config: dict = {}           # overrides on top of the live config
    alerts_csv: str = ""        # optional: alert file (e.g. Chartink export) → backtest exactly these stocks/times
    alert_side: str = "SHORT"   # SHORT for PE alerts, LONG for CE alerts


def build_app(engine, settings, history=None, backtests=None, on_startup=None) -> FastAPI:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        if on_startup:
            on_startup()
        yield

    app = FastAPI(title="nse-pocbreak", docs_url=None, redoc_url=None, lifespan=lifespan)
    auth_on = bool(settings.app_password_hash)

    def authed(c):
        return (not auth_on) or check_cookie(settings.session_secret, c)

    def guard(request: Request):
        if not authed(request.cookies.get(COOKIE)):
            raise HTTPException(401, "login required")

    def ok_or_409(res):
        ok, msg = res
        if not ok:
            raise HTTPException(409, msg)
        return {"ok": True, "message": msg}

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

    # ---- live ----
    @app.get("/api/status")
    def status(request: Request):
        guard(request)
        return engine.status()

    @app.get("/api/scanner")
    def scanner(request: Request):
        guard(request)
        return {"rows": engine.scanner()}

    @app.get("/api/chart")
    def chart(request: Request, sym: str):
        guard(request)
        return engine.chart(sym)

    @app.post("/api/mode")
    def mode(body: ModeReq, request: Request):
        guard(request)
        if body.mode not in ("paper", "live"):
            raise HTTPException(400, "mode must be paper or live")
        if body.mode == "live" and body.confirm.strip().upper() != LIVE_PHRASE:
            raise HTTPException(400, f"type {LIVE_PHRASE} to confirm live trading")
        return ok_or_409(engine.set_mode(body.mode))

    @app.post("/api/auto")
    def auto(body: AutoReq, request: Request):
        guard(request)
        engine.set_auto(body.on)
        return {"ok": True, "auto": body.on}

    @app.post("/api/signals/{sid}/take")
    def take(sid: int, request: Request):
        guard(request)
        return ok_or_409(engine.take_signal(sid))

    @app.post("/api/signals/{sid}/skip")
    def skip(sid: int, request: Request):
        guard(request)
        engine.skip_signal(sid)
        return {"ok": True}

    @app.post("/api/positions/{pid}/exit")
    def exit_pos(pid: int, request: Request):
        guard(request)
        return ok_or_409(engine.exit_position(pid))

    @app.post("/api/kill")
    def kill(request: Request):
        guard(request)
        return {"ok": True, "closed": engine.kill()}

    @app.post("/api/resume")
    def resume(request: Request):
        guard(request)
        engine.resume()
        return {"ok": True}

    # ---- config ----
    @app.get("/api/config")
    def get_config(request: Request):
        guard(request)
        return {"config": engine.cfg.to_dict(), "defaults": StrategyConfig().to_dict(), "schema": SCHEMA,
                "choices": {k: list(v) for k, v in CHOICES.items()},
                "presets": {k: {"label": v["label"], "note": v["note"], "changes": v["changes"]} for k, v in PRESETS.items()}}

    @app.post("/api/config/preset")
    def apply_preset(body: PresetReq, request: Request):
        guard(request)
        if body.name not in PRESETS:
            raise HTTPException(404, "unknown preset")
        if engine.mode != "paper":
            raise HTTPException(409, "switch to PAPER before applying a preset")
        try:
            return {"ok": True, "config": engine.update_config(PRESETS[body.name]["changes"]).to_dict()}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.put("/api/config")
    def put_config(body: ConfigReq, request: Request):
        guard(request)
        try:
            return {"ok": True, "config": engine.update_config(body.changes).to_dict()}
        except ValueError as e:
            raise HTTPException(400, str(e))

    # ---- journal ----
    @app.get("/api/journal")
    def journal(request: Request, mode: str = "all"):
        guard(request)
        if mode not in ("paper", "live", "all"):
            raise HTTPException(400, "mode must be paper, live or all")
        closed = engine.store.closed_positions(None if mode == "all" else mode)
        return {"trades": list(reversed(closed))[:500], "groups": group_stats(closed),
                "pnl": pnl_report(closed), "signals": engine.store.signals(None, 300),
                "events": engine.store.events(80), "today": today(), "mode": mode}

    # ---- insights ----
    def _closed(mode):
        if mode not in ("paper", "live", "all"):
            raise HTTPException(400, "mode must be paper, live or all")
        return engine.store.closed_positions(None if mode == "all" else mode)

    @app.get("/api/slippage")
    def slippage(request: Request, mode: str = "all"):
        guard(request)
        return slippage_report(_closed(mode), engine.cfg.eq_slippage_pct) | {"mode": mode}

    @app.get("/api/watchlist")
    def watch(request: Request):
        guard(request)
        live = {}
        if engine.universe:
            for st in engine.universe.stocks.values():
                ltp = engine.ltp(st.token)
                if ltp:
                    live[st.sym] = (ltp, None)
        return watchlist(engine.store, engine.universe, today(), live) | {"nifty": engine.nifty_state()}

    daily_cache: dict = {}

    def _daily(mode: str, days: int):
        if not (1 <= days <= 60):
            raise HTTPException(400, "days must be 1–60")
        closed = _closed(mode)
        ds = recent_days(closed, engine.store, days, today())
        if not ds:
            return {"rows": [], "note": "no stored candles yet — download history first"}
        key = (mode, days, engine.store.candle_coverage()["last"], len(closed), str(engine.cfg.to_dict()))
        if key not in daily_cache:
            fetch = None
            if engine.kite is not None and engine.cfg.instrument == "OPT" and engine.cfg.opt_pricing == "kite":
                from .optreal import kite_fetcher
                fetch = kite_fetcher(engine.kite, settings.rate_per_sec)
            cfg = engine.cfg if fetch or engine.cfg.opt_pricing != "kite" else engine.cfg.updated({"opt_pricing": "modelled"})
            res = bt.run(engine.store, engine.universe, cfg, settings.charges, ds[0], ds[-1], settings.history_tf,
                         opt_fetch=fetch)
            daily_cache.clear()
            daily_cache[key] = {"rows": daily_check(closed, res["trades"], ds), "from": ds[0], "to": ds[-1],
                                "note": "Backtest = current live settings on stored Kite candles for the same days "
                                        "(history refreshes after each close, so today appears after 15:45)."
                                        + (" Option prices: REAL Kite candles." if cfg.instrument == "OPT" and cfg.opt_pricing == "kite"
                                           else " Option prices: MODELLED." if cfg.instrument == "OPT" else "")}
        return daily_cache[key]

    @app.get("/api/journal/daily")
    def journal_daily(request: Request, mode: str = "paper", days: int = 20):
        guard(request)
        return _daily(mode, days)

    @app.get("/api/journal/daily.csv")
    def journal_daily_csv(request: Request, mode: str = "paper", days: int = 20):
        guard(request)
        rows = _daily(mode, days)["rows"]
        buf = io.StringIO()
        if rows:
            w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="journal-{mode}-{days}d.csv"'})

    @app.get("/api/slippage.csv")
    def slippage_csv(request: Request, mode: str = "all"):
        guard(request)
        rows = slippage_report(_closed(mode), engine.cfg.eq_slippage_pct)["trades"]
        buf = io.StringIO()
        if rows:
            w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="slippage-{mode}.csv"'})

    # ---- history ----
    @app.get("/api/history")
    def hist(request: Request):
        guard(request)
        st = history.status() if history else {"state": "UNAVAILABLE"}
        return st | {"days": engine.store.candle_days()[-200:], "history_days": settings.history_days,
                     "tf": settings.history_tf, "universe": len(engine.universe.stocks) if engine.universe else 0,
                     "token_ok": engine.token_ok, "feed_state": engine.feed_status.get("state"),
                     "simulated": settings.feed == "sim"}

    @app.post("/api/history/download")
    def hist_start(request: Request):
        guard(request)
        if not engine.universe:
            raise HTTPException(409, "universe not loaded yet — needs today's Kite login")
        return ok_or_409(history.start(engine.kite, engine.universe.history_rows()))

    @app.post("/api/history/cancel")
    def hist_cancel(request: Request):
        guard(request)
        history.cancel()
        return {"ok": True}

    # ---- backtest ----
    @app.post("/api/backtest")
    def bt_start(body: BacktestReq, request: Request):
        guard(request)
        alerts = None
        try:
            if len(body.alerts_csv) > 5_000_000:
                raise ValueError("alert file too large (5 MB max)")
            if body.alert_side not in ("SHORT", "LONG"):
                raise ValueError("alert_side must be SHORT or LONG")
            start, end = body.start, body.end
            if body.alerts_csv.strip():
                alerts, _bad = parse_alerts(body.alerts_csv)
                start = start or alerts[0][0]
                end = end or alerts[-1][0]
            d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
            if d1 < d0:
                raise ValueError("end is before start")
            cfg = engine.cfg.updated(body.config)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return ok_or_409(backtests.start(cfg, start, end, body.name.strip()[:80], alerts, body.alert_side))

    @app.post("/api/backtest/alerts/preview")
    def bt_alerts_preview(body: BacktestReq, request: Request):
        guard(request)
        try:
            alerts, bad = parse_alerts(body.alerts_csv)
        except ValueError as e:
            raise HTTPException(400, str(e))
        firsts = {(d, s) for d, s, _ in alerts}
        return {"rows": len(alerts), "bad_rows": bad, "stocks": len({s for _, s, _ in alerts}),
                "stock_days": len(firsts), "from": alerts[0][0], "to": alerts[-1][0]}

    @app.get("/api/backtest")
    def bt_status(request: Request):
        guard(request)
        return backtests.status()

    @app.post("/api/backtest/cancel")
    def bt_cancel(request: Request):
        guard(request)
        backtests.cancel()
        return {"ok": True}

    @app.get("/api/runs")
    def runs(request: Request):
        guard(request)
        return {"runs": engine.store.runs()}

    @app.get("/api/runs/{rid}")
    def run(rid: int, request: Request):
        guard(request)
        r = engine.store.run(rid)
        if not r:
            raise HTTPException(404)
        return r

    @app.delete("/api/runs/{rid}")
    def run_delete(rid: int, request: Request):
        guard(request)
        engine.store.delete_run(rid)
        return {"ok": True}

    @app.get("/api/runs/{rid}/trades.csv")
    def run_csv(rid: int, request: Request):
        guard(request)
        r = engine.store.run(rid)
        if not r:
            raise HTTPException(404)
        rows = r["result"]["trades"]
        buf = io.StringIO()
        if rows:
            w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="backtest-{rid}-trades.csv"'})

    # ---- push ----
    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        if not authed(sock.cookies.get(COOKIE)):
            await sock.close(code=4401)
            return
        sym = sock.query_params.get("sym", "")
        seen, k = -1, 0
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(sock.receive_json(), timeout=1.0)
                    if "sym" in msg:
                        sym, seen = msg["sym"] or "", -1
                except asyncio.TimeoutError:
                    pass
                k += 1
                v = engine.version
                if v != seen or k % 5 == 0:
                    seen = v
                    payload = {"type": "update", "status": engine.status(), "scanner": engine.scanner()}
                    if sym:
                        payload["chart"] = engine.chart(sym)
                    await sock.send_json(payload)
        except WebSocketDisconnect:
            return
        except Exception:
            try:
                await sock.close()
            except Exception:
                pass

    return app
