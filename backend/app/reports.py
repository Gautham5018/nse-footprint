"""P&L aggregation for the live/paper journal. Figures are NET of charges (brokerage, STT, exchange, stamp, SEBI, GST)."""
from __future__ import annotations

from datetime import date


def _period(day: str, kind: str) -> str:
    d = date.fromisoformat(day)
    if kind == "weekly":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    if kind == "monthly":
        return day[:7]
    return day


def risk_of(p) -> float:
    return abs((p.get("entry_spot") or 0) - (p.get("stop0") or 0))


def pnl_report(closed: list[dict]) -> dict:
    """closed: CLOSED positions (dicts with day, pnl, setup, mode, ...), any order."""
    closed = [p for p in closed if p.get("qty")]
    closed = sorted(closed, key=lambda p: (p["day"], p.get("closed") or ""))
    out = {}
    for kind in ("daily", "weekly", "monthly"):
        rows = {}
        for p in closed:
            k = _period(p["day"], kind)
            r = rows.setdefault(k, {"period": k, "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0, "best": None, "worst": None})
            v = p.get("pnl") or 0.0
            r["trades"] += 1
            r["wins"] += v > 0
            r["losses"] += v < 0
            r["pnl"] += v
            r["best"] = v if r["best"] is None else max(r["best"], v)
            r["worst"] = v if r["worst"] is None else min(r["worst"], v)
        cum = 0.0
        lst = []
        for r in rows.values():
            cum += r["pnl"]
            lst.append(r | {"pnl": round(r["pnl"], 2), "cum": round(cum, 2),
                            "win_rate": round(r["wins"] / r["trades"] * 100, 1) if r["trades"] else 0.0})
        out[kind] = lst
    eq, peak, dd, cum = [], 0.0, 0.0, 0.0
    for p in closed:
        cum += p.get("pnl") or 0.0
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
        eq.append({"t": p.get("closed") or p["day"], "cum": round(cum, 2)})
    wins = [p["pnl"] for p in closed if (p.get("pnl") or 0) > 0]
    losses = [p["pnl"] for p in closed if (p.get("pnl") or 0) < 0]
    out["equity"] = eq
    out["summary"] = {
        "trades": len(closed), "pnl": round(cum, 2), "max_drawdown": round(dd, 2),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else 0.0,
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses else None,
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
    }
    return out


def group_stats(closed: list[dict]) -> list[dict]:
    """By side × instrument × mode: trades, win rate, P&L, average R (R measured on the underlying)."""
    by = {}
    for p in closed:
        if not p.get("qty"):
            continue
        k = (p["side"], p.get("instrument", ""), p.get("mode", ""))
        g = by.setdefault(k, {"side": k[0], "instrument": k[1], "mode": k[2], "trades": 0, "wins": 0, "pnl": 0.0,
                              "rs": [], "gross_win": 0.0, "gross_loss": 0.0})
        v = p.get("pnl") or 0.0
        g["trades"] += 1
        g["wins"] += v > 0
        g["pnl"] += v
        g["gross_win" if v > 0 else "gross_loss"] += v
        r = risk_of(p)
        if r and p.get("exit_spot"):
            sgn = 1 if p["side"] == "LONG" else -1
            g["rs"].append(sgn * (p["exit_spot"] - p["entry_spot"]) / r)
    return [{"side": g["side"], "instrument": g["instrument"], "mode": g["mode"], "trades": g["trades"],
             "pnl": round(g["pnl"], 2), "win_rate": round(g["wins"] / g["trades"] * 100, 1),
             "avg_r": round(sum(g["rs"]) / len(g["rs"]), 2) if g["rs"] else None,
             "profit_factor": round(g["gross_win"] / -g["gross_loss"], 2) if g["gross_loss"] else None}
            for g in sorted(by.values(), key=lambda g: -g["pnl"])]
