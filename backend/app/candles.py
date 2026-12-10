"""Live candle building from Kite ticks.

Kite ticks carry the day's cumulative traded volume; a candle's volume is the increase across it. Candles are
anchored at 09:15 like the exchange's, and a candle closes either when a tick of the next bucket arrives or, for
quiet stocks, when the housekeeping clock passes the bucket end plus a short grace period.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .strategy import Bar


def bucket_start(ts: datetime, tf: int) -> datetime:
    mins = (ts.hour * 60 + ts.minute) - (9 * 60 + 15)
    base = ts.replace(hour=9, minute=15, second=0, microsecond=0)
    return base + timedelta(minutes=max(mins, 0) // tf * tf)


class CandleBuilder:
    def __init__(self, tf: int):
        self.tf = tf
        self.cur: Bar | None = None
        self.last_cum: float | None = None
        self.day = None
        self.closed_upto: datetime | None = None     # start of the last candle handed out

    def on_tick(self, ts: datetime, ltp: float, cum_vol: float) -> list[Bar]:
        """Returns candles closed by this tick (0 or 1)."""
        if (ts.hour, ts.minute) < (9, 15) or (ts.hour, ts.minute) >= (15, 30) or ltp <= 0:
            return []
        out = []
        if self.day != ts.date():                      # new session: forget yesterday's cumulative volume
            self.day, self.cur, self.last_cum, self.closed_upto = ts.date(), None, None, None
        dv = 0.0 if self.last_cum is None else max(cum_vol - self.last_cum, 0.0)
        self.last_cum = cum_vol
        b0 = bucket_start(ts, self.tf)
        if self.closed_upto is not None and b0 <= self.closed_upto:
            return []                                  # late tick for a candle already closed
        if self.cur is not None and b0 > self.cur.t:
            out.append(self.cur)
            self.closed_upto = self.cur.t
            self.cur = None
        if self.cur is None:
            self.cur = Bar(b0, ltp, ltp, ltp, ltp, dv)
        else:
            c = self.cur
            c.h, c.l, c.c, c.v = max(c.h, ltp), min(c.l, ltp), ltp, c.v + dv
        return out

    def close_due(self, now: datetime, grace_s: float = 3.0) -> Bar | None:
        """Close the forming candle if the clock has passed its end (no tick arrived in the next bucket)."""
        if self.cur is not None and now >= self.cur.end(self.tf) + timedelta(seconds=grace_s):
            b, self.cur = self.cur, None
            self.closed_upto = b.t
            return b
        return None

    def seed(self, last_closed: Bar | None, cum_vol: float | None = None):
        """After a warm-up from historical candles: continue after `last_closed`."""
        if last_closed is not None:
            self.day = last_closed.t.date()
            self.closed_upto = last_closed.t
        if cum_vol is not None:
            self.last_cum = cum_vol
