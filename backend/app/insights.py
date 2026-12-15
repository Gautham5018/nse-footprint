"""Read-only reports built from stored data: slippage tracker, pre-market watchlist and the daily paper-vs-backtest
check. No market data is invented: a missing input shows as None/blank, never as a guess."""
from __future__ import annotations

from datetime import date, timedelta
from statistics import mean

from .instruments import INDEX_SYM


# ---------- slippage ----------
def slippage_report(closed: list[dict], assumed_pct_per_side: float) -> dict:
    """closed: CLOSED positions with qty > 0. Slippage = fill vs the price the strategy/backtest assumes, % of price,
    positive = worse for us. Entry reference = signal candle close (equity) or option LTP at decision; exit reference
    = stop/target level when hit, else the price at the exit decision."""
    rows = []
    for p in closed:
        if not p.get("qty"):
            continue
        e, x = p.get("entry_slip_pct"), p.get("exit_slip_pct")
        rows.append({"id": p["id"], "day": p["day"], "sym": p["sym"], "side": p["side"], "mode": p["mode"],
                     "instrument": p["instrument"], "exit_reason": p.get("exit_reason"), "qty": p["qty"],
                     "exp_entry": p.get("exp_entry"), "entry_px": p.get("entry_px"), "entry_slip_pct": e,
                     "entry_spread_pct": p.get("entry_spread_pct"),
                     "exp_exit": p.get("exp_exit"), "exit_px": p.get("exit_px"), "exit_slip_pct": x,
                     "exit_spread_pct": p.get("exit_spread_pct"),
                     "round_trip_pct": round(e + x, 4) if e is not None and x is not None else None,
                     "slip_cost": p.get("slip_cost"), "pnl": p.get("pnl")})
    measured = [r for r in rows if r["round_trip_pct"] is not None]

    def avg(k, rs=None):
        v = [r[k] for r in (rs if rs is not None else rows) if r[k] is not None]
        return round(mean(v), 4) if v else None

    by_reason = {}
    for r in measured:
        g = by_reason.setdefault(r["exit_reason"] or "?", [])
        g.append(r)
    summary = {
        "trades": len(rows), "measured": len(measured),
        "avg_entry_slip_pct": avg("entry_slip_pct"), "avg_exit_slip_pct": avg("exit_slip_pct"),
        "avg_round_trip_pct": avg("round_trip_pct", measured),
        "avg_entry_spread_pct": avg("entry_spread_pct"),
        "total_cost": round(sum(r["slip_cost"] or 0 for r in rows), 2),
        "assumed_round_trip_pct": round(2 * assumed_pct_per_side, 4),
    }
    if summary["avg_round_trip_pct"] is not None:
        summary["vs_assumption_pct"] = round(summary["avg_round_trip_pct"] - summary["assumed_round_trip_pct"], 4)
    return {"summary": summary, "by_exit_reason": [
        {"reason": k, "trades": len(v), "avg_exit_slip_pct": avg("exit_slip_pct", v),
         "avg_round_trip_pct": avg("round_trip_pct", v), "cost": round(sum(r["slip_cost"] or 0 for r in v), 2)}
        for k, v in sorted(by_reason.items())], "trades": list(reversed(rows))[:500]}


# ---------- watchlist ----------
def _buildup(dp, doi):
    if dp is None or doi is None:
        return None
    if doi > 0:
        return "short buildup" if dp < 0 else "long buildup"
    return "long unwinding" if dp < 0 else "short covering"


def watchlist(store, universe, today: str, live: dict | None = None) -> dict:
    """Pre-market view of the F&O list from stored DAILY data (history download): 5-day return vs NIFTY 50 and its
    rank (0 = weakest), previous day's range, trend vs 20/50-day averages, near-month futures OI change.
    `live`: optional {sym: (ltp, today_open)} from the running feed."""
    idx = [r for r in store.daily_closes(INDEX_SYM) if r[0] < today]
    n5 = idx[-1][1] / idx[-6][1] - 1 if len(idx) >= 6 else None
    ref_day = idx[-1][0] if idx else None
    rows = []
    for st in (universe.stocks.values() if universe else []):
        o = [r for r in store.daily_ohlc(st.sym, 60) if r[0] < today]
        if len(o) < 6:
            continue
        closes = [r[4] for r in o]
        d, po, ph, pl, pc, pv = o[-1]
        r5 = pc / closes[-6] - 1
        sma20 = mean(closes[-20:]) if len(closes) >= 20 else None
        sma50 = mean(closes[-50:]) if len(closes) >= 50 else None
        f = [r for r in store.fut_daily(st.sym, 6) if r[0] < today]
        dp = doi = None
        roll = False
        if len(f) >= 2 and f[-2][2]:
            dp = (f[-1][1] / f[-2][1] - 1) * 100
            doi = (f[-1][2] / f[-2][2] - 1) * 100
            roll = doi < -30                       # near-month contract switched or expiry unwinding
        lt = (live or {}).get(st.sym)
        rows.append({
            "sym": st.sym, "day": d, "close": pc, "prev_open": po, "prev_high": ph, "prev_low": pl,
            "prev_range_pct": round((ph - pl) / pc * 100, 2), "prev_chg_pct": round((pc / closes[-2] - 1) * 100, 2),
            "ret5_pct": round(r5 * 100, 2), "rs5_pct": round((r5 - n5) * 100, 2) if n5 is not None else None,
            "vs_sma20_pct": round((pc / sma20 - 1) * 100, 2) if sma20 else None,
            "downtrend": bool(sma20 and sma50 and pc < sma20 < sma50),
            "fut_chg_pct": round(dp, 2) if dp is not None else None, "oi_chg_pct": round(doi, 2) if doi is not None else None,
            "buildup": None if roll else _buildup(dp, doi), "rollover": roll,
            "ltp": lt[0] if lt else None, "today_chg_pct": round((lt[0] / pc - 1) * 100, 2) if lt and lt[0] else None,
            "vs_prev_high_pct": round((lt[0] / ph - 1) * 100, 2) if lt and lt[0] else None,
        })
    ranked = sorted([r for r in rows if r["rs5_pct"] is not None], key=lambda r: r["rs5_pct"])
    for i, r in enumerate(ranked):
        r["rank5"] = round(i / max(len(ranked) - 1, 1), 3)
    for r in rows:
        r.setdefault("rank5", None)
        r["pe_candidate"] = bool(r["rank5"] is not None and r["rank5"] <= 0.4)
    rows.sort(key=lambda r: (r["rank5"] is None, r["rank5"] if r["rank5"] is not None else 0))
    return {"ref_day": ref_day, "nifty_ret5_pct": round(n5 * 100, 2) if n5 is not None else None,
            "stocks": len(rows), "rows": rows,
            "note": "From daily candles stored by the history download (after each close). Rank 0 = weakest vs NIFTY "
                    "over 5 sessions; PE candidates = weakest 40%. OI is the near-month future; a fall of >30% is "
                    "flagged as rollover and not classified."}


# ---------- daily paper vs backtest ----------
def daily_check(closed: list[dict], bt_trades: list[dict], days: list[str]) -> list[dict]:
    """Per day: paper/live trades vs what the backtest (same settings, stored candles) took that day."""
    out = []
    for d in days:
        act = [p for p in closed if p["day"] == d and p.get("qty")]
        exp = [t for t in bt_trades if t["day"] == d and t.get("taken")]
        a_syms, e_syms = {p["sym"] for p in act}, {t["sym"] for t in exp}
        out.append({
            "day": d, "trades": len(act), "net": round(sum(p.get("pnl") or 0 for p in act), 2),
            "slip_cost": round(sum(p.get("slip_cost") or 0 for p in act), 2),
            "bt_trades": len(exp), "bt_net": round(sum(t.get("pnl") or 0 for t in exp), 2),
            "diff": round(sum(p.get("pnl") or 0 for p in act) - sum(t.get("pnl") or 0 for t in exp), 2),
            "both": ", ".join(sorted(a_syms & e_syms)), "only_paper": ", ".join(sorted(a_syms - e_syms)),
            "only_backtest": ", ".join(sorted(e_syms - a_syms)),
        })
    return out


def recent_days(closed: list[dict], store, n: int, today: str) -> list[str]:
    """Last n trading days that have stored candles, plus any day with closed trades."""
    have = [d for d in store.candle_days() if d <= today]
    ds = sorted(set(have[-n:]) | {p["day"] for p in closed if p["day"] >= (have[-n] if len(have) >= n else "")})
    return ds[-n:]
