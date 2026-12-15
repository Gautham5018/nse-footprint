"""Historical candle cache for backtests (real Kite data only).

Downloads `history_tf`-minute candles for every stock in the universe over the last `history_days` days, plus daily
closes (for the realised volatility used by modelled option prices). Kite allows 100 days of 5-minute data per call
and 3 calls a second, so the job fetches in chunks, rate-limited, and is incremental: later runs only fetch candles
after the last one stored. Candle times are stored as IST 'YYYY-MM-DDTHH:MM:SS'.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta

from .config import IST

log = logging.getLogger("history")
CHUNK_DAYS = {1: 55, 3: 95, 5: 95, 15: 190}
KITE_INTERVAL = {1: "minute", 3: "3minute", 5: "5minute", 15: "15minute"}


def _iso(d) -> str:
    if isinstance(d, datetime):
        d = d.astimezone(IST) if d.tzinfo else d
        return d.strftime("%Y-%m-%dT%H:%M:%S")
    return str(d)[:19].replace(" ", "T")


class RateLimiter:
    def __init__(self, per_sec: float):
        self.gap, self.last = 1.0 / per_sec, 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            dt = self.last + self.gap - time.monotonic()
            if dt > 0:
                time.sleep(dt)
            self.last = time.monotonic()


_shared: dict[float, RateLimiter] = {}


def shared_limiter(per_sec: float) -> RateLimiter:
    """One limiter per process for every Kite historical-data call (warm-up and downloads share Kite's 3/s)."""
    if per_sec not in _shared:
        _shared[per_sec] = RateLimiter(per_sec)
    return _shared[per_sec]


class HistoryJob:
    def __init__(self, store, settings):
        self.store, self.s = store, settings
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.rl = shared_limiter(settings.rate_per_sec)

    def status(self) -> dict:
        return self.store.get("history_status", {"state": "IDLE"}) | {"coverage": self.store.candle_coverage()}

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, kite, symbols: list[tuple]) -> tuple[bool, str]:
        """symbols: (sym, token) or (sym, token, near-month future token or 0). Index rows use their index token."""
        if self.running():
            return False, "download already running"
        if kite is None:
            return False, "no Kite session today — log in to Kite in the trading agent first"
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._run, args=(kite, symbols), daemon=True, name="history")
        self.thread.start()
        return True, "started"

    def cancel(self):
        self.stop_flag.set()

    def _call(self, kite, token, a, b, interval):
        for attempt in range(4):
            self.rl.wait()
            try:
                return kite.historical_data(token, a, b, interval)
            except Exception as e:                       # network blips / 429: back off and retry
                msg = str(e)
                if "Too many" in msg or "429" in msg or attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        return []

    def _call_oi(self, kite, token, a, b):
        for attempt in range(3):
            self.rl.wait()
            try:
                return kite.historical_data(token, a, b, "day", continuous=False, oi=True)
            except Exception:
                time.sleep(1.5 * (attempt + 1))
        return []

    def _run(self, kite, symbols):
        tf = self.s.history_tf
        now = datetime.now(IST)
        start_all = (now - timedelta(days=self.s.history_days)).replace(hour=9, minute=0, second=0, microsecond=0)
        n, errors, added = len(symbols), 0, 0
        st = {"state": "RUNNING", "done": 0, "total": n, "errors": 0, "started": now.isoformat(), "sym": ""}
        self.store.set("history_status", st)
        for i, row in enumerate(symbols):
            sym, token = row[0], row[1]
            fut = row[2] if len(row) > 2 else 0
            if self.stop_flag.is_set():
                break
            st.update(done=i, sym=sym)
            if i % 5 == 0:
                self.store.set("history_status", st)
            try:
                last = self.store.last_candle(sym)
                a = datetime.fromisoformat(last).replace(tzinfo=IST) + timedelta(minutes=tf) if last else start_all
                a = max(a, start_all)
                while a < now and not self.stop_flag.is_set():
                    b = min(a + timedelta(days=CHUNK_DAYS[tf]), now)
                    rows = self._call(kite, token, a.replace(tzinfo=None), b.replace(tzinfo=None), KITE_INTERVAL[tf])
                    out = [(_iso(r["date"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
                            float(r["volume"])) for r in rows]
                    # drop the still-forming candle during market hours
                    out = [r for r in out if datetime.fromisoformat(r[0]).replace(tzinfo=IST) + timedelta(minutes=tf) <= now]
                    if out:
                        self.store.save_candles(sym, out)
                        added += len(out)
                    a = b + timedelta(minutes=1)
                d0 = date.today() - timedelta(days=self.s.history_days + 60)
                drows = self._call(kite, token, d0, date.today(), "day")
                self.store.save_daily(sym, [(_iso(r["date"])[:10], float(r["close"])) for r in drows])
                self.store.save_daily_ohlc(sym, [(_iso(r["date"])[:10], float(r["open"]), float(r["high"]), float(r["low"]),
                                                  float(r["close"]), float(r.get("volume") or 0)) for r in drows])
                if fut:
                    frows = self._call_oi(kite, fut, date.today() - timedelta(days=20), date.today())
                    self.store.save_fut_daily(sym, [(_iso(r["date"])[:10], float(r["close"]), float(r.get("oi") or 0))
                                                    for r in frows])
            except Exception as e:
                errors += 1
                st["errors"] = errors
                st["last_error"] = f"{sym}: {type(e).__name__}: {e}"[:200]
                log.warning("history %s failed: %s", sym, e)
        keep_from = (now - timedelta(days=self.s.history_days + 7)).strftime("%Y-%m-%dT00:00:00")
        self.store.x("DELETE FROM candles WHERE t<?", (keep_from,))
        st.update(state="CANCELLED" if self.stop_flag.is_set() else "DONE", done=n, sym="", added=added,
                  finished=datetime.now(IST).isoformat())
        self.store.set("history_status", st)
        self.store.event("HISTORY_" + st["state"], added=added, errors=errors)
