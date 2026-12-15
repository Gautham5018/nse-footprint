"""Position sizing and pre-trade risk checks, shared by the live engine and the backtester.

Stops are never widened and size is never forced up to one lot: a budget below one lot means no trade.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from .config import IST, StrategyConfig, hm


def eq_qty(cfg: StrategyConfig, entry: float, stop: float) -> int:
    cap = math.floor(cfg.margin_per_trade * cfg.eq_leverage / entry) if entry > 0 else 0
    if cfg.eq_sizing == "risk":
        per = abs(entry - stop)
        return max(min(math.floor(cfg.risk_per_trade / per) if per > 0 else 0, cap), 0)
    return max(cap, 0)


def opt_lots(cfg: StrategyConfig, premium: float, lot: int, delta: float, equity_qty: int) -> int:
    if premium <= 0 or lot <= 0:
        return 0
    if cfg.opt_sizing == "lots":
        n = cfg.opt_lots
    elif cfg.opt_sizing == "delta":
        n = max(round(equity_qty / (abs(delta) * lot)) if delta else 0, 0)
    else:
        n = max(math.floor(cfg.margin_per_trade / (premium * lot)), 0)
    if cfg.opt_max_premium > 0:                 # cap: fewer lots, or none — never forced up to a lot
        n = min(n, math.floor(cfg.opt_max_premium / (premium * lot)))
    return max(n, 0)


def opt_trail_floor(cfg: StrategyConfig, entry: float, peak: float) -> float | None:
    """Premium below which a long option exits: once the premium has gained opt_trail_act_pct %, keep
    opt_trail_keep_pct % of the best gain. None while the trail is not armed (or off)."""
    if cfg.opt_trail_act_pct <= 0 or not entry or peak - entry < entry * cfg.opt_trail_act_pct / 100:
        return None
    return entry + (peak - entry) * cfg.opt_trail_keep_pct / 100


def ret5_before(daily: list[tuple], day: str) -> float | None:
    """5-session return up to the last close BEFORE `day` (no look-ahead). Ranking stocks by this on one day is the
    same as ranking by return relative to NIFTY, since NIFTY's return is common to all of them."""
    closes = [c for d, c in daily if d < day][-6:]
    return closes[-1] / closes[0] - 1 if len(closes) == 6 and closes[0] else None


@dataclass
class Decision:
    ok: bool
    reason: str = ""


def in_entry_window(cfg: StrategyConfig, now: datetime) -> bool:
    t = now.astimezone(IST)
    return hm(cfg.entry_start) <= (t.hour, t.minute) <= hm(cfg.entry_end)


def square_off_due(cfg: StrategyConfig, now: datetime) -> bool:
    t = now.astimezone(IST)
    return (t.hour, t.minute) >= hm(cfg.square_off)


def check(cfg: StrategyConfig, sym: str, margin: float, open_pos: list, day_pos: list, unrealised: float,
          killed: bool) -> Decision:
    """Same limits, same order, as backtest.apply_portfolio."""
    if killed:
        return Decision(False, "KILL_SWITCH_ACTIVE")
    if any(p["sym"] == sym for p in open_pos):
        return Decision(False, "ALREADY_IN_POSITION")
    if len(day_pos) >= cfg.max_trades_per_day:
        return Decision(False, "MAX_TRADES_PER_DAY")
    if len(open_pos) >= cfg.max_open_positions:
        return Decision(False, "MAX_OPEN_POSITIONS")
    if sum(p.get("margin") or 0 for p in open_pos) + margin > cfg.capital + 1e-6:
        return Decision(False, "CAPITAL_IN_USE")
    realised = sum((p.get("pnl") or 0) for p in day_pos if p["status"] == "CLOSED")
    if realised + unrealised <= -cfg.max_daily_loss:
        return Decision(False, "MAX_DAILY_LOSS")
    streak = 0
    for p in sorted([p for p in day_pos if p["status"] == "CLOSED"], key=lambda p: p["closed"] or "", reverse=True):
        if (p.get("pnl") or 0) < 0:
            streak += 1
        else:
            break
    if streak >= cfg.max_consecutive_losses:
        return Decision(False, "CONSECUTIVE_LOSS_LOCKOUT")
    return Decision(True)
