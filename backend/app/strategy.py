"""POC-break strategy — one implementation shared by the live engine and the backtester (no look-ahead).

Per stock, per day, on closed candles of the signal timeframe:

1. A dynamic fixed-range volume profile (FRVP) is anchored at the first candle of the day (09:15) and grows one
   candle at a time. Each candle's volume is spread evenly over the price rows between its low and high.
2. LONG setup: in the first `early_bars` candles the stock falls at least `early_move_min_pct` (and at most
   `early_move_max_pct`) from the day's open. After that low, the first candle that CLOSES ABOVE the POC (with the
   previous close below it) is the signal. SHORT is the mirror: an early rise, then the first close BELOW the POC.
   The POC used is the profile as it stood before the break candle (what a trader saw when the candle formed).
3. Filters: entry time window, optional strong-candle test, stop distance band.
4. Stop: the day's extreme so far (low for longs, high for shorts), a fixed %, or a multiple of ATR(14).
5. EMA filter (default shorts only): the break candle must close at least `short_ema_gap_pct` % ABOVE the EMA
   (`ema_len` candles, carried over from previous days like a chart's EMA). Longs mirror it with `long_ema_gap_pct`.
6. Stops can trigger on touch, or only when a candle CLOSES beyond them (default for shorts): the exit is then at
   that candle's close, so a loss can exceed 1R.

Exits (stop, target, break-even, trailing, square-off) are in `Exits`, also shared by live and backtest.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import median

from .config import StrategyConfig, hm

NICE = [0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100]


@dataclass
class Bar:
    t: datetime          # candle start (IST)
    o: float
    h: float
    l: float
    c: float
    v: float

    def end(self, tf: int) -> datetime:
        return self.t + timedelta(minutes=tf)

    def to_dict(self):
        return {"t": self.t.isoformat(), "o": self.o, "h": self.h, "l": self.l, "c": self.c, "v": self.v}


def row_size(price: float, frac_pct: float, tick: float = 0.05) -> float:
    """Profile row ≈ frac_pct % of price, snapped to a 'nice' multiple of the tick."""
    want = max(price * frac_pct / 100, tick)
    for n in NICE:
        if n >= want - 1e-9 and abs(round(n / tick) * tick - n) < 1e-9:
            return n
    return NICE[-1]


class Profile:
    """Volume-at-price histogram. Rows are integer indices i covering [i*row, (i+1)*row)."""

    def __init__(self, row: float):
        self.row = row
        self.vol: dict[int, float] = {}

    def add(self, bar: Bar):
        lo, hi = math.floor(bar.l / self.row + 1e-9), math.floor(bar.h / self.row + 1e-9)
        n = hi - lo + 1
        share = bar.v / n if n > 0 else 0.0
        for i in range(lo, hi + 1):
            self.vol[i] = self.vol.get(i, 0.0) + share

    def poc(self) -> float | None:
        if not self.vol:
            return None
        i = max(self.vol, key=lambda k: (self.vol[k], -k))       # highest volume; ties → lower price
        return round((i + 0.5) * self.row, 4)

    def value_area(self, frac: float = 0.7) -> tuple[float, float] | None:
        if not self.vol:
            return None
        keys = sorted(self.vol)
        tot = sum(self.vol.values())
        pi = max(self.vol, key=lambda k: (self.vol[k], -k))
        lo = hi = keys.index(pi)
        acc = self.vol[pi]
        while acc < tot * frac and (lo > 0 or hi < len(keys) - 1):
            up = self.vol[keys[hi + 1]] if hi < len(keys) - 1 else -1
            dn = self.vol[keys[lo - 1]] if lo > 0 else -1
            if up >= dn:
                hi += 1
                acc += up
            else:
                lo -= 1
                acc += dn
        return keys[lo] * self.row, (keys[hi] + 1) * self.row

    def rows(self) -> list[tuple[float, float]]:
        return [((i + 0.5) * self.row, v) for i, v in sorted(self.vol.items())]


@dataclass
class Signal:
    sym: str
    side: str                 # LONG / SHORT
    bar_t: str                # break candle start (ISO)
    at: str                   # break candle close time (ISO) = entry time
    entry: float              # break candle close (reference entry)
    stop: float
    poc: float
    move_pct: float           # early move from the open, %
    extreme: float
    extreme_t: str
    stop_pct: float
    strong: bool
    accepted: bool            # passed every strategy filter
    reason: str               # why rejected, or a description
    details: dict = field(default_factory=dict)

    def to_dict(self):
        return self.__dict__.copy()


def candle_strength(bars: list[Bar], k: int, side: str, cfg: StrategyConfig) -> tuple[bool, dict]:
    b = bars[k]
    rng = b.h - b.l
    if rng <= 0:
        return False, {"body": 0, "close_pos": 0, "range_x": 0, "vol_x": 0}
    body = (b.c - b.o) / rng if side == "LONG" else (b.o - b.c) / rng
    close_pos = (b.c - b.l) / rng if side == "LONG" else (b.h - b.c) / rng
    prev = bars[max(0, k - 6):k]
    mr = median([x.h - x.l for x in prev]) if prev else rng
    mv = median([x.v for x in prev]) if prev else b.v
    rx = rng / mr if mr else 0.0
    vx = b.v / mv if mv else 0.0
    ok = body >= cfg.strong_body and close_pos >= cfg.strong_close and (rx >= cfg.strong_range_mult or vx >= cfg.strong_vol_mult)
    return ok, {"body": round(body, 2), "close_pos": round(close_pos, 2), "range_x": round(rx, 2), "vol_x": round(vx, 2)}


def atr(bars: list[Bar], n: int = 14) -> float:
    trs = []
    for i, b in enumerate(bars[-n:]):
        j = len(bars) - len(bars[-n:]) + i
        pc = bars[j - 1].c if j > 0 else b.o
        trs.append(max(b.h - b.l, abs(b.h - pc), abs(b.l - pc)))
    return sum(trs) / len(trs) if trs else 0.0


def _in_window(t: datetime, a: str, b: str) -> int:
    """-1 before the window, 0 inside, 1 after."""
    x = (t.hour, t.minute)
    if x < hm(a):
        return -1
    if x > hm(b):
        return 1
    return 0


class DaySetup:
    """State of one stock for one day. Feed closed signal-timeframe candles in order with on_bar()."""

    def __init__(self, sym: str, cfg: StrategyConfig, tick: float = 0.05, ema_seed: float | None = None):
        self.sym, self.cfg, self.tick = sym, cfg, tick
        self.ema = ema_seed                       # EMA of signal candles, carried over from previous days
        self.emas: list[float] = []
        self.bars: list[Bar] = []
        self.profile: Profile | None = None
        self.poc_before: float | None = None     # POC of the profile before the latest candle
        self.done = {"LONG": cfg.direction == "short", "SHORT": cfg.direction == "long"}
        self.status = {"LONG": "", "SHORT": ""}
        self.signals: list[Signal] = []

    # ---- queries for the scanner ----
    @property
    def open(self):
        return self.bars[0].o if self.bars else None

    def early_extremes(self, upto: int | None = None):
        """Index of the lowest low / highest high inside the early window, among bars[0..upto]."""
        n = min(len(self.bars) if upto is None else upto + 1, self.cfg.early_bars)
        if n <= 0:
            return None, None
        w = self.bars[:n]
        lo = min(range(n), key=lambda i: (w[i].l, i))
        hi = max(range(n), key=lambda i: (w[i].h, -i))
        return lo, hi

    def snapshot(self) -> dict:
        if not self.bars:
            return {"sym": self.sym}
        o, last = self.bars[0].o, self.bars[-1]
        lo, hi = self.early_extremes()
        poc = self.profile.poc() if self.profile else None
        return {"sym": self.sym, "open": o, "ema": round(self.ema, 2) if self.ema else None, "ltp": last.c, "chg_pct": round((last.c - o) / o * 100, 2),
                "early_drop_pct": round((o - self.bars[lo].l) / o * 100, 2),
                "early_rise_pct": round((self.bars[hi].h - o) / o * 100, 2),
                "poc": poc, "vs_poc_pct": round((last.c - poc) / poc * 100, 2) if poc else None,
                "long": self.status["LONG"], "short": self.status["SHORT"], "bars": len(self.bars),
                "fired": [s.to_dict() for s in self.signals]}

    # ---- the rule ----
    def on_bar(self, bar: Bar) -> list[Signal]:
        cfg = self.cfg
        if self.profile is None:
            self.profile = Profile(row_size(bar.o, cfg.row_frac_pct, self.tick))
        self.poc_before = self.profile.poc()
        a = 2 / (cfg.ema_len + 1)
        self.ema = bar.c if self.ema is None else self.ema + a * (bar.c - self.ema)
        self.emas.append(round(self.ema, 4))
        self.bars.append(bar)
        k = len(self.bars) - 1
        out: list[Signal] = []
        poc = self.poc_before
        zone = self.profile.value_area(cfg.zone_va_pct / 100) if cfg.setup == "zone_break" else None
        self.profile.add(bar)
        if cfg.setup == "zone_break":
            return self._zone_bar(k, bar, poc, zone)
        o = self.bars[0].o
        lo_i, hi_i = self.early_extremes(k)
        for side in ("LONG", "SHORT"):
            if self.done[side]:
                continue
            ext_i = lo_i if side == "LONG" else hi_i
            ext = self.bars[ext_i].l if side == "LONG" else self.bars[ext_i].h
            move = (o - ext) / o * 100 if side == "LONG" else (ext - o) / o * 100
            if move > cfg.early_move_max_pct:
                self.done[side] = True
                self.status[side] = f"move {move:.1f}% > max"
                continue
            if k >= cfg.early_bars and move < cfg.early_move_min_pct:
                self.done[side] = True
                self.status[side] = ""
                continue
            if move < cfg.early_move_min_pct:
                continue
            self.status[side] = f"watching ({'−' if side == 'LONG' else '+'}{move:.1f}%)"
            if poc is None or k < 1 or k <= ext_i or k < cfg.min_bars_before_break:
                continue
            prev_c, c = self.bars[k - 1].c, bar.c
            crossed = (prev_c < poc < c) if side == "LONG" else (prev_c > poc > c)
            if not crossed:
                continue
            end = bar.end(cfg.tf)
            win = _in_window(end, cfg.entry_start, cfg.entry_end)
            if win < 0:
                continue                     # before the entry window: keep watching
            sig = self._make(side, k, poc, move, ext, ext_i)
            if win > 0:
                sig.accepted, sig.reason = False, "after entry window"
            out.append(sig)
            self.signals.append(sig)
            self.done[side] = True
            self.status[side] = ("SIGNAL " if sig.accepted else "skipped: " + sig.reason + " ") + end.strftime("%H:%M")
            if sig.accepted and cfg.one_trade_per_stock:
                other = "SHORT" if side == "LONG" else "LONG"
                self.done[other] = True
        return out

    def _zone_bar(self, k: int, bar: Bar, poc: float | None, zone: tuple[float, float] | None) -> list[Signal]:
        """zone_break: price builds a high-volume zone (value area around the POC of the profile from the open);
        a candle that CLOSES out of it — above the upper edge for a long, below the lower edge for a short (or across
        the POC line with zone_level=poc) — on volume ≥ zone_vol_mult × the average of the previous candles is the
        signal. Uses only the profile built from candles before this one, so no look-ahead."""
        cfg, out = self.cfg, []
        if poc is None or zone is None or k < cfg.zone_min_bars:
            for side in ("LONG", "SHORT"):
                if not self.done[side]:
                    self.status[side] = "building zone"
            return out
        val, vah = zone
        prev = self.bars[max(0, k - cfg.zone_vol_lookback):k]
        avg_v = sum(b.v for b in prev) / len(prev) if prev else 0.0
        vol_x = bar.v / avg_v if avg_v else 0.0
        prev_c, c = self.bars[k - 1].c, bar.c
        for side in ("LONG", "SHORT"):
            if self.done[side]:
                continue
            if cfg.zone_level == "poc":
                lvl = poc
                crossed = (prev_c <= lvl < c) if side == "LONG" else (prev_c >= lvl > c)
            else:
                lvl = vah if side == "LONG" else val
                inside = val <= prev_c <= vah
                crossed = inside and (c > vah if side == "LONG" else c < val)
            self.status[side] = f"zone {val:.2f}–{vah:.2f}, POC {poc:.2f}"
            if not crossed:
                continue
            if vol_x < cfg.zone_vol_mult:
                self.status[side] += f" · break on low volume ({vol_x:.1f}×)"
                continue                                  # keep watching for a break with volume
            end = bar.end(cfg.tf)
            win = _in_window(end, cfg.entry_start, cfg.entry_end)
            if win < 0:
                continue
            ext_i = (min(range(k + 1), key=lambda i: (self.bars[i].l, i)) if side == "LONG"
                     else max(range(k + 1), key=lambda i: (self.bars[i].h, -i)))
            ext = self.bars[ext_i].l if side == "LONG" else self.bars[ext_i].h
            brk = (c - lvl) / lvl * 100 if side == "LONG" else (lvl - c) / lvl * 100
            sig = self._make(side, k, poc, brk, ext, ext_i, zone=(val, poc, vah), level=lvl)
            sig.details.update(val=round(val, 2), vah=round(vah, 2), vol_x=round(vol_x, 2))
            if win > 0:
                sig.accepted, sig.reason = False, "after entry window"
            out.append(sig)
            self.signals.append(sig)
            self.done[side] = True
            self.status[side] = ("SIGNAL " if sig.accepted else "skipped: " + sig.reason + " ") + end.strftime("%H:%M")
            if sig.accepted and cfg.one_trade_per_stock:
                self.done["SHORT" if side == "LONG" else "LONG"] = True
        return out

    def _make(self, side, k, poc, move, ext, ext_i, zone=None, level=None) -> Signal:
        cfg, bar = self.cfg, self.bars[k]
        entry = bar.c
        if cfg.stop_mode == "extreme":
            day = self.bars[:k + 1]
            raw = min(b.l for b in day) if side == "LONG" else max(b.h for b in day)
        elif cfg.stop_mode == "pct":
            raw = entry * (1 - cfg.stop_pct / 100) if side == "LONG" else entry * (1 + cfg.stop_pct / 100)
        elif cfg.stop_mode == "zone" and zone is not None:
            val, zpoc, vah = zone            # back inside the zone: VA edge break → stop at the POC; POC break → far edge
            if cfg.zone_level == "poc":
                raw = val if side == "LONG" else vah
            else:
                raw = zpoc
        else:
            a = atr(self.bars[:k + 1]) * cfg.stop_atr_mult
            raw = entry - a if side == "LONG" else entry + a
        buf = 1 + cfg.stop_buffer_pct / 100
        stop = raw / buf if side == "LONG" else raw * buf
        if cfg.stop_floor_pct > 0:                     # initial stop placement only; never moved away later
            f = cfg.stop_floor_pct / 100
            stop = min(stop, entry * (1 - f)) if side == "LONG" else max(stop, entry * (1 + f))
        stop = round(round(stop / self.tick) * self.tick, 2)
        stop_pct = abs(entry - stop) / entry * 100
        strong, sd = candle_strength(self.bars, k, side, cfg)
        ok, reason = True, ""
        if (side == "LONG" and stop >= entry) or (side == "SHORT" and stop <= entry):
            ok, reason = False, "stop on the wrong side"
        elif stop_pct < cfg.min_stop_pct:
            ok, reason = False, f"stop {stop_pct:.2f}% < {cfg.min_stop_pct}%"
        elif stop_pct > cfg.max_stop_pct:
            ok, reason = False, f"stop {stop_pct:.2f}% > {cfg.max_stop_pct}%"
        elif cfg.require_strong and not strong:
            ok, reason = False, "weak break candle"
        ema = self.ema
        gap = (entry - ema) / ema * 100 if ema else 0.0          # + = close above EMA
        need = cfg.short_ema_gap_pct if side == "SHORT" else cfg.long_ema_gap_pct
        if ok and need > 0:
            have = gap if side == "SHORT" else -gap
            if have < need:
                ok, reason = False, f"EMA gap {have:.2f}% < {need}%"
        if ok and side == "SHORT" and cfg.short_ema_gap_max_pct > 0 and gap > cfg.short_ema_gap_max_pct:
            ok, reason = False, f"EMA gap {gap:.2f}% > {cfg.short_ema_gap_max_pct}%"
        sd.update(ema=round(ema, 2) if ema else None, ema_gap_pct=round(gap, 2))
        end = bar.end(cfg.tf)
        return Signal(self.sym, side, bar.t.isoformat(), end.isoformat(), round(entry, 2), stop, round(poc, 2),
                      round(move, 2), ext, self.bars[ext_i].t.isoformat(), round(stop_pct, 2), strong, ok,
                      reason or (f"broke {'above' if side == 'LONG' else 'below'} zone {level:.2f} on volume" if level is not None
                                 else f"{'reclaimed' if side == 'LONG' else 'lost'} POC {poc:.2f}"), sd)


class Exits:
    """Exit rules for one open trade, in underlying price terms. Stops only ever tighten."""

    def __init__(self, side: str, entry: float, stop: float, cfg: StrategyConfig):
        self.side, self.entry, self.cfg = side, entry, cfg
        self.stop0 = self.stop = stop
        self.R = abs(entry - stop)
        self.sign = 1 if side == "LONG" else -1
        self.target = entry + self.sign * cfg.target_r * self.R if cfg.target_r > 0 else None
        self.best = entry
        self.recent: list[Bar] = []
        self.on_close = cfg.short_stop_on_close if side == "SHORT" else cfg.long_stop_on_close

    def r_of(self, px: float) -> float:
        return self.sign * (px - self.entry) / self.R if self.R else 0.0

    def hit(self, high: float, low: float, open_: float | None = None) -> tuple[float, str] | None:
        """Price range traded since the last check → (exit price, reason) or None. Stop is assumed first when a
        candle touches both stop and target (conservative). A gap through the stop exits at the open."""
        if self.on_close:                       # stop is checked only on candle closes (close_hit)
            if self.target is None:
                return None
            if self.side == "LONG" and high >= self.target:
                return (max(self.target, open_) if open_ is not None else self.target), "TARGET"
            if self.side == "SHORT" and low <= self.target:
                return (min(self.target, open_) if open_ is not None else self.target), "TARGET"
            return None
        if self.side == "LONG":
            if low <= self.stop:
                px = min(self.stop, open_) if open_ is not None else self.stop
                return px, "STOP" if self.stop <= self.stop0 + 1e-9 else "TRAIL"
            if self.target is not None and high >= self.target:
                px = max(self.target, open_) if open_ is not None else self.target
                return px, "TARGET"
        else:
            if high >= self.stop:
                px = max(self.stop, open_) if open_ is not None else self.stop
                return px, "STOP" if self.stop >= self.stop0 - 1e-9 else "TRAIL"
            if self.target is not None and low <= self.target:
                px = min(self.target, open_) if open_ is not None else self.target
                return px, "TARGET"
        return None

    def close_hit(self, bar: Bar) -> tuple[float, str] | None:
        """Close-triggered stop: exit at this candle's close if it closed beyond the stop."""
        if not self.on_close:
            return None
        beyond = bar.c < self.stop if self.side == "LONG" else bar.c > self.stop
        if not beyond:
            return None
        moved = (self.stop > self.stop0 + 1e-9) if self.side == "LONG" else (self.stop < self.stop0 - 1e-9)
        return bar.c, "TRAIL_CLOSE" if moved else "STOP_CLOSE"

    def safety_stop(self) -> float:
        """Exchange-side SL level for a close-triggered stop: `close_stop_safety_r` R beyond it."""
        return self.stop - self.sign * self.cfg.close_stop_safety_r * self.R

    def on_bar_close(self, bar: Bar):
        """Update best price, break-even and trailing stop after a closed candle (never loosens the stop)."""
        cfg = self.cfg
        self.best = max(self.best, bar.h) if self.side == "LONG" else min(self.best, bar.l)
        self.recent = (self.recent + [bar])[-max(cfg.trail_bars, 1):]
        cands = [self.stop]
        best_r = self.r_of(self.best)
        if cfg.breakeven_r > 0 and best_r >= cfg.breakeven_r:
            cands.append(self.entry)
        if cfg.trail_mode == "r" and cfg.trail_r > 0:
            cands.append(self.best - self.sign * cfg.trail_r * self.R)
        if cfg.trail_mode == "bars" and len(self.recent) >= cfg.trail_bars:
            cands.append(min(b.l for b in self.recent) if self.side == "LONG" else max(b.h for b in self.recent))
        self.stop = max(cands) if self.side == "LONG" else min(cands)


def square_off_due(t_end: datetime, cfg: StrategyConfig) -> bool:
    return (t_end.hour, t_end.minute) >= hm(cfg.square_off)
