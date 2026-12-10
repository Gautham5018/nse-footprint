"""Transaction charges (Zerodha-style intraday) so every P&L figure is NET of costs.

kind = "EQ" (equity intraday, MIS) or "OPT" (stock options, premium turnover). Rates live in config.Charges.
"""
from __future__ import annotations

from .config import Charges


def round_trip(kind: str, buy_px: float, sell_px: float, units: int, c: Charges) -> float:
    """Total charges (₹) for one buy and one sell of `units` (shares, or option quantity = lots × lot size)."""
    if not c.enabled or units <= 0:
        return 0.0
    buy_t, sell_t = buy_px * units, sell_px * units
    turnover = buy_t + sell_t
    if kind == "OPT":
        brokerage = (c.brokerage_per_order if buy_t > 0 else 0) + (c.brokerage_per_order if sell_t > 0 else 0)
        stt, exch, stamp = c.opt_stt_sell_pct, c.opt_exch_pct, c.opt_stamp_buy_pct
    else:
        brokerage = min(c.brokerage_per_order, buy_t * c.eq_brokerage_pct / 100) + \
            min(c.brokerage_per_order, sell_t * c.eq_brokerage_pct / 100)
        stt, exch, stamp = c.eq_stt_sell_pct, c.eq_exch_pct, c.eq_stamp_buy_pct
    exch_fee = turnover * exch / 100
    sebi = turnover * c.sebi_pct / 100
    gst = (brokerage + exch_fee + sebi) * c.gst_pct / 100
    return brokerage + sell_t * stt / 100 + exch_fee + sebi + gst + buy_t * stamp / 100
