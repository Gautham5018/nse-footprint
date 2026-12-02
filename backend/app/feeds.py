"""Tick sources.

* KiteFeed   — live Kite WebSocket in FULL mode (5-level depth, volume, OI). One connection for all instruments.
* ReplayFeed — replays ticks recorded by TickRecorder (real data) at N× speed; the engine clock follows replay time.
* SimFeed    — SIMULATED ticks for after-hours UI testing only. Never real data; the UI shows a SIMULATED banner.
"""
from __future__ import annotations

import logging
import random
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .config import IST
from .flow import Tick
from .instruments import Inst

log = logging.getLogger("feeds")


def _ts(x):
    """Kite's ticker builds timestamps with datetime.fromtimestamp(), i.e. NAIVE in the process's local clock
    (UTC in the container). astimezone() interprets a naive value as local time, so this is correct for any TZ."""
    if isinstance(x, datetime):
        return x.astimezone(IST)
    return datetime.now(IST)


def parse_kite(raw: dict) -> Tick:
    d = raw.get("depth") or {}
    bids = [(float(x["price"]), int(x["quantity"]), int(x.get("orders", 0))) for x in d.get("buy", []) if x.get("price")]
    asks = [(float(x["price"]), int(x["quantity"]), int(x.get("orders", 0))) for x in d.get("sell", []) if x.get("price")]
    return Tick(token=int(raw["instrument_token"]), ts=_ts(raw.get("exchange_timestamp") or raw.get("last_trade_time")),
                ltp=float(raw.get("last_price") or 0), volume=int(raw.get("volume_traded") or 0), bids=bids, asks=asks,
                total_buy_qty=int(raw.get("total_buy_quantity") or 0), total_sell_qty=int(raw.get("total_sell_quantity") or 0),
                oi=int(raw.get("oi") or 0), last_qty=int(raw.get("last_traded_quantity") or 0))


class KiteFeed:
    def __init__(self, api_key, access_token, tokens, on_ticks, on_status):
        from kiteconnect import KiteTicker
        self.tokens, self.on_ticks_cb, self.on_status = list(tokens), on_ticks, on_status
        self.kws = KiteTicker(api_key, access_token, reconnect=True, reconnect_max_tries=300, reconnect_max_delay=30)
        self.kws.on_connect = self._connect
        self.kws.on_ticks = lambda ws, ticks: self.on_ticks_cb([parse_kite(t) for t in ticks])
        self.kws.on_close = lambda ws, code, reason: on_status("DISCONNECTED", f"{code} {reason}")
        self.kws.on_error = lambda ws, code, reason: on_status("ERROR", f"{code} {reason}")
        self.kws.on_reconnect = lambda ws, n: on_status("RECONNECTING", f"attempt {n}")
        self.kws.on_noreconnect = lambda ws: on_status("STOPPED", "reconnect attempts exhausted")

    def _connect(self, ws, resp):
        ws.subscribe(self.tokens)
        ws.set_mode(ws.MODE_FULL, self.tokens)
        self.on_status("STREAMING", f"{len(self.tokens)} instruments")

    def start(self):
        self.kws.connect(threaded=True)

    def stop(self):
        try:
            self.kws.close()
        except Exception:
            pass


class ReplayFeed:
    def __init__(self, root, day, speed, on_ticks, on_status):
        self.root, self.day, self.speed, self.cb, self.on_status = Path(root), day, speed, on_ticks, on_status
        self.now = datetime.now(IST)
        self._stop = False

    def clock(self):
        return self.now

    def _run(self):
        from .backtest import iter_ticks
        self.on_status("REPLAY", f"{self.day} at {self.speed:g}×")
        t0 = w0 = None
        n = 0
        for t in iter_ticks(str(self.root.parent), self.day):
            if self._stop:
                return
            if t0 is None:
                t0, w0 = t.ts, time.time()
            wait = (t.ts - t0).total_seconds() / self.speed - (time.time() - w0)
            if wait > 0:
                time.sleep(min(wait, 2))
            self.now = t.ts
            self.cb([t])
            n += 1
        self.on_status("REPLAY_DONE" if n else "ERROR", f"{self.day}: {n:,} ticks" if n else f"no recorded ticks for {self.day}")

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="replay").start()

    def stop(self):
        self._stop = True


class SimFeed:
    """Random-walk book with occasional scripted absorption/initiative episodes so every panel has something to show.
    Runs from 09:15 'sim time' at `speed`× real time. SIMULATED — not market data."""

    def __init__(self, insts, on_ticks, on_status, speed=20.0, seed=7):
        self.insts, self.cb, self.on_status, self.speed = insts, on_ticks, on_status, speed
        self.rng = random.Random(seed)
        self.now = datetime.now(IST).replace(hour=9, minute=15, second=0, microsecond=0)
        self._stop = False
        base = {"FUT": 24200.0}
        self.state = {i.token: {"px": (base["FUT"] if "NIFTY FUT" == i.name else 52000.0 if i.kind == "FUT" else 1000.0 + 300 * k),
                                "vol": 0, "oi": 10_000_000 if i.kind == "FUT" else 0, "mode": 0, "left": 0}
                      for k, i in enumerate(insts)}

    def clock(self):
        return self.now

    def _step(self, inst):
        s, r, tick = self.state[inst.token], self.rng, inst.tick_size
        step = inst.row / 5
        if s["left"] <= 0:
            s["mode"] = r.choice([0, 0, 0, 1, -1, 2, -2])   # 0 drift, ±1 trend, ±2 absorption episode
            s["left"] = r.randint(80, 300)
        s["left"] -= 1
        m = s["mode"]
        bias = {0: 0, 1: 0.12, -1: -0.12, 2: -0.05, -2: 0.05}[m]
        move = r.choice([-1, 0, 1]) + (1 if r.random() < abs(bias) else 0) * (1 if bias > 0 else -1)
        if m == 2 and s.get("floor") is None:
            s["floor"] = s["px"] - 2 * inst.row
        if m == -2 and s.get("cap") is None:
            s["cap"] = s["px"] + 2 * inst.row
        if m != 2:
            s["floor"] = None
        if m != -2:
            s["cap"] = None
        px = round(round((s["px"] + move * step) / tick) * tick, 2)
        if s.get("floor") is not None:
            px = max(px, s["floor"])
        if s.get("cap") is not None:
            px = min(px, s["cap"])
        s["px"] = px
        q = r.randint(1, 8) * (inst.lot_size if inst.kind == "FUT" else 25)
        if m in (2, -2) and r.random() < 0.5:
            q *= 3
        s["vol"] += q
        s["oi"] += r.randint(-300, 300) * (1 if inst.kind == "FUT" else 0)
        spread = tick if inst.kind == "EQ" else max(tick, round(inst.row / 10 / tick) * tick)
        bid, ask = (px, px + spread) if move <= 0 else (px - spread, px)   # trade prints at the bid or the ask
        bid, ask = round(round(bid / tick) * tick, 2), round(round(ask / tick) * tick, 2)
        big = 6 if m in (2, -2) else 1
        bids = [(round(bid - k * tick * 2, 2), r.randint(1, 20) * 75 * (big if k == 0 and m == 2 else 1), r.randint(1, 30)) for k in range(5)]
        asks = [(round(ask + k * tick * 2, 2), r.randint(1, 20) * 75 * (big if k == 0 and m == -2 else 1), r.randint(1, 30)) for k in range(5)]
        return Tick(inst.token, self.now, px, s["vol"], bids, asks, sum(b[1] for b in bids) * 40, sum(a[1] for a in asks) * 40, s["oi"], q)

    def _run(self):
        self.on_status("SIMULATED", f"{self.speed:g}× synthetic ticks — not market data")
        end = self.now.replace(hour=15, minute=30)
        while not self._stop and self.now < end:
            self.now += timedelta(seconds=1)
            self.cb([self._step(i) for i in self.insts])
            time.sleep(1 / self.speed)
        self.on_status("SIM_DONE", "session ended")

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="sim").start()

    def stop(self):
        self._stop = True


def nta_token(url: str) -> str | None:
    """Read today's Kite access token from nse-trading-agent's database (read-only)."""
    if not url:
        return None
    from sqlalchemy import create_engine, text
    import json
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


def sim_instruments():
    """SIMULATED instruments for FEED=sim and tests (exchange SIM, not real contract specs)."""
    return [Inst("NIFTY FUT", 900001, "SIM", "NIFTY-SIM", "FUT", 50, 0.1, 5.0),
            Inst("BANKNIFTY FUT", 900002, "SIM", "BANKNIFTY-SIM", "FUT", 30, 0.2, 10.0),
            Inst("RELIANCE", 900003, "SIM", "RELIANCE-SIM", "EQ", 1, 0.1, 0.5),
            Inst("HDFCBANK", 900004, "SIM", "HDFCBANK-SIM", "EQ", 1, 0.1, 0.5)]
