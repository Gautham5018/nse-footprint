"""Process entry: engine + feed supervisor + history/backtest jobs + HTTP/WebSocket API (uvicorn app.main:app)."""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .api import build_app
from .backtest import BacktestJob
from .config import IST, settings
from .engine import Engine
from .feeds import KiteFeed, SimFeed, nta_token, sim_universe
from .history import KITE_INTERVAL, HistoryJob, _iso, shared_limiter
from .instruments import Universe
from .store import Store
from .strategy import Bar

log = logging.getLogger("main")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
UNIVERSE_FILE = Path(settings.data_dir) / "universe.json"


class Supervisor:
    """Keeps the right feed running. For FEED=kite: waits for today's Kite token (from the trading agent's DB or
    FP_KITE_ACCESS_TOKEN), loads the F&O universe from the instrument master, warms up today's candles, starts the
    WebSocket, and refreshes the backtest history after the close."""

    def __init__(self, engine: Engine, history: HistoryJob):
        self.e, self.history = engine, history
        self.feed = None
        self.token = None
        self.started_once = False
        self.started_at = datetime.now(IST)
        self._stop = False

    def status(self, state, note=""):
        self.e.feed_status = {"state": state, "note": note, "feed": settings.feed, "at": datetime.now(IST).isoformat()}
        log.info("feed %s %s", state, note)

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="supervisor").start()
        threading.Thread(target=self._housekeeping, daemon=True, name="housekeeping").start()

    def _housekeeping(self):
        while not self._stop:
            try:
                self.e.housekeeping()
            except Exception:
                log.exception("housekeeping")
            time.sleep(1)

    def _loop(self):
        if settings.feed == "sim":
            u = sim_universe()
            self.e.set_universe(u)
            self.feed = SimFeed(u, self.e.on_ticks, self.status, speed=float(os.getenv("FP_SIM_SPEED", "60")))
            self.e.clock = self.feed.clock
            self.e.feed = self.feed
            self.feed.start()
            return
        cached = Universe.load(UNIVERSE_FILE)
        if cached:
            self.e.set_universe(cached)
        while not self._stop:
            try:
                tok = settings.kite_access_token or nta_token(settings.nta_database_url)
            except Exception as e:
                tok = None
                self.status("TOKEN_ERROR", type(e).__name__)
            if not tok:
                self.e.token_ok = False
                if self.feed:
                    self.feed.stop()
                    self.feed = None
                self.status("WAITING_FOR_KITE_LOGIN", "Log in to Kite in the trading agent; this app picks it up automatically.")
                self.token = None
            elif tok != self.token:
                self._start_kite(tok)
            else:
                self._watchdog()
                self._after_close_history()
            time.sleep(20)

    def _after_close_history(self):
        """First run: download the backtest history right away. Then: refresh it after each close."""
        if not self.e.universe or self.history.running():
            return
        syms = self.e.universe.history_rows()
        if not self.e.store.candle_coverage()["candles"] and not self.e.store.get("history_first_started"):
            if self.history.start(self.e.kite, syms)[0]:
                self.e.store.set("history_first_started", True)
            return
        now = datetime.now(IST)
        if now.weekday() < 5 and now.strftime("%H:%M") >= "15:45" and self.e.store.get("history_auto_day") != now.date().isoformat():
            ok, _ = self.history.start(self.e.kite, syms)
            if ok:
                self.e.store.set("history_auto_day", now.date().isoformat())

    def _watchdog(self, stale_after=180):
        now = datetime.now(IST)
        if now.weekday() >= 5 or not ("09:16" <= now.strftime("%H:%M") < "15:29") or self.e.warming:
            return
        last = self.e.last_tick
        since = (now - last).total_seconds() if last else (now - self.started_at).total_seconds()
        if since < stale_after:
            return
        log.warning("watchdog: no ticks for %.0fs during market hours — restarting", since)
        self.e.store.event("WATCHDOG_RESTART", feed=self.e.feed_status.get("state"))
        if self.feed:
            self.feed.stop()
        os._exit(3)

    def _warmup(self, kite):
        """Process started after 09:15: rebuild today's 1-minute candles from Kite history (rate-limited)."""
        now = datetime.now(IST)
        if now.weekday() >= 5 or now.strftime("%H:%M") < "09:16":
            return
        rl = shared_limiter(settings.rate_per_sec)
        start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        out = {}
        stocks = list(self.e.stocks.values())
        for i, st in enumerate(stocks):
            self.status("WARMING_UP", f"today's candles {i + 1}/{len(stocks)}")
            rl.wait()
            try:
                rows = kite.historical_data(st.token, start.replace(tzinfo=None), now.replace(tzinfo=None), KITE_INTERVAL[1])
            except Exception as e:
                log.warning("warm-up %s: %s", st.sym, e)
                continue
            bars = []
            for r in rows:
                t = datetime.fromisoformat(_iso(r["date"])).replace(tzinfo=IST)
                if t + timedelta(minutes=1) <= datetime.now(IST):
                    bars.append(Bar(t, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r["volume"])))
            out[st.sym] = bars
        self.e.warmup(out)
        u = self.e.universe
        if u and u.index_token:                 # NIFTY 50 1-minute candles so far (NIFTY gate, header)
            rl.wait()
            try:
                rows = kite.historical_data(u.index_token, start.replace(tzinfo=None), now.replace(tzinfo=None), KITE_INTERVAL[1])
                bars = [Bar(t, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), 0.0)
                        for r in rows if (t := datetime.fromisoformat(_iso(r["date"])).replace(tzinfo=IST))
                        + timedelta(minutes=1) <= datetime.now(IST)]
                self.e.warmup_index(bars)
            except Exception as e:
                log.warning("warm-up NIFTY: %s", e)

    def _start_kite(self, tok):
        from kiteconnect import KiteConnect
        if self.started_once:
            # KiteTicker runs on Twisted's reactor, which cannot be restarted inside one process: a new day's token
            # needs a fresh process. Docker (restart: unless-stopped) starts us again.
            log.warning("new Kite session — restarting the process to open a fresh ticker")
            if self.feed:
                self.feed.stop()
            os._exit(3)
        try:
            kite = KiteConnect(api_key=settings.kite_api_key)
            kite.set_access_token(tok)
            self.status("LOADING_INSTRUMENTS")
            today = datetime.now(IST).date()
            u = Universe.from_masters(kite.instruments("NFO"), kite.instruments("NSE"), today)
            if not u.stocks:
                raise RuntimeError("no F&O stocks found in the instrument master")
            u.save(UNIVERSE_FILE)
            self.e.set_universe(u)
            self.e.attach_live(kite)
            self.e.token_ok = True
            self._warmup(kite)
            toks = list(self.e.stocks) + ([u.index_token] if u.index_token else [])
            self.feed = KiteFeed(settings.kite_api_key, tok, toks, self.e.on_ticks, self.status, settings.stock_depth)
            for t in self.e.opt_tokens:
                self.feed.full.add(t)
            self.e.feed = self.feed
            self.feed.start()
            self.started_once = True
            self.token = tok
        except Exception as e:
            log.exception("kite start failed")
            self.e.token_ok = False
            self.status("KITE_ERROR", f"{type(e).__name__}: {e}"[:200])


store = Store(str(Path(settings.data_dir) / "pocbreak.db"))
engine = Engine(settings, store)
history = HistoryJob(store, settings)
backtests = BacktestJob(store, settings, lambda: engine.universe, lambda: engine.kite)
supervisor = Supervisor(engine, history)
app = build_app(engine, settings, history, backtests, on_startup=supervisor.start)
