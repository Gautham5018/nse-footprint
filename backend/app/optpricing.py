"""Option pricing for the BACKTEST only (live trading uses real option quotes).

Kite has no history for expired option contracts, so backtested option trades are MODELLED: Black-Scholes with
implied volatility = realised volatility × iv_mult (floored), strike = nearest listed strike step, expiry = the
monthly contract (last Tuesday of the month, NSE's stock-option expiry day from Sep-2025; holiday shifts are not
modelled). Every backtest result that uses these prices is labelled MODELLED.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

from .config import IST

RATE = 0.065


def _N(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(S: float, K: float, T: float, sigma: float, kind: str, r: float = RATE) -> tuple[float, float]:
    """(price, delta) for a European CE/PE. T in years."""
    if T <= 0 or sigma <= 0:
        intrinsic = max(S - K, 0) if kind == "CE" else max(K - S, 0)
        return intrinsic, (1.0 if S > K else 0.0) if kind == "CE" else (-1.0 if S < K else 0.0)
    sq = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r + sigma * sigma / 2) * T) / sq
    d2 = d1 - sq
    if kind == "CE":
        return S * _N(d1) - K * math.exp(-r * T) * _N(d2), _N(d1)
    return K * math.exp(-r * T) * _N(-d2) - S * _N(-d1), _N(d1) - 1


def last_tuesday(y: int, m: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    while d.weekday() != 1:
        d -= timedelta(days=1)
    return d


def modelled_expiry(day: date, roll_days: int) -> date:
    e = last_tuesday(day.year, day.month)
    if (e - day).days < roll_days:
        y, m = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
        e = last_tuesday(y, m)
    return e


def years_to(expiry: date, now: datetime) -> float:
    end = datetime.combine(expiry, time(15, 30), IST)
    return max((end - now).total_seconds(), 60.0) / (365 * 86400)


def realised_vol(closes: list[float], n: int = 20) -> float | None:
    """Annualised close-to-close volatility of the last n daily returns."""
    c = [x for x in closes if x and x > 0][-(n + 1):]
    if len(c) < 6:
        return None
    rets = [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]
    mu = sum(rets) / len(rets)
    var = sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252)


def nearest_strike(px: float, step: float) -> float:
    return round(round(px / step) * step, 2)


def implied_vol(price: float, S: float, K: float, T: float, kind: str) -> float | None:
    """Bisection on Black-Scholes; None if the price is outside model bounds."""
    lo, hi = 0.01, 5.0
    if price <= bs(S, K, T, lo, kind)[0] or price >= bs(S, K, T, hi, kind)[0]:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs(S, K, T, mid, kind)[0] < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2
