"""Order-flow core: tick -> classified trades -> footprint bars, plus depth refill tracking.

Kite's tick feed is a stream of snapshots (LTP, last traded qty, cumulative day volume, 5-level depth),
not a full trade tape with aggressor flags. Aggressor side is therefore ESTIMATED per tick:
  * volume traded since the previous tick = cumulative volume difference
  * price >= previous best ask -> buyer-initiated; price <= previous best bid -> seller-initiated
  * otherwise the tick rule (up-tick buy, down-tick sell, unchanged keeps the previous side)
All of that volume is booked at the tick's LTP. The UI labels these numbers as estimated.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .config import IST


@dataclass
class Tick:
    token: int
    ts: datetime
    ltp: float
    volume: int                    # cumulative day volume
    bids: list = field(default_factory=list)   # [(price, qty, orders)] best first
    asks: list = field(default_factory=list)
    total_buy_qty: int = 0
    total_sell_qty: int = 0
    oi: int = 0
    last_qty: int = 0

    @property
    def best_bid(self):
        return self.bids[0][0] if self.bids and self.bids[0][0] > 0 else 0.0

    @property
    def best_ask(self):
        return self.asks[0][0] if self.asks and self.asks[0][0] > 0 else 0.0


@dataclass
class Trade:
    ts: datetime
    price: float
    qty: int
    side: str        # BUY (lifted ask) / SELL (hit bid)


class Classifier:
    def __init__(self):
        self.prev: Tick | None = None
        self.last_side = "BUY"

    def on_tick(self, t: Tick) -> Trade | None:
        p = self.prev
        self.prev = t
        if p is None or t.volume <= p.volume or t.ltp <= 0:
            return None
        qty = t.volume - p.volume
        if p.best_ask and t.ltp >= p.best_ask:
            side = "BUY"
        elif p.best_bid and t.ltp <= p.best_bid:
            side = "SELL"
        elif t.ltp > p.ltp:
            side = "BUY"
        elif t.ltp < p.ltp:
            side = "SELL"
        else:
            side = self.last_side
        self.last_side = side
        return Trade(t.ts, t.ltp, qty, side)


def row_of(price: float, row: float) -> float:
    return round(math.floor(price / row + 1e-9) * row, 4)


SESSION_OPEN = (9, 15)


def bar_start(ts: datetime, tf_min: int) -> datetime:
    ts = ts.astimezone(IST)
    open_ = ts.replace(hour=SESSION_OPEN[0], minute=SESSION_OPEN[1], second=0, microsecond=0)
    if ts < open_:
        return open_
    k = int((ts - open_).total_seconds() // (tf_min * 60))
    return open_ + timedelta(minutes=k * tf_min)


@dataclass
class Bar:
    start: datetime
    tf: int
    row: float
    open: float = 0.0
    high: float = 0.0
    low: float = 0.0
    close: float = 0.0
    volume: int = 0
    delta: int = 0
    cvd: int = 0                      # session cumulative delta at this bar's close
    oi_open: int = 0
    oi_close: int = 0
    cells: dict = field(default_factory=dict)       # row price -> [sell_vol(bid), buy_vol(ask)]
    refills: dict = field(default_factory=dict)     # row price -> [bid_refills, ask_refills]
    closed: bool = False

    def add(self, tr: Trade, cvd_before: int):
        if self.volume == 0:
            self.open = self.high = self.low = tr.price
        self.high, self.low, self.close = max(self.high, tr.price), min(self.low, tr.price), tr.price
        c = self.cells.setdefault(row_of(tr.price, self.row), [0, 0])
        if tr.side == "BUY":
            c[1] += tr.qty
            self.delta += tr.qty
        else:
            c[0] += tr.qty
            self.delta -= tr.qty
        self.volume += tr.qty
        self.cvd = cvd_before + tr.qty * (1 if tr.side == "BUY" else -1)

    # ---- derived ----
    def rows_sorted(self):
        return sorted(self.cells)

    def poc(self):
        return max(self.cells, key=lambda r: sum(self.cells[r])) if self.cells else None

    def mean_row_vol(self):
        return self.volume / len(self.cells) if self.cells else 0.0

    def imbalances(self, ratio: float, min_vol: int, min_frac: float = 0.0):
        """Diagonal imbalances: buy at row p if ask[p] >= ratio*bid[p-row]; sell at p if bid[p] >= ratio*ask[p+row].
        The aggressive side must also be >= min_frac × mean row volume: with ~1 s snapshot ticks a whole second of
        volume is booked to one side, so thin cells show huge ratios that are classification noise, not intent."""
        buy, sell = set(), set()
        min_vol = max(min_vol, min_frac * self.mean_row_vol())
        for p, (b, a) in self.cells.items():
            below = self.cells.get(round(p - self.row, 4))     # diagonal partner must exist (edge rows are skipped)
            above = self.cells.get(round(p + self.row, 4))
            if below is not None and a >= min_vol and a >= ratio * max(below[0], 1):
                buy.add(p)
            if above is not None and b >= min_vol and b >= ratio * max(above[1], 1):
                sell.add(p)
        return buy, sell

    def stacked(self, rows: set, n: int):
        """Longest run of consecutive rows in `rows`; returns (low, high) of the first run of length >= n."""
        run = []
        for p in sorted(rows):
            if run and abs(p - run[-1] - self.row) > 1e-6:
                if len(run) >= n:
                    return run[0], run[-1]
                run = []
            run.append(p)
        return (run[0], run[-1]) if len(run) >= n else None

    def to_dict(self, ratio: float = 3.0, min_vol: int = 1):
        bi, si = self.imbalances(ratio, min_vol)
        poc = self.poc()
        return {
            "t": self.start.isoformat(), "tf": self.tf, "row": self.row,
            "o": self.open, "h": self.high, "l": self.low, "c": self.close,
            "v": self.volume, "d": self.delta, "cvd": self.cvd, "oi": self.oi_close, "oi0": self.oi_open,
            "poc": poc, "closed": self.closed,
            "cells": [[p, b, a, 1 if p in bi else (-1 if p in si else 0),
                       *self.refills.get(p, [0, 0])] for p, (b, a) in sorted(self.cells.items(), reverse=True)],
        }


class BarBuilder:
    """Builds footprint bars for one instrument and timeframe. Bars close on the first trade of the next bar
    or when `roll(now)` is called past the bar end (so quiet instruments still close bars)."""

    def __init__(self, tf: int, row: float, keep: int = 400):
        self.tf, self.row, self.keep = tf, row, keep
        self.bars: list[Bar] = []
        self.cvd = 0
        self.session_day = None

    @property
    def live(self) -> Bar | None:
        return self.bars[-1] if self.bars and not self.bars[-1].closed else None

    def closed_bars(self):
        return [b for b in self.bars if b.closed]

    def _new_session(self, day):
        self.session_day, self.cvd = day, 0

    def roll(self, now: datetime) -> Bar | None:
        lb = self.live
        if lb and now >= lb.start + timedelta(minutes=self.tf):
            lb.closed = True
            return lb
        return None

    def on_trade(self, tr: Trade, oi: int = 0) -> Bar | None:
        """Returns the bar that just closed, if any."""
        closed = None
        day = tr.ts.astimezone(IST).date()
        if day != self.session_day:
            self._new_session(day)
        start = bar_start(tr.ts, self.tf)
        lb = self.live
        if lb is None or lb.start != start:
            if lb is not None:
                lb.closed = True
                closed = lb
            nb = Bar(start=start, tf=self.tf, row=self.row, oi_open=oi or (lb.oi_close if lb else 0))
            self.bars.append(nb)
            if len(self.bars) > self.keep:
                del self.bars[: len(self.bars) - self.keep]
            lb = nb
        lb.add(tr, self.cvd)
        self.cvd = lb.cvd
        if oi:
            lb.oi_close = oi
            lb.oi_open = lb.oi_open or oi
        return closed

    def note_refill(self, price: float, side: str):
        lb = self.live
        if lb is None:
            return
        r = lb.refills.setdefault(row_of(price, self.row), [0, 0])
        r[0 if side == "BID" else 1] += 1


class DepthTracker:
    """Detects refills: aggressive volume printed at the best bid (ask) and on the next snapshot the same price is
    still best with at least `keep_frac` of the previous size — passive orders absorbing the hits."""

    def __init__(self, keep_frac: float = 0.8):
        self.keep_frac = keep_frac
        self.prev: Tick | None = None

    def on_tick(self, t: Tick, trade: Trade | None):
        p, self.prev = self.prev, t
        out = []
        if p is None or trade is None:
            return out
        if trade.side == "SELL" and p.best_bid and abs(trade.price - p.best_bid) < 1e-9 and t.best_bid == p.best_bid:
            if t.bids[0][1] >= self.keep_frac * p.bids[0][1]:
                out.append((p.best_bid, "BID"))
        if trade.side == "BUY" and p.best_ask and abs(trade.price - p.best_ask) < 1e-9 and t.best_ask == p.best_ask:
            if t.asks[0][1] >= self.keep_frac * p.asks[0][1]:
                out.append((p.best_ask, "ASK"))
        return out
