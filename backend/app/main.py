"""Process entry: engine + feed supervisor + HTTP/WebSocket API in one process (uvicorn app.main:app)."""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from .api import build_app
from .config import IST, settings
from .engine import Engine
from .feeds import KiteFeed, ReplayFeed, SimFeed, nta_token
from .instruments import Inst, resolve
from .store import Store, TickRecorder

log = logging.getLogger("main")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def sim_instruments():
    return [Inst("NIFTY FUT", 900001, "SIM", "NIFTY-SIM", "FUT", 50, 0.1, 5.0),
            Inst("BANKNIFTY FUT", 900002, "SIM", "BANKNIFTY-SIM", "FUT", 30, 0.2, 10.0),
            Inst("RELIANCE", 900003, "SIM", "RELIANCE-SIM", "EQ", 1, 0.1, 0.5),
            Inst("HDFCBANK", 900004, "SIM", "HDFCBANK-SIM", "EQ", 1, 0.1, 0.5)]


class Supervisor:
    """Keeps the right feed running. For FEED=kite: waits for today's Kite token (from the trading agent's DB or
    FP_KITE_ACCESS_TOKEN), resolves instruments from the master, starts the WebSocket, restarts on token change."""

    def __init__(self, engine: Engine):
        self.e = engine
        self.feed = None
        self.token = None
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
            insts = sim_instruments()
            self.e.set_instruments(insts)
            self.feed = SimFeed(insts, self.e.on_ticks, self.status)
            self.e.clock = self.feed.clock
            self.feed.start()
            return
        if settings.feed == "replay":
            f = Path(settings.data_dir) / f"instruments-{settings.replay_date}.json"
            insts = [Inst(**d) for d in json.loads(f.read_text())] if f.exists() else []
            self.e.set_instruments(insts)
            self.feed = ReplayFeed(Path(settings.data_dir) / "ticks", settings.replay_date, settings.replay_speed,
                                   self.e.on_ticks, self.status)
            self.e.clock = self.feed.clock
            self.feed.start()
            return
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
            time.sleep(20)

    def _start_kite(self, tok):
        from kiteconnect import KiteConnect
        try:
            if self.feed:
                self.feed.stop()
            kite = KiteConnect(api_key=settings.kite_api_key)
            kite.set_access_token(tok)
            self.status("LOADING_INSTRUMENTS")
            nfo, nse = kite.instruments("NFO"), kite.instruments("NSE")
            today = datetime.now(IST).date()
            pre = resolve(nfo, nse, settings.index_futures, settings.stocks, {}, settings.row_size_override, today)
            ltp = {v["instrument_token"]: v["last_price"] for v in kite.ltp([f"{i.exchange}:{i.tradingsymbol}" for i in pre]).values()}
            insts = resolve(nfo, nse, settings.index_futures, settings.stocks, ltp, settings.row_size_override, today)
            Path(settings.data_dir).mkdir(parents=True, exist_ok=True)
            (Path(settings.data_dir) / f"instruments-{today.isoformat()}.json").write_text(json.dumps([i.to_dict() for i in insts]))
            self.e.set_instruments(insts)
            self.e.attach_live(kite)
            self.e.token_ok = True
            self.feed = KiteFeed(settings.kite_api_key, tok, [i.token for i in insts], self.e.on_ticks, self.status)
            self.feed.start()
            self.token = tok
        except Exception as e:
            log.exception("kite start failed")
            self.e.token_ok = False
            self.status("KITE_ERROR", f"{type(e).__name__}: {e}"[:200])


store = Store(str(Path(settings.data_dir) / "footprint.db"))
recorder = TickRecorder(str(Path(settings.data_dir) / "ticks")) if settings.feed == "kite" else None
engine = Engine(settings, store, recorder)
supervisor = Supervisor(engine)
app = build_app(engine, settings, on_startup=supervisor.start)
