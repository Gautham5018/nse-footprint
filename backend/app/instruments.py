"""F&O stock universe and option contracts, built from the Kite instrument master (never hardcoded).

The universe is every NSE equity that has stock options on NFO. For each stock we keep its NSE token, tick size,
F&O lot size and the listed option contracts (expiry, strike, type, token). A copy is cached in the data dir so the
backtester can read lot sizes and strike steps without a Kite session.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path


@dataclass
class Opt:
    tradingsymbol: str
    token: int
    expiry: str           # YYYY-MM-DD
    strike: float
    kind: str             # CE / PE
    lot_size: int
    tick_size: float


@dataclass
class Stock:
    sym: str
    token: int
    tick_size: float
    lot_size: int
    options: list[Opt] = field(default_factory=list)
    fut_token: int = 0          # near-month future (for OI); 0 when unknown
    fut_symbol: str = ""

    def strike_step(self) -> float | None:
        """Most common gap between neighbouring strikes of the nearest expiry."""
        if not self.options:
            return None
        e = min(o.expiry for o in self.options)
        ks = sorted({o.strike for o in self.options if o.expiry == e})
        gaps = [round(b - a, 4) for a, b in zip(ks, ks[1:]) if b > a]
        return Counter(gaps).most_common(1)[0][0] if gaps else None

    def expiries(self) -> list[str]:
        return sorted({o.expiry for o in self.options})

    def pick_option(self, side: str, spot: float, today: date, roll_days: int) -> Opt | None:
        """ATM option for a signal: CE for LONG, PE for SHORT, nearest expiry at least `roll_days` away."""
        kind = "CE" if side == "LONG" else "PE"
        exps = [e for e in self.expiries() if (date.fromisoformat(e) - today).days >= roll_days]
        if not exps:
            return None
        cands = [o for o in self.options if o.expiry == exps[0] and o.kind == kind]
        if not cands:
            return None
        return min(cands, key=lambda o: (abs(o.strike - spot), o.strike))


INDEX_SYM = "NIFTY 50"


class Universe:
    def __init__(self, stocks: dict[str, Stock], as_of: str, index_token: int = 0):
        self.stocks, self.as_of, self.index_token = stocks, as_of, index_token

    @classmethod
    def from_masters(cls, nfo: list[dict], nse: list[dict], today: date) -> "Universe":
        eq = {r["tradingsymbol"]: r for r in nse if r.get("segment") == "NSE" and r.get("instrument_type") == "EQ"}
        stocks: dict[str, Stock] = {}
        for r in nfo:
            name = r.get("name")
            if name not in eq or r.get("segment") != "NFO-OPT" or not r.get("expiry"):
                continue
            exp = r["expiry"] if isinstance(r["expiry"], date) else date.fromisoformat(str(r["expiry"])[:10])
            if exp < today:
                continue
            e = eq[name]
            st = stocks.get(name)
            if st is None:
                st = stocks[name] = Stock(name, int(e["instrument_token"]), float(e["tick_size"]), int(r["lot_size"]))
            st.options.append(Opt(r["tradingsymbol"], int(r["instrument_token"]), exp.isoformat(), float(r["strike"]),
                                  r["instrument_type"], int(r["lot_size"]), float(r["tick_size"])))
        futs: dict[str, tuple] = {}
        for r in nfo:
            if r.get("segment") != "NFO-FUT" or r.get("name") not in stocks or not r.get("expiry"):
                continue
            exp = r["expiry"] if isinstance(r["expiry"], date) else date.fromisoformat(str(r["expiry"])[:10])
            if exp >= today and (r["name"] not in futs or exp < futs[r["name"]][0]):
                futs[r["name"]] = (exp, int(r["instrument_token"]), r["tradingsymbol"])
        for name, (_, tok, ts) in futs.items():
            stocks[name].fut_token, stocks[name].fut_symbol = tok, ts
        for st in stocks.values():                      # keep the two nearest expiries (memory)
            keep = set(st.expiries()[:2])
            st.options = [o for o in st.options if o.expiry in keep]
        idx = next((int(r["instrument_token"]) for r in nse
                    if r.get("segment") == "INDICES" and r.get("tradingsymbol") == INDEX_SYM), 0)
        return cls(stocks, today.isoformat(), idx)

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"as_of": self.as_of, "index_token": self.index_token,
                                    "stocks": [asdict(s) for s in self.stocks.values()]}))

    @classmethod
    def load(cls, path: Path) -> "Universe | None":
        if not path.exists():
            return None
        d = json.loads(path.read_text())
        stocks = {}
        for s in d["stocks"]:
            opts = [Opt(**o) for o in s.pop("options")]
            stocks[s["sym"]] = Stock(**s, options=opts)
        return cls(stocks, d["as_of"], int(d.get("index_token") or 0))

    def select(self, universe: str, custom: list[str]) -> list[Stock]:
        if universe == "custom" and custom:
            return [self.stocks[s] for s in custom if s in self.stocks]
        return sorted(self.stocks.values(), key=lambda s: s.sym)

    def history_rows(self) -> list[tuple]:
        """(sym, token, future token) for the history download, NIFTY 50 first when known."""
        rows = [(INDEX_SYM, self.index_token, 0)] if self.index_token else []
        return rows + [(s.sym, s.token, s.fut_token) for s in sorted(self.stocks.values(), key=lambda s: s.sym)]

    def by_token(self) -> dict[int, Stock]:
        return {s.token: s for s in self.stocks.values()}
