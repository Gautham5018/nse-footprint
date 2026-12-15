"""Tick sources.

* KiteFeed — live Kite WebSocket. Stocks and NIFTY 50 in FULL mode (LTP, volume, best bid/ask for paper fills and the
  slippage tracker; QUOTE mode if FP_STOCK_DEPTH=0), option legs of open trades in FULL mode. One connection, up to
  Kite's 3000 instruments.
* SimFeed  — SIMULATED ticks for after-hours UI testing only. Never real data; the UI shows a SIMULATED banner.
"""
from __future__ import annotations

import json
import logging
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import IST
from .instruments import Opt, Stock, Universe

log = logging.getLogger("feeds")


@dataclass
class Tick:
    token: int
    ts: datetime
    ltp: float
    volume: float          # cumulative for the day
    bid: float = 0.0
    ask: float = 0.0


def _ts(x):
    """Kite builds timestamps with datetime.fromtimestamp(): NAIVE in the container's local clock (UTC).
    astimezone() treats a naive value as local time, so this is right for any TZ."""
    if isinstance(x, datetime):
        return x.astimezone(IST)
    return datetime.now(IST)


def parse_kite(raw: dict) -> Tick:
    d = raw.get("depth") or {}
    bids = [x for x in d.get("buy", []) if x.get("price")]
    asks = [x for x in d.get("sell", []) if x.get("price")]
    return Tick(int(raw["instrument_token"]), _ts(raw.get("exchange_timestamp") or raw.get("last_trade_time")),
                float(raw.get("last_price") or 0), float(raw.get("volume_traded") or 0),
                float(bids[0]["price"]) if bids else 0.0, float(asks[0]["price"]) if asks else 0.0)


class KiteFeed:
    def __init__(self, api_key, access_token, tokens, on_ticks, on_status, depth: bool = True):
        from kiteconnect import KiteTicker
        self.tokens, self.full, self.on_ticks_cb, self.on_status = list(tokens), set(), on_ticks, on_status
        self.depth = depth          # FULL mode for stocks: best bid/ask for paper fills and the slippage tracker
        self.ws = None
        self.kws = KiteTicker(api_key, access_token, reconnect=True, reconnect_max_tries=300, reconnect_max_delay=30)
        self.kws.on_connect = self._connect
        self.kws.on_ticks = lambda ws, ticks: self.on_ticks_cb([parse_kite(t) for t in ticks])
        self.kws.on_close = lambda ws, code, reason: on_status("DISCONNECTED", f"{code} {reason}")
        self.kws.on_error = lambda ws, code, reason: on_status("ERROR", f"{code} {reason}")
        self.kws.on_reconnect = lambda ws, n: on_status("RECONNECTING", f"attempt {n}")
        self.kws.on_noreconnect = lambda ws: on_status("STOPPED", "reconnect attempts exhausted")

    def _connect(self, ws, resp):
        self.ws = ws
        ws.subscribe(self.tokens)
        ws.set_mode(ws.MODE_FULL if self.depth else ws.MODE_QUOTE, self.tokens)
        if self.full:
            ws.subscribe(list(self.full))
            ws.set_mode(ws.MODE_FULL, list(self.full))
        self.on_status("STREAMING", f"{len(self.tokens)} stocks")

    def add_full(self, token: int):
        """Stream an option leg with depth (open trade)."""
        self.full.add(token)
        if self.ws:
            try:
                self.ws.subscribe([token])
                self.ws.set_mode(self.ws.MODE_FULL, [token])
            except Exception:
                log.exception("subscribe %s", token)

    def start(self):
        self.kws.connect(threaded=True)

    def stop(self):
        try:
            self.kws.close()
        except Exception:
            pass


class SimFeed:
    """Random walk with scripted 'early drop then reclaim' and 'early pop then fade' days so the scanner and signals
    have something to show. Runs from 09:15 sim time at `speed`× real time. SIMULATED — not market data."""

    def __init__(self, universe: Universe, on_ticks, on_status, speed=30.0, seed=11):
        self.u, self.cb, self.on_status, self.speed = universe, on_ticks, on_status, speed
        self.rng = random.Random(seed)
        self.now = datetime.now(IST).replace(hour=9, minute=15, second=0, microsecond=0)
        self._stop = False
        self.full: set[int] = set()
        self.state = {}
        for k, s in enumerate(universe.stocks.values()):
            pattern = ("dip", "pop", "drift")[k % 3]
            self.state[s.token] = {"px": 500.0 + 250 * k, "vol": 0.0, "pattern": pattern, "o": 500.0 + 250 * k}

    def clock(self):
        return self.now

    def add_full(self, token):
        self.full.add(token)

    def quote(self, token):
        """SIMULATED option quote (intrinsic + 2% of spot), only for FEED=sim."""
        for s in self.u.stocks.values():
            for o in s.options:
                if o.token == token:
                    spot = self.state[s.token]["px"]
                    intrinsic = max(spot - o.strike, 0) if o.kind == "CE" else max(o.strike - spot, 0)
                    p = round(intrinsic + spot * 0.02, 2)
                    return (p - 0.1, p + 0.1, p)
        return (0.0, 0.0, 0.0)

    def _target(self, st, mins):
        o = st["o"]
        if st["pattern"] == "dip":
            return o * (1 - 0.022 * min(mins, 25) / 25) if mins < 25 else o * (0.978 + 0.03 * min(mins - 25, 90) / 90)
        if st["pattern"] == "pop":
            return o * (1 + 0.022 * min(mins, 25) / 25) if mins < 25 else o * (1.022 - 0.03 * min(mins - 25, 90) / 90)
        return o

    def _run(self):
        self.on_status("SIMULATED", f"{self.speed:g}× synthetic ticks — not market data")
        end = self.now.replace(hour=15, minute=30)
        opts = {o.token: (o, s) for s in self.u.stocks.values() for o in s.options}
        while not self._stop and self.now < end:
            self.now += timedelta(seconds=5)
            mins = (self.now - self.now.replace(hour=9, minute=15)).total_seconds() / 60
            ticks = []
            for s in self.u.stocks.values():
                st = self.state[s.token]
                tgt = self._target(st, mins)
                st["px"] = max(1.0, st["px"] + (tgt - st["px"]) * 0.08 + self.rng.gauss(0, st["o"] * 0.0006))
                st["vol"] += self.rng.randint(200, 2000) * (3 if mins < 30 else 1)
                px = round(round(st["px"] / s.tick_size) * s.tick_size, 2)
                ticks.append(Tick(s.token, self.now, px, st["vol"], px - s.tick_size, px + s.tick_size))
            if self.u.index_token:          # SIMULATED index: 20000 × average move of the simulated stocks
                avg = sum(self.state[s.token]["px"] / self.state[s.token]["o"] for s in self.u.stocks.values()) / len(self.u.stocks)
                ix = round(20000 * avg, 2)
                ticks.append(Tick(self.u.index_token, self.now, ix, 0, 0.0, 0.0))
            for tok in list(self.full):
                if tok in opts:
                    bid, ask, prem = self.quote(tok)
                    ticks.append(Tick(tok, self.now, prem, 0, bid, ask))
            self.cb(ticks)
            time.sleep(5 / self.speed)
        self.on_status("SIM_DONE", "session ended")

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="sim").start()

    def stop(self):
        self._stop = True


def sim_universe() -> Universe:
    """SIMULATED stocks and option chains for FEED=sim and tests (exchange SIM, not real contract specs)."""
    today = datetime.now(IST).date()
    exp = (today + timedelta(days=20)).isoformat()
    stocks = {}
    for k, name in enumerate(["SIMA", "SIMB", "SIMC", "SIMD", "SIME", "SIMF"]):
        px = 500.0 + 250 * k
        step = 10.0 if px < 1000 else 20.0
        opts = []
        for j in range(-10, 11):
            K = round(px / step) * step + j * step
            for kind in ("CE", "PE"):
                opts.append(Opt(f"{name}{int(K)}{kind}", 800000 + k * 100 + (j + 10) * 2 + (kind == "PE"), exp, K, kind, 500, 0.05))
        stocks[name] = Stock(name, 900001 + k, 0.05, 500, opts)
    return Universe(stocks, today.isoformat(), SIM_INDEX_TOKEN)


SIM_INDEX_TOKEN = 900100


def nta_token(url: str) -> str | None:
    """Read today's Kite access token from nse-trading-agent's database (read-only)."""
    if not url:
        return None
    from sqlalchemy import create_engine, text
    eng = create_engine(url, pool_pre_ping=True)
    with eng.connect() as c:
        row = c.execute(text("SELECT value FROM kv WHERE key='kite_session'")).fetchone()
    eng.dispose()
    if not row:
        return None
    v = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    if v.get("valid_for") == datetime.now(IST).date().isoformat():
        return v.get("access_token")
    return None
