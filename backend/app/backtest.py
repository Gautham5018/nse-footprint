"""CANDLE BACKTEST of the POC-break strategy on cached Kite candles.

Pass 1 (per stock, memory-light): run each day's candles through the same DaySetup and Exits used live, giving every
signal and the exit its trade would have had. Pass 2 (chronological, whole portfolio): apply the risk limits —
max open positions, capital, trades per day, daily loss, loss streak — exactly as the live engine would.

Each taken trade is costed two ways, side by side: equity (MIS, with leverage) and the ATM option (CE for longs,
PE for shorts). Equity fills are candle prices ± slippage. Option prices are MODELLED (optpricing.py) because Kite
has no history for expired contracts. All P&L is net of charges (costs.py).

Exit order inside a candle is unknown from OHLC: when a candle touches both stop and target, the stop is assumed.
Close-triggered stops (default for shorts) exit at the close of the first candle that closes beyond the stop.
The EMA is warmed up on the days before the start date.
"""
from __future__ import annotations

import csv
import io
import logging
import math
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import mean, pstdev

from . import costs
from .config import IST, Charges, StrategyConfig, hm
from .risk import eq_qty, opt_lots, ret5_before
from .optpricing import bs, modelled_expiry, nearest_strike, realised_vol, years_to
from .instruments import INDEX_SYM
from .robust import robustness
from .strategy import Bar, DaySetup, Exits, Signal, atr, square_off_due

log = logging.getLogger("backtest")
WARMUP_DAYS = 7          # calendar days of candles loaded before the start date to seed the EMA


def aggregate(rows: list[tuple], base_tf: int, tf: int) -> dict[str, list[Bar]]:
    """Cached candles (t_iso, o, h, l, c, v) → {day: [Bar at tf]} with session-anchored buckets from 09:15."""
    days: dict[str, list[Bar]] = defaultdict(list)
    cur: Bar | None = None
    for t, o, h, l, c, v in rows:
        ts = datetime.fromisoformat(t).replace(tzinfo=IST)
        if (ts.hour, ts.minute) < (9, 15) or (ts.hour, ts.minute) >= (15, 30):
            continue
        mins = (ts.hour * 60 + ts.minute) - (9 * 60 + 15)
        start = ts.replace(hour=9, minute=15) + timedelta(minutes=(mins // tf) * tf)
        if cur is None or cur.t != start:
            if cur is not None:
                days[cur.t.date().isoformat()].append(cur)
            cur = Bar(start, o, h, l, c, v)
        else:
            cur.h, cur.l, cur.c, cur.v = max(cur.h, h), min(cur.l, l), c, cur.v + v
    if cur is not None:
        days[cur.t.date().isoformat()].append(cur)
    return days


@dataclass
class Trade:
    day: str
    sym: str
    side: str
    entry_t: str
    entry: float
    stop: float
    stop_pct: float
    poc: float
    move_pct: float
    strong: bool
    exit_t: str = ""
    exit: float = 0.0
    exit_reason: str = ""
    r_mult: float = 0.0
    mfe_r: float = 0.0
    mae_r: float = 0.0
    hold_min: int = 0
    # equity
    eq_qty: int = 0
    eq_margin: float = 0.0
    eq_gross: float = 0.0
    eq_charges: float = 0.0
    eq_net: float = 0.0
    # option (modelled)
    opt_kind: str = ""
    opt_strike: float = 0.0
    opt_expiry: str = ""
    opt_iv: float = 0.0
    opt_delta: float = 0.0
    opt_lot: int = 0
    opt_lots: int = 0
    opt_in: float = 0.0
    opt_out: float = 0.0
    opt_cost: float = 0.0
    opt_gross: float = 0.0
    opt_charges: float = 0.0
    opt_net: float = 0.0
    opt_note: str = ""
    # portfolio
    taken: bool = False
    skip: str = ""
    pnl: float = 0.0          # net P&L of the instrument chosen in the config
    margin: float = 0.0
    ret5: float | None = None  # stock's 5-session return to the previous close (rank for rank_weak_first)

    def to_dict(self):
        return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def rank_key(t, cfg: StrategyConfig):
    r = t.ret5 if cfg.rank_weak_first and t.ret5 is not None else float("inf")
    return (t.day, t.entry_t, r if cfg.rank_weak_first else 0.0, t.sym)


def _rv_before(daily: list[tuple], day: str) -> float | None:
    closes = [c for d, c in daily if d < day]
    return realised_vol(closes)


def simulate_stock(sym: str, days: dict[str, list[Bar]], cfg: StrategyConfig, charges: Charges, daily: list[tuple],
                   lot: int | None, step: float | None, tick: float = 0.05, stop_flag=None,
                   warmup_before: str | None = None) -> tuple[list[Trade], list[dict]]:
    """Pass 1 for one stock: every signal → its independent trade path. Returns (trades, rejected signals)."""
    trades, rejected = [], []
    ema = None
    a = 2 / (cfg.ema_len + 1)
    for day in sorted(days):
        if stop_flag is not None and stop_flag.is_set():
            break
        bars = days[day]
        if not bars:
            continue
        if warmup_before and day < warmup_before:          # warm-up days: only advance the EMA
            for b in bars:
                ema = b.c if ema is None else ema + a * (b.c - ema)
            continue
        if bars[0].o < cfg.min_price:
            for b in bars:
                ema = b.c if ema is None else ema + a * (b.c - ema)
            continue
        setup = DaySetup(sym, cfg, tick, ema)
        for k, bar in enumerate(bars):
            for sig in setup.on_bar(bar):
                if not sig.accepted:
                    rejected.append({"day": day, "sym": sym, "side": sig.side, "at": sig.at[11:16], "reason": sig.reason})
                    continue
                tr = _play(sym, day, sig, bars, k, cfg, charges, daily, lot, step)
                tr.ret5 = ret5_before(daily, day)
                trades.append(tr)
        ema = setup.ema
    return trades, rejected


# ---------- external alerts (e.g. a Chartink alert CSV) ----------
def parse_alerts(text: str) -> tuple[list[tuple[str, str, str]], int]:
    """CSV with a date-time column and a symbol column → sorted unique (day, SYM, HH:MM), plus count of bad rows.
    Accepts Chartink's "05-11-2026 1:00 pm" and ISO "2026-11-05 13:00" / "2026-11-05T13:00"."""
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    if not rows:
        raise ValueError("empty alert file")
    head = [h.strip().lower() for h in rows[0]]
    def col(*names):
        for n in names:
            if n in head:
                return head.index(n)
        return None
    di, si = col("date", "datetime", "time", "triggered_at"), col("symbol", "nsecode", "sym", "stock")
    if di is None or si is None:
        raise ValueError("alert file needs a Date column and a Symbol column")
    out, bad = set(), 0
    for r in rows[1:]:
        if len(r) <= max(di, si) or not r[si].strip():
            bad += 1
            continue
        raw = r[di].strip().replace("T", " ")
        for fmt in ("%d-%m-%Y %I:%M %p", "%d-%m-%Y %H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %I:%M %p"):
            try:
                t = datetime.strptime(raw, fmt)
                break
            except ValueError:
                t = None
        if t is None:
            bad += 1
            continue
        out.add((t.date().isoformat(), r[si].strip().upper(), t.strftime("%H:%M")))
    if not out:
        raise ValueError("no usable rows in the alert file")
    return sorted(out), bad


def alert_signal(sym, bars, e, ema, cfg: StrategyConfig, side: str, tick: float) -> Signal:
    """Signal for an alert whose ENTRY candle is bars[e] (the candle stamped with the alert time). Uses only
    bars[:e] (closed before entry) plus the entry candle's open — no look-ahead."""
    k = e - 1
    sig_bar, entry = bars[k], bars[e].o
    o = bars[0].o
    hi = max(b.h for b in bars[:e]); lo = min(b.l for b in bars[:e])
    move = (hi / o - 1) * 100 if side == "SHORT" else (1 - lo / o) * 100
    raw = hi if side == "SHORT" else lo
    if cfg.stop_mode == "pct":
        raw = entry * (1 + cfg.stop_pct / 100) if side == "SHORT" else entry * (1 - cfg.stop_pct / 100)
    elif cfg.stop_mode == "atr":
        a = atr(bars[:e]) * cfg.stop_atr_mult
        raw = entry + a if side == "SHORT" else entry - a
    buf = 1 + cfg.stop_buffer_pct / 100
    stop = raw * buf if side == "SHORT" else raw / buf
    if cfg.stop_floor_pct > 0:
        f = cfg.stop_floor_pct / 100
        stop = max(stop, entry * (1 + f)) if side == "SHORT" else min(stop, entry * (1 - f))
    stop = round(round(stop / tick) * tick, 2)
    stop_pct = abs(entry - stop) / entry * 100
    gap = (sig_bar.c - ema) / ema * 100 if ema else 0.0
    have = gap if side == "SHORT" else -gap
    ok, reason = True, "alert"
    if (side == "SHORT" and stop <= entry) or (side == "LONG" and stop >= entry):
        ok, reason = False, "stop on the wrong side"
    elif not (cfg.early_move_min_pct <= move < cfg.early_move_max_pct):
        ok, reason = False, f"move {move:.2f}% outside {cfg.early_move_min_pct}–{cfg.early_move_max_pct}%"
    elif stop_pct < cfg.min_stop_pct:
        ok, reason = False, f"stop {stop_pct:.2f}% < {cfg.min_stop_pct}%"
    elif stop_pct > cfg.max_stop_pct:
        ok, reason = False, f"stop {stop_pct:.2f}% > {cfg.max_stop_pct}%"
    else:
        need = cfg.short_ema_gap_pct if side == "SHORT" else cfg.long_ema_gap_pct
        if need > 0 and have < need:
            ok, reason = False, f"EMA gap {have:.2f}% < {need}%"
        elif side == "SHORT" and cfg.short_ema_gap_max_pct > 0 and have > cfg.short_ema_gap_max_pct:
            ok, reason = False, f"EMA gap {have:.2f}% > {cfg.short_ema_gap_max_pct}%"
    return Signal(sym, side, sig_bar.t.isoformat(), bars[e].t.isoformat(), round(entry, 2), stop, 0.0, round(move, 2),
                  raw, "", round(stop_pct, 2), False, ok, reason, {"ema_gap_pct": round(gap, 2), "ema": round(ema, 2) if ema else None})


def simulate_alerts(sym: str, days: dict[str, list[Bar]], alerts: dict[str, list[str]], cfg: StrategyConfig,
                    charges: Charges, daily: list[tuple], lot, step, tick: float = 0.05, side: str = "SHORT",
                    warmup_before: str | None = None) -> tuple[list[Trade], list[dict]]:
    """Pass 1 for alert-driven backtests: trade the given alert times instead of the app's own signal."""
    trades, rejected = [], []
    ema = None
    a = 2 / (cfg.ema_len + 1)
    for day in sorted(days):
        bars = days[day]
        times = sorted(alerts.get(day, [])) if not (warmup_before and day < warmup_before) else []
        emas = []
        for b in bars:
            ema = b.c if ema is None else ema + a * (b.c - ema)
            emas.append(ema)
        if cfg.one_trade_per_stock:
            times = times[:1] if times else []
        for hhmm in times:
            rej = {"day": day, "sym": sym, "side": side, "at": hhmm}
            e = next((i for i, b in enumerate(bars) if b.t.strftime("%H:%M") <= hhmm < b.end(cfg.tf).strftime("%H:%M")), None)
            if e is None:
                rejected.append(rej | {"reason": "no candle at alert time"}); continue
            if e == 0:
                rejected.append(rej | {"reason": "alert on the first candle"}); continue
            if not (hm(cfg.entry_start) <= hm(hhmm) <= hm(cfg.entry_end)):
                rejected.append(rej | {"reason": "after entry window" if hm(hhmm) > hm(cfg.entry_end) else "before entry window"}); continue
            if bars[0].o < cfg.min_price:
                rejected.append(rej | {"reason": "below min price"}); continue
            sig = alert_signal(sym, bars, e, emas[e - 1], cfg, side, tick)
            if not sig.accepted:
                rejected.append(rej | {"reason": sig.reason}); continue
            tr = _play(sym, day, sig, bars, e - 1, cfg, charges, daily, lot, step)
            tr.ret5 = ret5_before(daily, day)
            trades.append(tr)
    return trades, rejected


def _play(sym, day, sig, bars, k, cfg, ch, daily, lot, step) -> Trade:
    t = Trade(day, sym, sig.side, sig.at[11:16], sig.entry, sig.stop, sig.stop_pct, sig.poc, sig.move_pct, sig.strong)
    ex = Exits(sig.side, sig.entry, sig.stop, cfg)
    entry_dt = bars[k].end(cfg.tf)
    exit_px, reason, exit_dt = None, "", None
    mfe = mae = 0.0
    for b in bars[k + 1:]:
        hit = ex.hit(b.h, b.l, b.o) or ex.close_hit(b)
        mfe = max(mfe, ex.r_of(b.h if sig.side == "LONG" else b.l))
        mae = min(mae, ex.r_of(b.l if sig.side == "LONG" else b.h))
        if hit:
            exit_px, reason, exit_dt = hit[0], hit[1], b.end(cfg.tf)
            break
        if square_off_due(b.end(cfg.tf), cfg):
            exit_px, reason, exit_dt = b.c, "SQUARE_OFF", b.end(cfg.tf)
            break
        ex.on_bar_close(b)
    if exit_px is None:
        last = bars[-1] if len(bars) > k + 1 else bars[k]
        exit_px, exit_dt = last.c, last.end(cfg.tf)
        reason = "SQUARE_OFF" if (exit_dt.hour, exit_dt.minute) >= (15, 25) else "OPEN"
    sgn = 1 if sig.side == "LONG" else -1
    t.exit, t.exit_t, t.exit_reason = round(exit_px, 2), exit_dt.strftime("%H:%M"), reason
    t.r_mult = round(sgn * (exit_px - sig.entry) / ex.R, 2) if ex.R else 0.0
    t.mfe_r, t.mae_r = round(mfe, 2), round(mae, 2)
    t.hold_min = int((exit_dt - entry_dt).total_seconds() // 60)

    # --- equity, MIS ---
    slip = cfg.eq_slippage_pct / 100
    t.eq_qty = eq_qty(cfg, sig.entry, sig.stop)
    e_in = sig.entry * (1 + slip * sgn)          # buy higher / sell lower
    e_out = exit_px * (1 - slip * sgn)
    if t.eq_qty:
        buy, sell = (e_in, e_out) if sgn > 0 else (e_out, e_in)
        t.eq_gross = (sell - buy) * t.eq_qty
        t.eq_charges = costs.round_trip("EQ", buy, sell, t.eq_qty, ch)
        t.eq_net = t.eq_gross - t.eq_charges
        t.eq_margin = t.eq_qty * sig.entry / cfg.eq_leverage

    # --- ATM option, modelled ---
    if not lot or not step:
        t.opt_note = "no option contract data for this stock"
        return t
    kind = "CE" if sig.side == "LONG" else "PE"
    rv = _rv_before(daily, day)
    iv = max((rv or 0) * cfg.iv_mult, cfg.iv_floor_pct / 100)
    expiry = modelled_expiry(date.fromisoformat(day), cfg.opt_roll_days)
    K = nearest_strike(sig.entry, step)
    p0, d0 = bs(sig.entry, K, years_to(expiry, entry_dt), iv, kind)
    p1, _ = bs(exit_px, K, years_to(expiry, exit_dt), iv, kind)
    os_ = cfg.opt_slippage_pct / 100
    pin, pout = p0 * (1 + os_), max(p1 * (1 - os_), 0.05)
    t.opt_kind, t.opt_strike, t.opt_expiry, t.opt_iv, t.opt_delta = kind, K, expiry.isoformat(), round(iv * 100, 1), round(abs(d0), 2)
    t.opt_lot, t.opt_in, t.opt_out = lot, round(pin, 2), round(pout, 2)
    t.opt_lots = opt_lots(cfg, pin, lot, d0, t.eq_qty)
    if t.opt_lots == 0:
        t.opt_note = "budget below one lot"
        return t
    q = t.opt_lots * lot
    t.opt_cost = pin * q
    t.opt_gross = (pout - pin) * q
    t.opt_charges = costs.round_trip("OPT", pin, pout, q, ch)
    t.opt_net = t.opt_gross - t.opt_charges
    return t


def nifty_gate_filter(trades: list[Trade], store, start: str, end_x: str, base_tf: int) -> tuple[list[Trade], list[dict]]:
    """Keep a SHORT only if NIFTY 50's last candle CLOSED at or before the entry is below the day's open (LONG: above).
    Uses cached NIFTY 50 candles; a day without them rejects the trade rather than guessing."""
    by_day: dict[str, list[tuple]] = defaultdict(list)
    for r in store.candles(INDEX_SYM, start, end_x):
        by_day[r[0][:10]].append(r)
    keep, gated = [], []
    for t in trades:
        rows = by_day.get(t.day)
        reason = ""
        if not rows:
            reason = "NIFTY gate: no NIFTY 50 candles"
        else:
            o = rows[0][1]
            closed = [r for r in rows if _hhmm_plus(r[0][11:16], base_tf) <= t.entry_t]
            if not closed:
                reason = "NIFTY gate: no closed NIFTY candle yet"
            else:
                c = closed[-1][4]
                if (t.side == "SHORT" and not c < o) or (t.side == "LONG" and not c > o):
                    reason = "NIFTY gate"
        if reason:
            gated.append({"day": t.day, "sym": t.sym, "side": t.side, "at": t.entry_t, "reason": reason})
        else:
            keep.append(t)
    return keep, gated


def _hhmm_plus(hhmm: str, minutes: int) -> str:
    h, m = int(hhmm[:2]), int(hhmm[3:5]) + minutes
    return f"{h + m // 60:02d}:{m % 60:02d}"


def apply_portfolio(trades: list[Trade], cfg: StrategyConfig) -> None:
    """Pass 2: walk trades in entry order and apply the live risk limits. Sets taken/skip/pnl/margin in place."""
    use_opt = cfg.instrument == "OPT"
    for t in trades:
        t.pnl = t.opt_net if use_opt else t.eq_net
        t.margin = t.opt_cost if use_opt else t.eq_margin
    order = sorted(trades, key=lambda t: rank_key(t, cfg))
    open_: list[Trade] = []
    day_state: dict[str, dict] = {}
    for t in order:
        ds = day_state.setdefault(t.day, {"n": 0, "realised": 0.0, "streak": 0})
        still = []
        for o in sorted(open_, key=lambda o: (o.day, o.exit_t)):
            if o.day < t.day or o.exit_t <= t.entry_t:
                d = day_state[o.day]
                d["realised"] += o.pnl
                d["streak"] = d["streak"] + 1 if o.pnl < 0 else 0
            else:
                still.append(o)
        open_ = still
        if use_opt and t.opt_lots == 0:
            t.skip = "OPTION_BUDGET_BELOW_ONE_LOT" if t.opt_note == "budget below one lot" else "NO_OPTION_DATA"
        elif not use_opt and t.eq_qty == 0:
            t.skip = "SIZE_ZERO"
        elif ds["n"] >= cfg.max_trades_per_day:
            t.skip = "MAX_TRADES_PER_DAY"
        elif len(open_) >= cfg.max_open_positions:
            t.skip = "MAX_OPEN_POSITIONS"
        elif sum(o.margin for o in open_) + t.margin > cfg.capital + 1e-6:
            t.skip = "CAPITAL_IN_USE"
        elif ds["realised"] <= -cfg.max_daily_loss:
            t.skip = "MAX_DAILY_LOSS"
        elif ds["streak"] >= cfg.max_consecutive_losses:
            t.skip = "CONSECUTIVE_LOSS_LOCKOUT"
        else:
            t.taken = True
            ds["n"] += 1
            open_.append(t)


def stats(pnls: list[float], rs: list[float] | None = None) -> dict:
    n = len(pnls)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    cum = peak = dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    out = {"trades": n, "net": round(sum(pnls), 2), "win_rate": round(len(wins) / n * 100, 1) if n else 0.0,
           "avg": round(sum(pnls) / n, 2) if n else 0.0,
           "avg_win": round(mean(wins), 2) if wins else 0.0, "avg_loss": round(mean(losses), 2) if losses else 0.0,
           "profit_factor": round(sum(wins) / -sum(losses), 2) if losses else None,
           "max_drawdown": round(dd, 2), "best": round(max(pnls), 2) if pnls else 0.0,
           "worst": round(min(pnls), 2) if pnls else 0.0}
    if rs is not None:
        out["avg_r"] = round(mean(rs), 2) if rs else 0.0
        out["sum_r"] = round(sum(rs), 2)
    return out


def _bucket_time(hhmm: str) -> str:
    h, m = int(hhmm[:2]), int(hhmm[3:])
    m0 = (m // 30) * 30
    return f"{h:02d}:{m0:02d}–{h + (m0 + 30) // 60:02d}:{(m0 + 30) % 60:02d}"


def _band(x: float, edges: list[float], unit="%") -> str:
    for a, b in zip(edges, edges[1:]):
        if a <= x < b:
            return f"{a:g}–{b:g}{unit}"
    return f"≥{edges[-1]:g}{unit}"


def breakdown(trades: list[Trade], key) -> list[dict]:
    g: dict[str, list[Trade]] = defaultdict(list)
    for t in trades:
        g[key(t)].append(t)
    out = []
    for k, ts in g.items():
        s = stats([t.pnl for t in ts], [t.r_mult for t in ts])
        s.update(key=k, eq_net=round(sum(t.eq_net for t in ts), 2), opt_net=round(sum(t.opt_net for t in ts), 2))
        out.append(s)
    return sorted(out, key=lambda r: r["key"])


def reason_group(reason: str) -> str:
    if reason.startswith("stop") and "<" in reason:
        return "stop too close"
    if reason.startswith("stop") and ">" in reason:
        return "stop too wide"
    return reason


def summarise(trades: list[Trade], rejected: list[dict], cfg: StrategyConfig, meta: dict) -> dict:
    taken = sorted([t for t in trades if t.taken], key=lambda t: (t.day, t.entry_t))
    skipped = [t for t in trades if not t.taken]
    by_day: dict[str, dict] = {}
    for t in taken:
        d = by_day.setdefault(t.day, {"day": t.day, "trades": 0, "pnl": 0.0, "eq": 0.0, "opt": 0.0})
        d["trades"] += 1
        d["pnl"] += t.pnl
        d["eq"] += t.eq_net
        d["opt"] += t.opt_net
    curve, c, ce, co = [], 0.0, 0.0, 0.0
    for d in sorted(by_day.values(), key=lambda d: d["day"]):
        c, ce, co = c + d["pnl"], ce + d["eq"], co + d["opt"]
        curve.append({"day": d["day"], "trades": d["trades"], "pnl": round(d["pnl"], 2), "cum": round(c, 2),
                      "eq_cum": round(ce, 2), "opt_cum": round(co, 2)})
    daily = [d["pnl"] for d in by_day.values()]
    sharpe = round(mean(daily) / pstdev(daily) * math.sqrt(252), 2) if len(daily) > 2 and pstdev(daily) > 0 else None
    eq_s = stats([t.eq_net for t in taken], [t.r_mult for t in taken])
    eq_s["charges"] = round(sum(t.eq_charges for t in taken), 2)
    opt_t = [t for t in taken if t.opt_lots]
    opt_s = stats([t.opt_net for t in opt_t], [t.r_mult for t in opt_t])
    opt_s["charges"] = round(sum(t.opt_charges for t in opt_t), 2)
    opt_s["avg_premium"] = round(mean([t.opt_cost for t in opt_t]), 2) if opt_t else 0.0
    main = stats([t.pnl for t in taken], [t.r_mult for t in taken])
    main.update(sharpe=sharpe, days=len(by_day),
                win_days=sum(1 for v in daily if v > 0), best_day=round(max(daily), 2) if daily else 0.0,
                worst_day=round(min(daily), 2) if daily else 0.0,
                avg_hold_min=round(mean([t.hold_min for t in taken]), 1) if taken else 0.0,
                return_pct=round(sum(t.pnl for t in taken) / cfg.capital * 100, 2))
    rej = defaultdict(int)
    for r in rejected:
        rej[reason_group(r["reason"])] += 1
    skip = defaultdict(int)
    for t in skipped:
        skip[t.skip] += 1
    sym_rows = breakdown(taken, lambda t: t.sym)
    sym_rows.sort(key=lambda r: -r["net"])
    return {
        "meta": meta | {"instrument": cfg.instrument, "options_modelled": True},
        "summary": main, "equity": eq_s, "options": opt_s,
        "signals": {"total": len(trades) + len(rejected), "passed_filters": len(trades), "taken": len(taken),
                    "rejected_by_filters": dict(rej), "skipped_by_risk": dict(skip)},
        "curve": curve,
        "robustness": robustness([(t.day, t.pnl) for t in taken], cfg.capital),
        "by_side": breakdown(taken, lambda t: t.side),
        "by_time": breakdown(taken, lambda t: _bucket_time(t.entry_t)),
        "by_stop": breakdown(taken, lambda t: _band(t.stop_pct, [0, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0])),
        "by_move": breakdown(taken, lambda t: _band(t.move_pct, [1.5, 2, 2.5, 3, 4, 5])),
        "by_exit": breakdown(taken, lambda t: t.exit_reason),
        "by_weekday": breakdown(taken, lambda t: f"{date.fromisoformat(t.day).isoweekday()}-"
                                                 f"{date.fromisoformat(t.day).strftime('%a')}"),
        "by_month": breakdown(taken, lambda t: t.day[:7]),
        "by_strong": breakdown(taken, lambda t: "strong candle" if t.strong else "normal candle"),
        "top_symbols": sym_rows[:12], "bottom_symbols": list(reversed(sym_rows[-12:])) if len(sym_rows) > 12 else [],
        "trades": [t.to_dict() for t in sorted(trades, key=lambda t: (t.day, t.entry_t, t.sym))],
        "rejected": rejected[-500:],
    }


def run(store, universe, cfg: StrategyConfig, charges: Charges, start: str, end: str, base_tf: int,
        progress=None, stop_flag=None, alerts: list[tuple] | None = None, alert_side: str = "SHORT",
        opt_fetch=None) -> dict:
    if cfg.tf % base_tf:
        raise ValueError(f"signal timeframe {cfg.tf}m needs {cfg.tf}-minute history; cached data is {base_tf}-minute")
    by_sym: dict[str, dict[str, list[str]]] = {}
    if alerts:
        for d, sy, hhmm in alerts:
            if start <= d <= end:
                by_sym.setdefault(sy, {}).setdefault(d, []).append(hhmm)
    syms = sorted(by_sym) if alerts else (cfg.symbols() if cfg.universe == "custom" and cfg.symbols() else None)
    if syms is None:
        have = [r[0] for r in store.x("SELECT DISTINCT sym FROM candles ORDER BY sym") if r[0] != INDEX_SYM]
        syms = sorted(set(have) & set(universe.stocks)) if universe else have
        syms = syms or have
    end_x = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    trades, rejected, missing = [], [], []
    for i, sym in enumerate(syms):
        if stop_flag is not None and stop_flag.is_set():
            break
        if progress:
            progress(i, len(syms), sym)
        warm = (date.fromisoformat(start) - timedelta(days=WARMUP_DAYS)).isoformat()
        rows = store.candles(sym, warm, end_x)
        if not rows:
            missing.append(sym)
            continue
        st = universe.stocks.get(sym) if universe else None
        lot = st.lot_size if st else None
        step = st.strike_step() if st else None
        tick = st.tick_size if st else 0.05
        if alerts:
            tr, rj = simulate_alerts(sym, aggregate(rows, base_tf, cfg.tf), by_sym[sym], cfg, charges,
                                     store.daily_closes(sym), lot, step, tick, alert_side, warmup_before=start)
        else:
            tr, rj = simulate_stock(sym, aggregate(rows, base_tf, cfg.tf), cfg, charges, store.daily_closes(sym), lot,
                                    step, tick, stop_flag, warmup_before=start)
        trades += tr
        rejected += rj
    if cfg.nifty_gate:
        trades, gated = nifty_gate_filter(trades, store, start, end_x, base_tf)
        rejected += gated
    opt_real = None
    if cfg.instrument == "OPT" and cfg.opt_pricing == "kite":
        if opt_fetch is None:
            raise ValueError("real option prices need today's Kite session — log in, or set 'Backtest option prices' to modelled")
        from .optreal import price_trades
        opt_real = price_trades(trades, universe, store, opt_fetch, cfg, charges,
                                (lambda i, n, s: progress(i, n, f"options {s}")) if progress else None, stop_flag)
    apply_portfolio(trades, cfg)
    days = sorted({t.day for t in trades})
    meta = {"start": start, "end": end, "stocks": len(syms) - len(missing), "missing": missing[:50],
            "base_tf": base_tf, "lot_sizes_as_of": universe.as_of if universe else None,
            "trading_days": len(store.x("SELECT DISTINCT substr(t,1,10) FROM candles WHERE t>=? AND t<?", (start, end_x)).fetchall()),
            "signal_days": len(days)}
    meta["opt_pricing"] = cfg.opt_pricing
    if opt_real is not None:
        meta["opt_real"] = opt_real
    if alerts:
        meta["alerts"] = {"rows": sum(len(v) for d in by_sym.values() for v in d.values()), "stocks": len(by_sym),
                          "side": alert_side, "source": "uploaded alert file"}
    return summarise(trades, rejected, cfg, meta)


class BacktestJob:
    def __init__(self, store, settings, universe_fn, kite_fn=None):
        self.store, self.s, self.universe_fn, self.kite_fn = store, settings, universe_fn, kite_fn or (lambda: None)
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()

    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def status(self):
        return self.store.get("backtest_status", {"state": "IDLE"})

    def start(self, cfg: StrategyConfig, start: str, end: str, name: str = "", alerts: list | None = None,
              alert_side: str = "SHORT") -> tuple[bool, str]:
        if self.running():
            return False, "a backtest is already running"
        if not self.store.candle_coverage()["candles"]:
            return False, "no historical candles yet — download history first"
        if cfg.tf % self.s.history_tf:
            return False, f"signal timeframe must be a multiple of the {self.s.history_tf}-minute history"
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._run, args=(cfg, start, end, name, alerts, alert_side), daemon=True, name="backtest")
        self.thread.start()
        return True, "started"

    def cancel(self):
        self.stop_flag.set()

    def _run(self, cfg, start, end, name, alerts=None, alert_side="SHORT"):
        st = {"state": "RUNNING", "done": 0, "total": 0, "sym": "", "started": datetime.now(IST).isoformat()}
        self.store.set("backtest_status", st)

        def prog(i, n, sym):
            st.update(done=i, total=n, sym=sym)
            if i % 10 == 0:
                self.store.set("backtest_status", st)
        try:
            kite = self.kite_fn()
            fetch = None
            if kite is not None and cfg.instrument == "OPT" and cfg.opt_pricing == "kite":
                from .optreal import kite_fetcher
                fetch = kite_fetcher(kite, self.s.rate_per_sec)
            res = run(self.store, self.universe_fn(), cfg, self.s.charges, start, end, self.s.history_tf, prog,
                      self.stop_flag, alerts=alerts, alert_side=alert_side, opt_fetch=fetch)
            if self.stop_flag.is_set():
                self.store.set("backtest_status", {"state": "CANCELLED"})
                return
            rid = self.store.add_run(name or f"{start} → {end}", cfg.to_dict(), res["summary"] | {
                "eq_net": res["equity"]["net"], "opt_net": res["options"]["net"], "start": start, "end": end,
                "alerts": len(alerts) if alerts else 0}, res)
            self.store.set("backtest_status", {"state": "DONE", "run_id": rid, "finished": datetime.now(IST).isoformat()})
        except Exception as e:
            log.exception("backtest failed")
            self.store.set("backtest_status", {"state": "ERROR", "error": f"{type(e).__name__}: {e}"[:300]})
