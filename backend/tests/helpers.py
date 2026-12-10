"""Test helpers. Synthetic candles and ticks live only in tests (and FP_FEED=sim)."""
from dataclasses import replace
from datetime import datetime, timedelta

from app.config import IST, Settings
from app.strategy import Bar

D0 = datetime(2026, 12, 2, 9, 15, tzinfo=IST)


def bars(path, tf=5, start=D0, vol=1000):
    """path: list of (o, h, l, c) or (o, h, l, c, v) → consecutive candles from 09:15."""
    out = []
    for i, p in enumerate(path):
        o, h, l, c = p[:4]
        out.append(Bar(start + timedelta(minutes=tf * i), o, h, l, c, p[4] if len(p) > 4 else vol))
    return out


def dip_and_reclaim(o=1000.0):
    """Falls ~2.5% in the first 30 min, bases, then closes back above the POC around 10:05."""
    return [
        (o, o + 1, o - 6, o - 5, 30000), (o - 5, o - 4, o - 12, o - 11, 4000), (o - 11, o - 10, o - 18, o - 17, 4000),
        (o - 17, o - 15, o - 24, o - 22, 3000), (o - 22, o - 20, o - 25, o - 21, 2000), (o - 21, o - 17, o - 22, o - 18, 1500),
        (o - 18, o - 15, o - 19, o - 16, 1200), (o - 16, o - 12, o - 17, o - 13, 1200), (o - 13, o - 9, o - 14, o - 10, 1200),
        (o - 10, o - 2, o - 11, o - 3, 2500), (o - 3, o + 2, o - 4, o + 1, 1500), (o + 1, o + 6, o, o + 5, 1500),
    ]


def settings(tmp_path, **kw):
    return replace(Settings(data_dir=str(tmp_path), feed="sim"), **kw)
