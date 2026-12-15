"""How much a backtest result can be trusted: period consistency, dependence on a few big winners, and a Monte Carlo
of the same trades (order shuffled for drawdown/streaks, resampled with replacement for the spread of net P&L).

Inputs are the TAKEN trades' net P&L in time order. Everything is deterministic (seeded) so a saved run reproduces.
"""
from __future__ import annotations

import random
from datetime import date


def _pf(xs):
    w = sum(x for x in xs if x > 0)
    l = -sum(x for x in xs if x < 0)
    return round(w / l, 2) if l else None


def max_dd(xs) -> float:
    cum = peak = dd = 0.0
    for x in xs:
        cum += x
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    return dd


def streaks(xs) -> tuple[int, int]:
    """(longest losing streak, longest winning streak)."""
    lose = win = bl = bw = 0
    for x in xs:
        if x < 0:
            lose, win = lose + 1, 0
        elif x > 0:
            win, lose = win + 1, 0
        bl, bw = max(bl, lose), max(bw, win)
    return bl, bw


def _pct(sorted_xs, q):
    if not sorted_xs:
        return None
    i = min(len(sorted_xs) - 1, max(0, round(q * (len(sorted_xs) - 1))))
    return sorted_xs[i]


def robustness(trades: list[tuple[str, float]], capital: float, sims: int = 1000, seed: int = 7) -> dict:
    """trades: (day 'YYYY-MM-DD', net P&L) in entry order."""
    pnls = [p for _, p in trades]
    n = len(pnls)
    if n == 0:
        return {"trades": 0}
    # weekly
    weeks: dict[str, list[float]] = {}
    for d, p in trades:
        y, w, _ = date.fromisoformat(d).isocalendar()
        weeks.setdefault(f"{y}-W{w:02d}", []).append(p)
    cum, weekly = 0.0, []
    for k in sorted(weeks):
        v = sum(weeks[k])
        cum += v
        weekly.append({"week": k, "trades": len(weeks[k]), "net": round(v, 2), "cum": round(cum, 2)})
    # halves by calendar day (a day is never split)
    days = sorted({d for d, _ in trades})
    mid = days[len(days) // 2] if len(days) > 1 else days[0]
    h1 = [p for d, p in trades if d < mid]
    h2 = [p for d, p in trades if d >= mid]
    halves = [{"half": f"{days[0]} → {max([d for d in days if d < mid], default=days[0])}", "trades": len(h1),
               "net": round(sum(h1), 2), "pf": _pf(h1)},
              {"half": f"{mid} → {days[-1]}", "trades": len(h2), "net": round(sum(h2), 2), "pf": _pf(h2)}]
    # dependence on the biggest winners
    desc = sorted(pnls, reverse=True)
    net = sum(pnls)
    pos = sum(p for p in pnls if p > 0)
    top = {f"ex_top{k}": round(net - sum(desc[:k]), 2) for k in (1, 3, 5, 10) if n > k}
    top["top10_share_of_gross_profit_pct"] = round(sum(x for x in desc[:10] if x > 0) / pos * 100, 1) if pos else None
    lose, win = streaks(pnls)
    # Monte Carlo
    rng = random.Random(seed)
    dds, ls, nets = [], [], []
    xs = list(pnls)
    for _ in range(sims):
        rng.shuffle(xs)
        dds.append(max_dd(xs))
        ls.append(streaks(xs)[0])
        nets.append(sum(rng.choice(pnls) for _ in range(n)))
    dds.sort()
    ls.sort()
    nets.sort()
    mc = {
        "sims": sims,
        "dd_median": round(_pct(dds, 0.5), 2), "dd_p95": round(_pct(dds, 0.05), 2), "dd_worst": round(dds[0], 2),
        "dd_p95_pct_capital": round(_pct(dds, 0.05) / capital * 100, 2) if capital else None,
        "losing_streak_median": _pct(ls, 0.5), "losing_streak_p95": _pct(ls, 0.95),
        "net_p5": round(_pct(nets, 0.05), 2), "net_median": round(_pct(nets, 0.5), 2), "net_p95": round(_pct(nets, 0.95), 2),
        "prob_loss_pct": round(sum(1 for v in nets if v < 0) / sims * 100, 1),
        "net_hist": _hist(nets, 24),
        "dd_hist": _hist(dds, 24),
    }
    return {"trades": n, "net": round(net, 2), "weekly": weekly, "halves": halves, "concentration": top,
            "max_losing_streak": lose, "max_winning_streak": win, "actual_max_dd": round(max_dd(pnls), 2),
            "monte_carlo": mc}


def _hist(sorted_xs, bins):
    lo, hi = sorted_xs[0], sorted_xs[-1]
    if hi <= lo:
        return [{"lo": round(lo, 2), "hi": round(hi, 2), "n": len(sorted_xs)}]
    w = (hi - lo) / bins
    out = [{"lo": round(lo + i * w, 2), "hi": round(lo + (i + 1) * w, 2), "n": 0} for i in range(bins)]
    for v in sorted_xs:
        out[min(bins - 1, int((v - lo) / w))]["n"] += 1
    return out
