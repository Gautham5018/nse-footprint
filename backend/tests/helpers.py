"""Test helpers: hand-built ticks and bars. Synthetic data lives only in tests."""
from datetime import datetime, timedelta

from app.config import IST, Settings
from app.flow import Bar, Tick
from app.instruments import Inst

D0 = datetime(2026, 12, 2, 9, 15, tzinfo=IST)
NIFTY = Inst("NIFTY FUT", 1, "NFO", "NIFTY26DECFUT", "FUT", 65, 0.1, 5.0, "2026-12-29")
STOCK = Inst("RELIANCE", 2, "NSE", "RELIANCE", "EQ", 1, 0.1, 0.5)


def tick(ts, ltp, vol, bid=None, ask=None, bq=1000, aq=1000, token=1, oi=0):
    bid = ltp - 0.1 if bid is None else bid
    ask = ltp + 0.1 if ask is None else ask
    return Tick(token, ts, ltp, vol, [(bid, bq, 5)], [(ask, aq, 5)], 0, 0, oi, 0)


def bar(i, o, h, l, c, cells, tf=3, row=5.0, cvd=0, refills=None):
    b = Bar(start=D0 + timedelta(minutes=tf * i), tf=tf, row=row, open=o, high=h, low=l, close=c, closed=True)
    b.cells = {float(k): list(v) for k, v in cells.items()}
    b.volume = sum(x + y for x, y in b.cells.values())
    b.delta = sum(y - x for x, y in b.cells.values())
    b.cvd = cvd
    b.refills = refills or {}
    return b


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def settings(tmp_path, **risk):
    from dataclasses import replace
    s = Settings(data_dir=str(tmp_path), feed="sim")
    risk.setdefault("min_r_to_cost", 0.0)      # legacy engine tests use 30-pt NIFTY stops; cost gate tested separately
    return replace(s, risk=replace(s.risk, **risk))
