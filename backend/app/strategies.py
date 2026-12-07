"""Order-flow setups, evaluated on CLOSED footprint bars only (no look-ahead).

Each returns a Signal with a structural stop (one row beyond the level that defines the trade) and targets at
fixed R multiples. Stops are never widened to fit a risk budget; a signal whose stop is outside
[min_stop_rows, max_stop_rows] rows is dropped.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from statistics import mean

from .config import FlowConfig
from .flow import Bar, row_of


@dataclass
class Signal:
    setup: str
    side: str            # LONG / SHORT
    ref: float           # reference price (bar close) — actual entry is the next fill
    stop: float
    t1: float
    t2: float
    bar_t: str
    reason: str
    zone: tuple | None = None    # (low, high) price zone to highlight
    oi_context: str = ""
    meta: dict = field(default_factory=dict)


def _mk(setup, side, bar: Bar, stop, reason, cfg: FlowConfig, zone=None) -> Signal | None:
    ref = bar.close
    r = (ref - stop) if side == "LONG" else (stop - ref)
    rows = r / bar.row
    if rows < cfg.min_stop_rows or rows > cfg.max_stop_rows:
        return None
    sgn = 1 if side == "LONG" else -1
    return Signal(setup, side, ref, round(stop, 2), round(ref + sgn * cfg.t1_r * r, 2), round(ref + sgn * cfg.t2_r * r, 2),
                  bar.start.isoformat(), reason, zone)


def absorption(bars: list[Bar], cfg: FlowConfig, has_depth: bool = True) -> Signal | None:
    n = cfg.absorption_bars
    if len(bars) < n + 1:
        return None
    win, last = bars[-n - 1:-1], bars[-1]
    # LONG: sellers hammer the low of the window, price holds, last bar turns up with positive delta
    lo = min(b.low for b in win)
    zone_rows = {row_of(lo, last.row), row_of(lo, last.row) + last.row}
    sold = sum(b.cells.get(p, [0, 0])[0] for b in win for p in zone_rows)
    row_mean = mean([b.mean_row_vol() for b in win if b.cells] or [0])
    refills = sum(b.refills.get(p, [0, 0])[0] for b in win + [last] for p in zone_rows)
    if (sold >= cfg.absorption_mult * row_mean * len(zone_rows) and sum(b.delta for b in win) < 0
            and last.low >= lo and last.close > last.open and last.delta > 0 and last.close >= lo + 2 * last.row
            and (refills >= cfg.absorption_min_refills or not has_depth)):
        s = _mk("ABSORPTION", "LONG", last, lo - last.row,
                f"{sold:,} sold into {lo:g}–{lo + last.row:g} over {n} bars, low held, {refills} bid refills, delta flipped +{last.delta:,}",
                cfg, (lo, lo + 2 * last.row))
        if s:
            return s
    hi = max(b.high for b in win)
    zone_rows = {row_of(hi, last.row), row_of(hi, last.row) - last.row}
    bought = sum(b.cells.get(p, [0, 0])[1] for b in win for p in zone_rows)
    refills = sum(b.refills.get(p, [0, 0])[1] for b in win + [last] for p in zone_rows)
    if (bought >= cfg.absorption_mult * row_mean * len(zone_rows) and sum(b.delta for b in win) > 0
            and last.high <= hi and last.close < last.open and last.delta < 0 and last.close <= hi - 2 * last.row
            and (refills >= cfg.absorption_min_refills or not has_depth)):
        return _mk("ABSORPTION", "SHORT", last, hi + last.row,
                   f"{bought:,} bought into {hi - last.row:g}–{hi:g} over {n} bars, high held, {refills} ask refills, delta flipped {last.delta:,}",
                   cfg, (hi - last.row, hi + last.row))
    return None


def stacked_imbalance(bars: list[Bar], cfg: FlowConfig) -> Signal | None:
    if not bars:
        return None
    last = bars[-1]
    buy, sell = last.imbalances(cfg.imbalance_ratio, cfg.imbalance_min_vol, cfg.imbalance_min_frac)
    mid = (last.high + last.low) / 2
    st = last.stacked(buy, cfg.stacked_rows)
    if st and last.delta > 0 and last.close >= mid:
        return _mk("STACKED_IMBALANCE", "LONG", last, st[0] - last.row,
                   f"{st[1] / last.row - st[0] / last.row + 1:.0f} stacked buy imbalances {st[0]:g}–{st[1]:g}, delta +{last.delta:,}",
                   cfg, (st[0], st[1] + last.row))
    st = last.stacked(sell, cfg.stacked_rows)
    if st and last.delta < 0 and last.close <= mid:
        return _mk("STACKED_IMBALANCE", "SHORT", last, st[1] + 2 * last.row,
                   f"{st[1] / last.row - st[0] / last.row + 1:.0f} stacked sell imbalances {st[0]:g}–{st[1]:g}, delta {last.delta:,}",
                   cfg, (st[0], st[1] + last.row))
    return None


def delta_divergence(bars: list[Bar], cfg: FlowConfig) -> Signal | None:
    k = cfg.divergence_lookback
    if len(bars) < k + 2:
        return None
    prev, sig, last = bars[-k - 2:-2], bars[-2], bars[-1]
    # LONG: sig bar makes a new low, its CVD is above the CVD at the prior low, last bar confirms up
    pl = min(prev, key=lambda b: b.low)
    if sig.low < pl.low and sig.cvd > pl.cvd and last.close > last.open and last.delta > 0 and last.close > sig.close:
        return _mk("DELTA_DIVERGENCE", "LONG", last, min(sig.low, last.low) - last.row,
                   f"new low {sig.low:g} < {pl.low:g} but CVD {sig.cvd:,} > {pl.cvd:,}; confirmation delta +{last.delta:,}", cfg,
                   (sig.low, sig.low + last.row))
    ph = max(prev, key=lambda b: b.high)
    if sig.high > ph.high and sig.cvd < ph.cvd and last.close < last.open and last.delta < 0 and last.close < sig.close:
        return _mk("DELTA_DIVERGENCE", "SHORT", last, max(sig.high, last.high) + last.row,
                   f"new high {sig.high:g} > {ph.high:g} but CVD {sig.cvd:,} < {ph.cvd:,}; confirmation delta {last.delta:,}", cfg,
                   (sig.high - last.row, sig.high + last.row))
    return None


def exhaustion(bars: list[Bar], cfg: FlowConfig) -> Signal | None:
    if len(bars) < 12:
        return None
    run, ex, last = bars[-5:-2], bars[-2], bars[-1]
    look = bars[-12:-2]
    if all(b.close < b.open for b in run) and ex.low <= min(b.low for b in look) and ex.cells:
        lr = ex.cells.get(row_of(ex.low, ex.row), [0, 0])
        if sum(lr) <= cfg.exhaustion_frac * ex.mean_row_vol() and last.delta > 0 and last.close > ex.close:
            return _mk("EXHAUSTION", "LONG", last, ex.low - last.row,
                       f"thin low print {sum(lr):,} at {ex.low:g} after 3 down bars; delta flipped +{last.delta:,}", cfg,
                       (ex.low, ex.low + ex.row))
    if all(b.close > b.open for b in run) and ex.high >= max(b.high for b in look) and ex.cells:
        hr = ex.cells.get(row_of(ex.high, ex.row), [0, 0])
        if sum(hr) <= cfg.exhaustion_frac * ex.mean_row_vol() and last.delta < 0 and last.close < ex.close:
            return _mk("EXHAUSTION", "SHORT", last, ex.high + last.row,
                       f"thin high print {sum(hr):,} at {ex.high:g} after 3 up bars; delta flipped {last.delta:,}", cfg,
                       (ex.high, ex.high + ex.row))
    return None


def initiative_breakout(bars: list[Bar], cfg: FlowConfig) -> Signal | None:
    if len(bars) < 3:
        return None
    day = bars[-1].start.date()
    today = [b for b in bars if b.start.date() == day]
    if not today:
        return None
    or_end = today[0].start.replace(hour=9, minute=15) + timedelta(minutes=cfg.opening_range_min)
    orb = [b for b in today if b.start + timedelta(minutes=b.tf) <= or_end]
    if not orb or bars[-1].start < or_end:
        return None
    hi, lo = max(b.high for b in orb), min(b.low for b in orb)
    last, prev = bars[-1], bars[-2]
    hist = bars[-21:-1]
    ad = mean([abs(b.delta) for b in hist]) if hist else 0
    av = mean([b.volume for b in hist]) if hist else 0
    strong = last.volume >= cfg.breakout_vol_mult * av
    if last.close > hi >= prev.close and last.delta >= cfg.breakout_delta_mult * ad and last.delta > 0 and strong:
        return _mk("INITIATIVE_BREAKOUT", "LONG", last, min(last.low, hi) - last.row,
                   f"close {last.close:g} above opening range {hi:g}, delta +{last.delta:,} ≥ {cfg.breakout_delta_mult:g}× avg", cfg,
                   (hi, hi + last.row))
    if last.close < lo <= prev.close and -last.delta >= cfg.breakout_delta_mult * ad and last.delta < 0 and strong:
        return _mk("INITIATIVE_BREAKOUT", "SHORT", last, max(last.high, lo) + last.row,
                   f"close {last.close:g} below opening range {lo:g}, delta {last.delta:,} ≥ {cfg.breakout_delta_mult:g}× avg", cfg,
                   (lo - last.row, lo))
    return None


def oi_context(bars: list[Bar]) -> str:
    if len(bars) < 3 or not bars[-1].oi_close or not bars[-3].oi_open:
        return ""
    dp = bars[-1].close - bars[-3].open
    doi = bars[-1].oi_close - bars[-3].oi_open
    if dp >= 0:
        return "LONG_BUILDUP" if doi > 0 else "SHORT_COVERING"
    return "SHORT_BUILDUP" if doi > 0 else "LONG_UNWINDING"


SETUPS = {
    "ABSORPTION": absorption,
    "STACKED_IMBALANCE": stacked_imbalance,
    "DELTA_DIVERGENCE": delta_divergence,
    "EXHAUSTION": exhaustion,
    "INITIATIVE_BREAKOUT": initiative_breakout,
}


def evaluate(bars: list[Bar], cfg: FlowConfig, enabled: list[str], has_depth: bool = True, is_future: bool = False) -> list[Signal]:
    out = []
    ctx = oi_context(bars) if is_future else ""
    for name in enabled:
        fn = SETUPS.get(name)
        if not fn:
            continue
        s = fn(bars, cfg, has_depth) if name == "ABSORPTION" else fn(bars, cfg)
        if not s:
            continue
        s.oi_context = ctx
        if cfg.require_oi_agreement and ctx:
            if s.side == "LONG" and ctx == "SHORT_BUILDUP":
                continue
            if s.side == "SHORT" and ctx == "LONG_BUILDUP":
                continue
        out.append(s)
    return out
