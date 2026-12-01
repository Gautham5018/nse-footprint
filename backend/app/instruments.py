"""Instrument resolution from the Kite instrument master. Lot sizes, tick sizes and expiries are read, never assumed."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import date


@dataclass
class Inst:
    name: str              # display key, e.g. NIFTY FUT or RELIANCE
    token: int
    exchange: str          # NFO / NSE
    tradingsymbol: str
    kind: str              # FUT / EQ
    lot_size: int
    tick_size: float
    row: float             # footprint row height in price units
    expiry: str = ""

    def to_dict(self):
        return asdict(self)


NICE = [0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50]


def auto_row(price: float, tick: float, target_frac: float = 0.0005) -> float:
    """Row ≈ 0.05% of price, snapped to a 'nice' multiple of the tick size."""
    want = max(price * target_frac, tick)
    for n in NICE:
        if n >= want - 1e-9 and abs(round(n / tick) * tick - n) < 1e-9:
            return n
    return NICE[-1]


def resolve(nfo: list[dict], nse: list[dict], index_futs: list[str], stocks: list[str], ltp: dict,
            row_override, today: date) -> list[Inst]:
    out = []
    for u in index_futs:
        futs = [r for r in nfo if r.get("segment") == "NFO-FUT" and r.get("name") == u and r["expiry"] and r["expiry"] >= today]
        if not futs:
            continue
        f = min(futs, key=lambda r: r["expiry"])
        tick = float(f["tick_size"])
        px = ltp.get(f["instrument_token"], 0) or 0
        row = row_override(u) or auto_row(px or 20000, tick)
        out.append(Inst(f"{u} FUT", int(f["instrument_token"]), "NFO", f["tradingsymbol"], "FUT", int(f["lot_size"]), tick, row,
                        str(f["expiry"])))
    by_sym = {r["tradingsymbol"]: r for r in nse if r.get("segment") == "NSE" and r.get("instrument_type") == "EQ"}
    for s in stocks:
        r = by_sym.get(s)
        if not r:
            continue
        tick = float(r["tick_size"])
        px = ltp.get(r["instrument_token"], 0) or 0
        row = row_override(s) or auto_row(px or 1000, tick)
        out.append(Inst(s, int(r["instrument_token"]), "NSE", s, "EQ", 1, tick, row))
    return out
