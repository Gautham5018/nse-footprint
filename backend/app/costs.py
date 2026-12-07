"""Transaction charges (Zerodha-style intraday), so P&L and trade selection are NET of costs.

Rates are configurable (RiskConfig, env FP_*). Defaults reflect NSE/Zerodha intraday charges after the
1-Apr-2026 STT revision (futures STT 0.05% on the sell side). Verify against the broker's charge sheet
and override via env if they change.
"""
from __future__ import annotations

from .config import RiskConfig


def _rates(kind: str, c: RiskConfig):
    if kind == "FUT":
        return c.fut_stt_sell_pct, c.fut_exch_pct, c.fut_stamp_buy_pct
    return c.eq_stt_sell_pct, c.eq_exch_pct, c.eq_stamp_buy_pct


def order_brokerage(turnover: float, c: RiskConfig) -> float:
    return min(c.brokerage_per_order, turnover * c.brokerage_pct / 100)


def round_trip(kind: str, buy_px: float, sell_px: float, units: int, c: RiskConfig) -> float:
    """Total charges (₹) for one buy and one sell of `units`."""
    if not c.charges_enabled or units <= 0:
        return 0.0
    stt, exch, stamp = _rates(kind, c)
    buy_t, sell_t = buy_px * units, sell_px * units
    turnover = buy_t + sell_t
    brokerage = order_brokerage(buy_t, c) + order_brokerage(sell_t, c)
    exch_fee = turnover * exch / 100
    sebi = turnover * c.sebi_pct / 100
    gst = (brokerage + exch_fee + sebi) * c.gst_pct / 100
    return brokerage + sell_t * stt / 100 + exch_fee + sebi + gst + buy_t * stamp / 100


def per_unit(kind: str, px: float, units: int, c: RiskConfig) -> float:
    """Round-trip charges expressed in price points per unit — directly comparable with a stop distance."""
    units = max(units, 1)
    return round_trip(kind, px, px, units, c) / units
