"""Pre-trade risk checks and position sizing. Stops are never widened and size is never forced up to one lot."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from . import costs
from .config import IST, RiskConfig


def _hm(s: str):
    h, m = s.split(":")
    return int(h), int(m)


@dataclass
class Decision:
    ok: bool
    reason: str = ""
    lots: int = 0
    units: int = 0


class Risk:
    def __init__(self, cfg: RiskConfig):
        self.cfg = cfg

    def in_entry_window(self, now: datetime) -> bool:
        t = now.astimezone(IST)
        a, b = _hm(self.cfg.no_entries_before), _hm(self.cfg.no_entries_after)
        return (t.hour, t.minute) >= a and (t.hour, t.minute) < b

    def square_off_due(self, now: datetime) -> bool:
        t = now.astimezone(IST)
        return (t.hour, t.minute) >= _hm(self.cfg.square_off_at)

    def size(self, inst, entry: float, stop: float) -> Decision:
        per_unit = abs(entry - stop)
        if per_unit <= 0:
            return Decision(False, "INVALID_STOP")
        cost = costs.per_unit(inst.kind, entry, inst.lot_size if inst.kind == "FUT" else 100, self.cfg)
        if self.cfg.min_r_to_cost and per_unit < self.cfg.min_r_to_cost * cost:
            return Decision(False, f"STOP_TOO_SMALL_FOR_COSTS ({per_unit:g} < {self.cfg.min_r_to_cost:g}×{cost:.2f})")
        if inst.kind == "FUT":
            lots = math.floor(self.cfg.risk_per_trade / (per_unit * inst.lot_size))
            if lots < 1:
                return Decision(False, f"RISK_BUDGET_BELOW_ONE_LOT (1 lot risks ₹{per_unit * inst.lot_size:,.0f} > ₹{self.cfg.risk_per_trade:,.0f})")
            return Decision(True, lots=lots, units=lots * inst.lot_size)
        shares = math.floor(self.cfg.risk_per_trade / per_unit)
        cap = math.floor(self.cfg.capital * self.cfg.equity_leverage / entry)
        shares = min(shares, cap)
        if shares < 1:
            return Decision(False, "RISK_BUDGET_BELOW_ONE_SHARE")
        return Decision(True, lots=shares, units=shares)

    def check(self, now, inst, entry, stop, open_pos: list, day_pos: list, unrealised: float, killed: bool) -> Decision:
        if killed:
            return Decision(False, "KILL_SWITCH_ACTIVE")
        if not self.in_entry_window(now):
            return Decision(False, "OUTSIDE_ENTRY_WINDOW")
        if any(p["sym"] == inst.name for p in open_pos):
            return Decision(False, "ALREADY_IN_POSITION")
        if len(open_pos) >= self.cfg.max_open_positions:
            return Decision(False, "MAX_OPEN_POSITIONS")
        if len(day_pos) >= self.cfg.max_trades_per_day:
            return Decision(False, "MAX_TRADES_PER_DAY")
        realised = sum((p.get("pnl") or 0) for p in day_pos if p["status"] == "CLOSED")
        if realised + unrealised <= -self.cfg.max_daily_loss:
            return Decision(False, "MAX_DAILY_LOSS")
        streak = 0
        for p in sorted([p for p in day_pos if p["status"] == "CLOSED"], key=lambda p: p["closed"] or "", reverse=True):
            if (p.get("pnl") or 0) < 0:
                streak += 1
            else:
                break
        if streak >= self.cfg.max_consecutive_losses:
            return Decision(False, "CONSECUTIVE_LOSS_LOCKOUT")
        return self.size(inst, entry, stop)
