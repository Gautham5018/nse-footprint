"""Options lab — PAPER ONLY. Expiry-day and intraday-OI option-buying strategies evaluated on the agent's own
1-minute capture (index spot, index futures with OI, option chain around ATM with OI/bid/ask).

These strategies are research candidates. They never reach the execution engine or its live gate. Live results
accumulate in the paper book; `replay_days()` runs the identical logic over every recorded day and reports per
strategy against the same promotion gates the OI research uses. Nothing is promoted automatically.

Strategies (one decision per closed 1-minute bar, nearest expiry, entry at that minute's ASK + slippage,
exits at BID - slippage; stop checked before target inside a bar; time exit 15:20):

  HERO_ZERO    expiry day only, 13:30-14:45: spot closes beyond the day's high (low) → buy the OTM CE (PE) nearest
               to ATM whose ask ≤ 0.08% of spot (≥ 0.01%). Size: ₹2,000 premium budget. No stop (premium is the
               risk). Exit at 5× premium or 15:20.
  GAMMA_BLAST  expiry day only, 13:00-14:30: the last 60 minutes ranged ≤ 0.35% of spot, then spot closes beyond
               that range with futures buy/sell volume agreeing → ATM option. Stop -30% premium, target +100%.
  OI_WALL_BREAK  09:45-14:30, any day: spot closes through the max-OI CE strike above (PE strike below) and that
               strike's OI is ≥ 5% below its day-open OI (writers covering) → ATM option. Stop -35%, target +70%.
  PCR_SHIFT    10:00-14:00: put/call OI ratio (captured strikes, nearest expiry) moves ≥ 0.15 from its 09:30 value,
               spot on the same side of the day open → ATM option. Stop -35%, target +70%. Once a day.
  FUT_BUILDUP  15-minute checkpoints 09:45-14:30: futures price ≥ +0.15% with OI ≥ +1% (long buildup) → CE;
               price ≤ -0.15% with OI ≥ +1% (short buildup) → PE. Stop -35%, target +70%. Max 2 a day.

Non-Hero-Zero trades are sized at ONE LOT so the edge is measured per lot; each records `lot_risk` (premium × stop%
× lot) next to the agent's ₹ risk-per-trade budget so it is clear when a trade could not be taken live at the
current capital. Labels: RECORDED OPTION DATA (replay) / PAPER (live).
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime
from pathlib import Path

import numpy as np
import pandas as pd
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

SLIP = 0.0025
HERO_BUDGET = 2000.0
LABEL_REPLAY = "RECORDED OPTION DATA BACKTEST (agent's own 1-minute capture; paper fills at ask/bid)"
LABEL_LIVE = "PAPER — live option data, no real orders"
GATES = {"min_oos_trades": 30, "min_oos_r": 0.05, "min_oos_t": 2.0, "min_is_r": 0.03, "min_is_t": 1.5}

RULES = {
    "HERO_ZERO": dict(stop=None, target=4.0, budget=HERO_BUDGET, start="13:30", end="14:45", expiry_only=True),
    "GAMMA_BLAST": dict(stop=0.30, target=1.00, start="13:00", end="14:30", expiry_only=True),
    "OI_WALL_BREAK": dict(stop=0.35, target=0.70, start="09:45", end="14:30", expiry_only=False),
    "PCR_SHIFT": dict(stop=0.35, target=0.70, start="10:00", end="14:00", expiry_only=False),
    "FUT_BUILDUP": dict(stop=0.35, target=0.70, start="09:45", end="14:30", expiry_only=False),
}
MAX_PER_DAY = {"HERO_ZERO": 1, "GAMMA_BLAST": 1, "OI_WALL_BREAK": 2, "PCR_SHIFT": 1, "FUT_BUILDUP": 2}
EXIT_AT = "15:20"

# Exit research: every non-Hero signal is also followed under each of these exit policies in parallel (paper only).
# "A" is the live rule and must equal the trade itself; the others never change what the paper book does.
# A different policy replaces A only after it passes the same gates (both halves) — see variant_gates().
EXIT_VARIANTS = {
    "A": "Current: option stop / target from the strategy rule",
    "B": "Index stop 0.25% against entry; option floor -60%; option target from the rule",
    "C": "Option stop from the rule; at +20% stop moves to cost, then trails 25% below the best price; no target",
    "D": "A, plus one re-entry after a stop if the index goes back beyond the entry level before the entry window ends",
    "E": "Index target 0.40% / index stop 0.25%; option floor -60%",
    "F": "Scaled to the underlying: index target 0.5 x ATR(14 days) / stop 0.3 x ATR; option floor -60%",
}
VAR_ATR_TARGET = 0.5
VAR_ATR_STOP = 0.3
ATR_DAYS = 14
# Entry checks (failures are still followed as tracked-only "shadow" trades)
COUNTER_MOVE = 0.0030                                    # skip if the underlying moved >= 0.30% against the signal in 5 min
COUNTER_MOVE_MIN = 5
MAX_LOT_RISK_PCT = 5.0                                   # skip if one lot risks more than 5% of capital at the rule stop
OPT_KINDS = ("INDEX_OPT", "STOCK_OPT")
FUT_KINDS = ("INDEX_FUT", "STOCK_FUT")
VAR_INDEX_STOP = 0.0025
VAR_INDEX_TARGET = 0.0040
VAR_FLOOR = 0.60
VAR_BE_AT = 0.20
VAR_TRAIL = 0.25
NO_VARIANTS = {"HERO_ZERO"}                              # no-stop lottery ticket: variants don't apply


def _hm(t) -> str:
    return t.strftime("%H:%M")


@dataclass
class Quote:
    token: int
    symbol: str
    exchange: str
    strike: float
    opt: str
    close: float
    bid: float | None
    ask: float | None
    high: float
    low: float
    oi: float | None
    oi_day_open: float | None


@dataclass
class UState:
    """Per-underlying intraday state, rebuilt each day."""
    spot: list = field(default_factory=list)              # (minute, o, h, l, c)
    fut: list = field(default_factory=list)               # (minute, close, oi, buy_est, sell_est)
    chain: dict = field(default_factory=dict)             # (strike, opt) -> Quote  (nearest expiry only)
    expiry: str | None = None
    day_open: float | None = None
    pcr_base: float | None = None
    fired: dict = field(default_factory=lambda: defaultdict(int))


class Lab:
    def __init__(self, lot_size_fn, charges_fn, risk_budget: float, index_tokens: dict[int, str], enabled=None,
                 underlyings=None, daily_bars=None, max_lot_risk: float | None = None):
        self.lot_size = lot_size_fn          # (underlying, expiry_str) -> int
        self.charges = charges_fn            # (buy, sell, qty, exchange) -> float
        self.risk_budget = risk_budget
        self.index_tokens = index_tokens     # token -> underlying
        self.day: date | None = None
        self.u: dict[str, UState] = {}
        self.open: list[dict] = []
        self.closed: list[dict] = []
        self.signals: list[dict] = []
        self.trading = True                  # False while warming up from today's recorded bars
        self.enabled = set(enabled or RULES)
        self.only = set(underlyings) if underlyings else None   # None = every underlying in the data
        self.daily_bars = daily_bars or {}  # underlying -> [[iso_date, high, low, close], ...] (Kite daily candles)
        self.max_lot_risk = max_lot_risk
        self.vopen: list[dict] = []          # exit-variant legs still running
        self.vclosed: list[dict] = []        # finished exit-variant legs

    # ------------------------------------------------------------------ ingest
    def on_minute_rows(self, df: pd.DataFrame):
        """df: closed 1-minute bars (capture format) joined with instrument metadata (kind, underlying, ...)."""
        if df is None or df.empty:
            return
        df = df.copy()
        df["minute"] = pd.to_datetime(df["minute"])
        hm = df["minute"].dt.strftime("%H:%M")
        df = df[(hm >= "09:15") & (hm <= "15:30")]
        for m, g in df.sort_values("minute").groupby("minute", sort=True):
            self._ingest(m.to_pydatetime(), g)
            self._step(m.to_pydatetime())

    def _reset_day(self, d: date):
        self.day, self.u = d, {}

    def _ingest(self, m: datetime, g: pd.DataFrame):
        if self.day != m.date():
            self._reset_day(m.date())
        for r in g.itertuples(index=False):
            tok = int(r.token)
            kind = getattr(r, "kind", None)
            u = self.index_tokens.get(tok) or (getattr(r, "underlying", None) if kind == "STOCK" else None)
            if u:
                if self.only is not None and u not in self.only:
                    continue
                st = self.u.setdefault(u, UState())
                if st.spot and st.spot[-1][0] >= m:
                    if st.spot[-1][0] == m:
                        m0, o0, h0, l0, _ = st.spot[-1]
                        st.spot[-1] = (m0, o0, max(h0, r.high), min(l0, r.low), r.close)
                    continue
                st.spot.append((m, r.open, r.high, r.low, r.close))
                if st.day_open is None:
                    st.day_open = r.open
                continue
            und = getattr(r, "underlying", None)
            if not isinstance(und, str) or (self.only is not None and und not in self.only):
                continue
            if kind not in FUT_KINDS and kind not in OPT_KINDS:
                continue
            st = self.u.setdefault(und, UState())
            if kind in FUT_KINDS:
                if st.fut and st.fut[-1][0] >= m:
                    continue
                st.fut.append((m, r.close, r.oi, r.buy_vol_est or 0, r.sell_vol_est or 0))
            else:
                exp = str(r.expiry)[:10]
                if exp < m.date().isoformat():
                    continue
                if st.expiry is None or exp < st.expiry:
                    st.expiry, st.chain = exp, {}
                if exp != st.expiry:
                    continue
                key = (float(r.strike), r.opt)
                prev = st.chain.get(key)
                oi = r.oi if r.oi == r.oi else None
                oi0 = prev.oi_day_open if prev and prev.oi_day_open else (r.oi_open if r.oi_open == r.oi_open else oi)
                st.chain[key] = Quote(tok, r.symbol, r.exchange, float(r.strike), r.opt, float(r.close),
                                      _num(r.bid), _num(r.ask), float(r.high), float(r.low), oi, oi0)

    # ------------------------------------------------------------------ decisions
    def _step(self, m: datetime):
        for st in self.u.values():                       # PCR reference = first reading at or after 09:30
            if st.pcr_base is None and _hm(m) >= "09:30" and st.chain:
                st.pcr_base = _pcr_now(st)
        self._manage(m)
        if not self.trading:
            return
        for u, st in self.u.items():
            if len(st.spot) < 2 or not st.chain:
                continue
            expiry_day = st.expiry == m.date().isoformat()
            for name, fn in (("HERO_ZERO", _hero), ("GAMMA_BLAST", _gamma), ("OI_WALL_BREAK", _wall),
                             ("PCR_SHIFT", _pcr), ("FUT_BUILDUP", _buildup)):
                rule = RULES[name]
                if name not in self.enabled or (rule["expiry_only"] and not expiry_day):
                    continue
                if not (rule["start"] <= _hm(m) <= rule["end"]) or st.fired[name] >= MAX_PER_DAY[name]:
                    continue
                if any(p["underlying"] == u and p["strategy"] == name for p in self.open):
                    continue
                d = fn(st, m)
                if d:
                    self._enter(u, st, name, d, m)

    def _enter(self, u, st: UState, name, d: dict, m: datetime):
        """Every signal is logged. Signals that pass the checks become PAPER trades; the rest are tracked as SHADOW
        trades (same rules, same prices) so their would-be outcome is known, but they never count as paper P&L."""
        st.fired[name] += 1
        q: Quote = d["quote"]
        rule = RULES[name]
        ask = q.ask or q.close
        sid = f"{m:%Y-%m-%d}:{u}:{name}:{m:%H%M}"
        sig = {"id": sid, "at": m.isoformat(), "day": m.date().isoformat(), "underlying": u, "strategy": name,
               "side": d["side"], "symbol": q.symbol, "strike": q.strike, "expiry": st.expiry,
               "spot": round(st.spot[-1][4], 2) if st.spot else None, "ask": q.ask, "bid": q.bid,
               "reason": d["reason"], "decision": None, "trade_id": None, "outcome": None}
        self.signals.append(sig)
        if not ask or ask <= 0:
            sig["decision"] = "NO_QUOTE"
            return
        try:
            lot = int(self.lot_size(u, st.expiry))
        except (LookupError, ValueError, TypeError):
            lot = 0
        if not lot:
            sig["decision"] = "NO_LOT_SIZE"
            return
        decision = "PAPER"
        mv = _counter_move(st, m, d["side"])
        if q.bid and q.ask and (q.ask - q.bid) / ((q.ask + q.bid) / 2) > 0.05:
            decision = "SKIPPED_SPREAD_TOO_WIDE"
        elif mv is not None and mv >= COUNTER_MOVE:
            decision = "SKIPPED_SHARP_COUNTER_MOVE"
            sig["reason"] += f"; underlying moved {mv:.2%} against it in {COUNTER_MOVE_MIN} min"
        entry = ask * (1 + SLIP)
        lots = 1
        if name == "HERO_ZERO":
            lots = math.floor(rule["budget"] / (entry * lot))
            if lots < 1:
                lots, decision = 1, "SKIPPED_BUDGET_BELOW_ONE_LOT"
        qty = lots * lot
        stop = entry * (1 - rule["stop"]) if rule["stop"] else None
        target = entry * (1 + rule["target"])
        lot_risk = (entry - stop) * lot if stop else entry * lot
        if decision == "PAPER" and name != "HERO_ZERO" and self.max_lot_risk and lot_risk > self.max_lot_risk:
            decision = "SKIPPED_LOT_RISK_OVER_CAP"
        pos = {"id": sid, "signal_id": sid, "shadow": decision != "PAPER", "day": m.date().isoformat(), "underlying": u,
               "strategy": name, "side": d["side"], "symbol": q.symbol, "token": q.token, "exchange": q.exchange,
               "strike": q.strike, "opt": q.opt, "expiry": st.expiry, "entry_at": m.isoformat(), "entry": round(entry, 2),
               "lots": lots, "qty": qty, "stop": round(stop, 2) if stop else None, "target": round(target, 2),
               "risk": round((entry - stop) * qty if stop else entry * qty, 2), "lot_risk": round(lot_risk, 2),
               "within_budget": bool(name == "HERO_ZERO" or lot_risk <= self.risk_budget), "reason": d["reason"],
               "last": round(entry, 2)}
        pos["shadow"] = decision != "PAPER"
        sig.update(decision=decision, trade_id=sid, entry=round(entry, 2), lots=lots)
        self.open.append(pos)
        if name not in NO_VARIANTS and st.spot:
            self._open_variants(pos, st, m)

    def _manage(self, m: datetime):
        keep = []
        for p in self.open:
            if m.isoformat() <= p["entry_at"]:
                keep.append(p)
                continue
            st = self.u.get(p["underlying"])
            q = st.chain.get((p["strike"], p["opt"])) if st else None
            if q is None:
                keep.append(p)
                continue
            p["last"] = q.bid or q.close
            px = reason = None
            if p["stop"] and q.low <= p["stop"]:
                px, reason = p["stop"], "STOP"
            elif q.high >= p["target"]:
                px, reason = p["target"], "TARGET"
            elif _hm(m) >= EXIT_AT:
                px, reason = (q.bid or q.close), "TIME"
            if px is None:
                keep.append(p)
                continue
            self._close(p, px * (1 - SLIP), reason, m)
        self.open = keep
        self._manage_variants(m)

    def _close(self, p, px, reason, m):
        gross = (px - p["entry"]) * p["qty"]
        ch = self.charges(p["entry"], px, p["qty"], p["exchange"])
        p.update(exit=round(px, 2), exit_at=m.isoformat(), exit_reason=reason, gross=round(gross, 2),
                 charges=round(ch, 2), net=round(gross - ch, 2), r=round((gross - ch) / p["risk"], 3) if p["risk"] else None)
        self.closed.append(p)
        for sg in reversed(self.signals):
            if sg["id"] == p.get("signal_id"):
                sg["outcome"] = {"exit": p["exit"], "exit_at": p["exit_at"], "exit_reason": reason, "net": p["net"], "r": p["r"]}
                break

    def end_of_day(self, m: datetime):
        """Close anything still open (data stopped before 15:20) at the last quote."""
        for p in list(self.open):
            st = self.u.get(p["underlying"])
            q = st.chain.get((p["strike"], p["opt"])) if st else None
            self._close(p, (q.bid or q.close if q else p["last"]) * (1 - SLIP), "EOD", m)
        self.open = []
        for v in list(self.vopen):
            if v["phase"] == "IN":
                st = self.u.get(v["underlying"])
                q = st.chain.get((v["strike"], v["opt"])) if st else None
                self._v_exit(v, (q.bid or q.close if q else v["last"]) * (1 - SLIP), "EOD", m)
            self._v_finish(v)
        self.vopen = []

    # ------------------------------------------------------------------ exit variants (research, paper only)
    def _open_variants(self, pos: dict, st: UState, m: datetime):
        rule = RULES[pos["strategy"]]
        spot0 = float(st.spot[-1][4])
        sgn = 1 if pos["opt"] == "CE" else -1
        e = pos["entry"]
        atr = self.atr_pct(pos["underlying"], pos["day"])
        for k in EXIT_VARIANTS:
            if k == "F" and not atr:
                continue
            v = {"id": f"{pos['id']}:{k}", "trade_id": pos["id"], "variant": k, "strategy": pos["strategy"],
                 "underlying": pos["underlying"], "day": pos["day"], "shadow": pos["shadow"], "opt": pos["opt"],
                 "strike": pos["strike"], "exchange": pos["exchange"], "qty": pos["qty"], "risk": pos["risk"],
                 "expiry_day": pos["expiry"] == pos["day"], "entry_at": pos["entry_at"], "entry": e, "spot0": spot0,
                 "sgn": sgn, "phase": "IN", "best": e, "last": e, "stop": None, "target": None, "istop": None,
                 "itarget": None, "reentries": 1 if k == "D" else 0, "legs": [], "until": rule["end"], "atr": atr}
            self._v_levels(v, rule)
            if k in ("A", "C", "D"):                           # identical levels to the paper trade itself
                v["stop"] = pos["stop"]
            if k in ("A", "B", "D"):
                v["target"] = pos["target"]
            self.vopen.append(v)

    @staticmethod
    def _v_levels(v: dict, rule: dict):
        e, k, s0, sg = v["entry"], v["variant"], v["spot0"], v["sgn"]
        if k in ("A", "C", "D"):
            v["stop"] = e * (1 - rule["stop"]) if rule["stop"] else None
            v["target"] = e * (1 + rule["target"]) if k != "C" else None
        elif k == "B":
            v["stop"], v["target"], v["istop"] = e * (1 - VAR_FLOOR), e * (1 + rule["target"]), s0 * (1 - sg * VAR_INDEX_STOP)
        elif k == "E":
            v["stop"], v["istop"], v["itarget"] = e * (1 - VAR_FLOOR), s0 * (1 - sg * VAR_INDEX_STOP), s0 * (1 + sg * VAR_INDEX_TARGET)
        elif k == "F":
            a = v["atr"]
            v["stop"], v["istop"], v["itarget"] = e * (1 - VAR_FLOOR), s0 * (1 - sg * VAR_ATR_STOP * a), s0 * (1 + sg * VAR_ATR_TARGET * a)
        for x in ("stop", "target", "istop", "itarget"):         # same rounding as the paper trade's own levels
            if v[x] is not None:
                v[x] = round(v[x], 2)

    def _manage_variants(self, m: datetime):
        keep = []
        for v in self.vopen:
            st = self.u.get(v["underlying"])
            q = st.chain.get((v["strike"], v["opt"])) if st else None
            sp = st.spot[-1] if st and st.spot and st.spot[-1][0] == m else None
            if m.isoformat() <= v["entry_at"] or q is None:
                keep.append(v)
                continue
            hm, sg = _hm(m), v["sgn"]
            if v["phase"] == "WAIT":                       # D: waiting for the one re-entry
                if hm >= EXIT_AT or hm > v["until"]:
                    self._v_finish(v)
                    continue
                if sp and (sp[4] - v["spot0"]) * sg > 0 and (q.ask or q.close) > 0:
                    v["entry"] = round((q.ask or q.close) * (1 + SLIP), 2)
                    v["entry_at"], v["phase"], v["best"], v["last"] = m.isoformat(), "IN", v["entry"], v["entry"]
                    self._v_levels(v, RULES[v["strategy"]])
                keep.append(v)
                continue
            v["last"] = q.bid or q.close
            px = reason = None
            if v["stop"] and q.low <= v["stop"]:
                px, reason = v["stop"], "STOP"
            elif v["istop"] is not None and sp and (sp[3] if sg > 0 else sp[2]) * sg <= v["istop"] * sg:
                px, reason = (q.bid or q.close), "INDEX_STOP"
            elif v["target"] and q.high >= v["target"]:
                px, reason = v["target"], "TARGET"
            elif v["itarget"] is not None and sp and (sp[2] if sg > 0 else sp[3]) * sg >= v["itarget"] * sg:
                px, reason = (q.bid or q.close), "INDEX_TARGET"
            elif hm >= EXIT_AT:
                px, reason = (q.bid or q.close), "TIME"
            if px is None:
                if v["variant"] == "C":                    # ratchet after the bar (never tighten inside the same bar)
                    v["best"] = max(v["best"], q.high)
                    if v["best"] >= v["entry"] * (1 + VAR_BE_AT):
                        v["stop"] = max(v["stop"] or 0, v["entry"], v["best"] * (1 - VAR_TRAIL))
                keep.append(v)
                continue
            if reason == "STOP" and v["variant"] == "C" and v["stop"] >= v["entry"]:
                reason = "TRAIL"
            self._v_exit(v, px * (1 - SLIP), reason, m)
            if reason == "STOP" and v["reentries"] > 0 and hm < v["until"]:
                v["reentries"] -= 1
                v["phase"] = "WAIT"
                keep.append(v)
                continue
            self._v_finish(v)
        self.vopen = keep

    def atr_pct(self, u: str, day: str) -> float | None:
        """ATR(14) of daily candles strictly before `day`, as a fraction of the last close. None if < 5 days known."""
        rows = sorted(r for r in (self.daily_bars.get(u) or []) if str(r[0])[:10] < day)[-(ATR_DAYS + 1):]
        if len(rows) < 6:
            return None
        trs = [max(h - l, abs(h - rows[i - 1][3]), abs(l - rows[i - 1][3])) for i, (_, h, l, c) in enumerate(rows) if i]
        return float(np.mean(trs) / rows[-1][3]) if rows[-1][3] else None

    def _v_exit(self, v, px, reason, m):
        gross = (px - v["entry"]) * v["qty"]
        ch = self.charges(v["entry"], px, v["qty"], v["exchange"])
        v["legs"].append({"entry_at": v["entry_at"], "entry": round(v["entry"], 2), "exit_at": m.isoformat(),
                          "exit": round(px, 2), "reason": reason, "net": round(gross - ch, 2)})
        v["phase"] = "OUT"

    def _v_finish(self, v):
        net = round(sum(x["net"] for x in v["legs"]), 2)
        v.update(phase="DONE", net=net, r=round(net / v["risk"], 3) if v["risk"] else None,
                 exit_reason=v["legs"][-1]["reason"] if v["legs"] else "NO_FILL",
                 exit_at=v["legs"][-1]["exit_at"] if v["legs"] else None)
        self.vclosed.append(v)
        for sg in reversed(self.signals):
            if sg["id"] == v["trade_id"]:
                sg.setdefault("variants", {})[v["variant"]] = {"net": net, "exit": v["exit_reason"], "legs": len(v["legs"])}
                break

    def summary(self) -> dict:
        return summarize(self.closed)

    def summary_all(self) -> dict:
        return summarize(self.closed, include_shadow=True)


# ------------------------------------------------------------------ strategy rules (pure functions of state)
def _num(x):
    return float(x) if x is not None and x == x and x > 0 else None


def _atm(st: UState, spot: float, opt: str) -> Quote | None:
    c = [q for (k, o), q in st.chain.items() if o == opt]
    return min(c, key=lambda q: abs(q.strike - spot)) if c else None


def _counter_move(st: UState, m, side: str) -> float | None:
    """How far the underlying moved AGAINST the signal over the last COUNTER_MOVE_MIN minutes (fraction, >= 0)."""
    if len(st.spot) < COUNTER_MOVE_MIN + 1:
        return None
    c, c0 = st.spot[-1][4], st.spot[-(COUNTER_MOVE_MIN + 1)][4]
    if not c0:
        return None
    ch = c / c0 - 1
    return max(0.0, -ch if side == "CE" else ch)


def _hero(st: UState, m):
    _, o, h, l, c = st.spot[-1]
    prior_hi = max(x[2] for x in st.spot[:-1])
    prior_lo = min(x[3] for x in st.spot[:-1])
    side = "CE" if c > prior_hi else "PE" if c < prior_lo else None
    if not side:
        return None
    cap, floor_ = 0.0008 * c, 0.0001 * c
    cands = [q for (k, o_), q in st.chain.items() if o_ == side and (q.ask or q.close) and floor_ <= (q.ask or q.close) <= cap
             and ((side == "CE" and k > c) or (side == "PE" and k < c))]
    if not cands:
        return None
    q = min(cands, key=lambda q: abs(q.strike - c))
    lvl = prior_hi if side == "CE" else prior_lo
    return {"side": side, "quote": q, "reason": f"expiry-day break of day {'high' if side == 'CE' else 'low'} {lvl:.2f}; "
                                                f"{q.symbol} ask {q.ask or q.close:.2f}"}


def _gamma(st: UState, m):
    if len(st.spot) < 61:
        return None
    win = st.spot[-61:-1]
    hi, lo = max(x[2] for x in win), min(x[3] for x in win)
    c = st.spot[-1][4]
    if (hi - lo) / c > 0.0035:
        return None
    fb = st.fut[-1] if st.fut else None
    side = None
    if c > hi and (not fb or fb[3] >= fb[4]):
        side = "CE"
    elif c < lo and (not fb or fb[4] >= fb[3]):
        side = "PE"
    if not side:
        return None
    q = _atm(st, c, side)
    return q and {"side": side, "quote": q, "reason": f"60-min range {lo:.2f}-{hi:.2f} ({(hi - lo) / c:.2%}) broken {'up' if side == 'CE' else 'down'}"}


def _wall(st: UState, m):
    pc, c = st.spot[-2][4], st.spot[-1][4]
    ce = [q for (k, o), q in st.chain.items() if o == "CE" and k > pc and q.oi]
    pe = [q for (k, o), q in st.chain.items() if o == "PE" and k < pc and q.oi]
    if ce:
        w = max(ce, key=lambda q: q.oi)
        if pc <= w.strike < c and w.oi_day_open and w.oi <= 0.95 * w.oi_day_open:
            q = _atm(st, c, "CE")
            return q and {"side": "CE", "quote": q, "reason": f"broke CE OI wall {w.strike:g}; its OI {w.oi_day_open:,.0f}→{w.oi:,.0f}"}
    if pe:
        w = max(pe, key=lambda q: q.oi)
        if c < w.strike <= pc and w.oi_day_open and w.oi <= 0.95 * w.oi_day_open:
            q = _atm(st, c, "PE")
            return q and {"side": "PE", "quote": q, "reason": f"broke PE OI wall {w.strike:g}; its OI {w.oi_day_open:,.0f}→{w.oi:,.0f}"}
    return None


def _pcr_now(st: UState):
    ce = sum(q.oi or 0 for (k, o), q in st.chain.items() if o == "CE")
    pe = sum(q.oi or 0 for (k, o), q in st.chain.items() if o == "PE")
    return pe / ce if ce else None


def _pcr(st: UState, m):
    now = _pcr_now(st)
    if now is None:
        return None
    if st.pcr_base is None:
        return None
    c = st.spot[-1][4]
    if now - st.pcr_base >= 0.15 and c > st.day_open:
        side = "CE"
    elif st.pcr_base - now >= 0.15 and c < st.day_open:
        side = "PE"
    else:
        return None
    q = _atm(st, c, side)
    return q and {"side": side, "quote": q, "reason": f"PCR {st.pcr_base:.2f}→{now:.2f}, spot {'above' if side == 'CE' else 'below'} open"}


def _buildup(st: UState, m):
    if m.minute % 15 or len(st.fut) < 16:
        return None
    (m0, p0, oi0, *_), (m1, p1, oi1, *_) = st.fut[-16], st.fut[-1]
    if not (oi0 and oi1):
        return None
    dp, doi = p1 / p0 - 1, oi1 / oi0 - 1
    side = "CE" if dp >= 0.0015 and doi >= 0.01 else "PE" if dp <= -0.0015 and doi >= 0.01 else None
    if not side:
        return None
    q = _atm(st, st.spot[-1][4], side)
    return q and {"side": side, "quote": q, "reason": f"15-min futures {dp:+.2%} with OI {doi:+.1%} ({'long' if side == 'CE' else 'short'} buildup)"}


# ------------------------------------------------------------------ reporting / replay
def _tstat(x):
    x = np.asarray(x, float)
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x)))) if len(x) > 2 and x.std(ddof=1) > 0 else 0.0


def summarize(closed: list[dict], include_shadow: bool = False) -> dict:
    """Per-strategy stats. Default: PAPER trades only. include_shadow=True: every tracked signal."""
    out = {}
    for name in RULES:
        t = [p for p in closed if p["strategy"] == name and (include_shadow or not p.get("shadow"))]
        if not t:
            out[name] = {"trades": 0}
            continue
        rs = [p["r"] for p in t if p["r"] is not None]
        out[name] = {"trades": len(t), "wins": sum(p["net"] > 0 for p in t), "net": round(sum(p["net"] for p in t), 2),
                     "win_rate": round(sum(p["net"] > 0 for p in t) / len(t) * 100, 1),
                     "mean_r": round(float(np.mean(rs)), 3) if rs else None, "t": round(_tstat(rs), 2),
                     "best": round(max(p["net"] for p in t), 2), "worst": round(min(p["net"] for p in t), 2),
                     "within_budget": sum(p["within_budget"] for p in t),
                     "by_exit": {k: sum(p["exit_reason"] == k for p in t) for k in ("TARGET", "STOP", "TIME", "EOD")}}
    return out


def gate_status(closed: list[dict], split_day: str | None = None) -> dict:
    """Same gates as the OI research: chronological split, first 60% in-sample, last 40% out-of-sample."""
    res = {}
    for name in RULES:
        t = sorted([p for p in closed if p["strategy"] == name and p["r"] is not None and not p.get("shadow")],
                   key=lambda p: p["entry_at"])
        if len(t) < 5:
            res[name] = {"status": "AWAITING_DATA", "trades": len(t), "reason": f"{len(t)} trades; needs ≥ {GATES['min_oos_trades']} out-of-sample"}
            continue
        k = int(len(t) * 0.6)
        ins, oos = [p["r"] for p in t[:k]], [p["r"] for p in t[k:]]
        fails = []
        if len(oos) < GATES["min_oos_trades"]:
            fails.append(f"OOS_TRADES<{GATES['min_oos_trades']}")
        if np.mean(oos) < GATES["min_oos_r"]:
            fails.append("OOS_MEAN_R")
        if _tstat(oos) < GATES["min_oos_t"]:
            fails.append("OOS_T")
        if np.mean(ins) < GATES["min_is_r"] or _tstat(ins) < GATES["min_is_t"]:
            fails.append("IS")
        res[name] = {"status": "PASS" if not fails else "FAIL", "trades": len(t), "is_mean_r": round(float(np.mean(ins)), 3),
                     "oos_mean_r": round(float(np.mean(oos)), 3), "oos_t": round(_tstat(oos), 2), "reason": ",".join(fails) or "PASSED_ALL_GATES"}
    return res


def _vstats(t: list[dict]) -> dict:
    if not t:
        return {"trades": 0}
    rs = [v["r"] for v in t if v.get("r") is not None]
    return {"trades": len(t), "wins": sum(v["net"] > 0 for v in t), "net": round(sum(v["net"] for v in t), 2),
            "win_rate": round(sum(v["net"] > 0 for v in t) / len(t) * 100, 1),
            "mean_r": round(float(np.mean(rs)), 3) if rs else None, "t": round(_tstat(rs), 2)}


def summarize_underlyings(closed: list[dict], include_shadow: bool = False) -> dict:
    """underlying -> stats across strategies (paper only by default)."""
    out = {}
    for u in sorted({p["underlying"] for p in closed}):
        t = [p for p in closed if p["underlying"] == u and (include_shadow or not p.get("shadow"))]
        if t:
            out[u] = _vstats(t) | {"by_strategy": {k: len([p for p in t if p["strategy"] == k]) for k in RULES if any(p["strategy"] == k for p in t)}}
    return out


def summarize_variants(vclosed: list[dict], include_shadow: bool = True) -> dict:
    """strategy -> variant -> stats, overall and split by expiry day / other days. Default: every tracked signal
    (taken + tracked-only), because the exit question is about price behaviour after the signal, not the entry checks."""
    out = {}
    for name in RULES:
        if name in NO_VARIANTS:
            continue
        t = [v for v in vclosed if v["strategy"] == name and v.get("phase") == "DONE" and (include_shadow or not v.get("shadow"))]
        if not t:
            continue
        out[name] = {k: {**_vstats([v for v in t if v["variant"] == k]),
                         "expiry_day": _vstats([v for v in t if v["variant"] == k and v["expiry_day"]]),
                         "other_days": _vstats([v for v in t if v["variant"] == k and not v["expiry_day"]])}
                     for k in EXIT_VARIANTS}
    return out


def variant_gates(vclosed: list[dict]) -> dict:
    """Same gates as the strategies (chronological 60/40 split) applied per strategy x exit policy, on all tracked
    signals. A policy is an ADOPT_CANDIDATE only if it passes AND beats A on mean R in both halves."""
    res = {}
    for name in RULES:
        if name in NO_VARIANTS:
            continue
        per = {}
        for k in EXIT_VARIANTS:
            t = sorted([v for v in vclosed if v["strategy"] == name and v["variant"] == k and v.get("r") is not None],
                       key=lambda v: v["id"])
            if len(t) < 5:
                per[k] = {"status": "AWAITING_DATA", "trades": len(t)}
                continue
            n = int(len(t) * 0.6)
            ins, oos = [v["r"] for v in t[:n]], [v["r"] for v in t[n:]]
            fails = []
            if len(oos) < GATES["min_oos_trades"]:
                fails.append(f"OOS_TRADES<{GATES['min_oos_trades']}")
            if np.mean(oos) < GATES["min_oos_r"]:
                fails.append("OOS_MEAN_R")
            if _tstat(oos) < GATES["min_oos_t"]:
                fails.append("OOS_T")
            if np.mean(ins) < GATES["min_is_r"] or _tstat(ins) < GATES["min_is_t"]:
                fails.append("IS")
            per[k] = {"status": "PASS" if not fails else "FAIL", "trades": len(t), "is_mean_r": round(float(np.mean(ins)), 3),
                      "oos_mean_r": round(float(np.mean(oos)), 3), "oos_t": round(_tstat(oos), 2), "reason": ",".join(fails) or "PASSED_ALL_GATES"}
        a = per.get("A", {})
        for k, g in per.items():
            if k != "A" and g.get("status") == "PASS" and (a.get("status") == "AWAITING_DATA" or (
                    g["is_mean_r"] > a.get("is_mean_r", -9) and g["oos_mean_r"] > a.get("oos_mean_r", -9))):
                g["status"] = "ADOPT_CANDIDATE"
        res[name] = per
    return res


# ------------------------------------------------------------------ data loading (memory-bounded) and live wrapper
def lab_meta(meta: pd.DataFrame, underlyings=None) -> pd.DataFrame:
    """Instrument rows the lab uses: index/stock options and futures, plus cash rows of stocks that have captured options."""
    with_opts = set(meta[meta.kind == "STOCK_OPT"].underlying)
    keep = meta.kind.isin(list(OPT_KINDS) + list(FUT_KINDS)) | ((meta.kind == "STOCK") & meta.underlying.isin(with_opts))
    keep &= ~((meta.kind == "STOCK_FUT") & ~meta.underlying.isin(with_opts))
    if underlyings:
        keep &= meta.underlying.isin(set(underlyings))
    return meta[keep]


def load_index_rows(capture_base: Path, day: str, index_tokens: dict[int, str], underlyings=None) -> pd.DataFrame:
    """Only the rows the lab needs (index spot + stock spot, futures, options) for one recorded day."""
    d = Path(capture_base) / day
    meta_p = d / "instruments.parquet"
    if not meta_p.exists():
        return pd.DataFrame()
    meta = lab_meta(pd.read_parquet(meta_p), underlyings)
    toks = [int(t) for t in meta.token] + [int(t) for t, u in index_tokens.items() if not underlyings or u in underlyings]
    from .capture import dedupe_minutes, repair_minutes
    parts = []
    for p in sorted(d.glob("bars_*.parquet")):
        try:
            b = pd.read_parquet(p, filters=[("token", "in", toks)])
        except Exception:
            b = pd.read_parquet(p)
            b = b[b.token.isin(toks)]
        parts.append(repair_minutes(b, p.name, day))
    if not parts:
        return pd.DataFrame()
    bars = dedupe_minutes(pd.concat(parts, ignore_index=True))
    m = pd.to_datetime(bars.minute)
    bars = bars[(m.dt.strftime("%H:%M") >= "09:15") & (m.dt.strftime("%H:%M") <= "15:30")]
    return bars.merge(meta, on="token", how="left")


def recorded_underlyings(capture_base: Path, index_names=()) -> list[str]:
    """Indices first, then every stock that has captured options on the newest recorded day."""
    days = recorded_days(capture_base)
    stocks = []
    if days:
        try:
            m = pd.read_parquet(Path(capture_base) / days[-1] / "instruments.parquet", columns=["kind", "underlying"])
            stocks = sorted(set(m[m.kind == "STOCK_OPT"].underlying))
        except Exception:
            stocks = []
    return list(index_names) + [s for s in stocks if s not in index_names]


def recorded_days(capture_base: Path) -> list[str]:
    b = Path(capture_base)
    return sorted(p.name for p in b.iterdir() if p.is_dir() and (p / "instruments.parquet").exists()) if b.exists() else []


class LiveLab:
    """Runs the lab inside the worker on each flushed minute; persists to kv; survives restarts by restoring today's
    book and re-reading today's recorded minutes without trading."""

    def __init__(self, sf, kv_get, kv_set, lot_size_fn, charges_fn, risk_budget, index_tokens, capture_base, now,
                 max_lot_risk=None):
        self.sf, self.kv_get, self.kv_set = sf, kv_get, kv_set
        with sf() as s:
            daily = kv_get(s, "lab_daily_bars", {}) or {}
        self.lab = Lab(lot_size_fn, charges_fn, risk_budget, index_tokens, daily_bars=daily, max_lot_risk=max_lot_risk)
        self.capture_base = Path(capture_base)
        today = now.date().isoformat()
        with sf() as s:
            st = kv_get(s, "options_lab", {}) or {}
        if st.get("date") == today:
            self.lab.open = st.get("open", [])
            self.lab.closed = st.get("closed_today", [])
            self.lab.signals = st.get("signals_today", [])
            self.lab.vopen = st.get("variants_open", [])
            self.lab.vclosed = st.get("variants_closed_today", [])
        self.lab.trading = False
        df = load_index_rows(self.capture_base, today, index_tokens)
        if not df.empty:
            self.lab.on_minute_rows(df)
        for sg in self.lab.signals:                       # restore once-a-day counters
            stt = self.lab.u.get(sg["underlying"])
            if stt:
                stt.fired[sg["strategy"]] += 1
        self.lab.trading = True
        self.save()

    def on_flush(self, df: pd.DataFrame, meta: dict):
        if df is None or df.empty:
            return
        m = pd.DataFrame([{"token": t, **v} for t, v in meta.items()])
        m = lab_meta(m) if not m.empty else m
        keep = set(m.token) | set(self.lab.index_tokens)
        df = df[df.token.isin(keep)]
        if df.empty:
            return
        df = df.merge(m, on="token", how="left") if not m.empty else df
        n_closed, n_v = len(self.lab.closed), len(self.lab.vclosed)
        self.lab.on_minute_rows(df)
        self.save(new_closed=self.lab.closed[n_closed:], new_v=self.lab.vclosed[n_v:])

    def end_of_day(self, now):
        n, n_v = len(self.lab.closed), len(self.lab.vclosed)
        self.lab.end_of_day(now.replace(tzinfo=None))
        self.save(new_closed=self.lab.closed[n:], new_v=self.lab.vclosed[n_v:])

    def save(self, new_closed=(), new_v=()):
        day = (self.lab.day or datetime.now(IST).date()).isoformat()
        state = {"label": LABEL_LIVE, "date": day, "open": self.lab.open, "closed_today": self.lab.closed,
                 "signals_today": self.lab.signals[-300:], "summary_today": self.lab.summary(),
                 "summary_today_all": self.lab.summary_all(), "updated_at": datetime.now(IST).isoformat(timespec="seconds"),
                 "rules": RULES, "variants_open": self.lab.vopen, "variants_closed_today": self.lab.vclosed,
                 "variants_today": summarize_variants(self.lab.vclosed), "exit_variants": EXIT_VARIANTS,
                 "by_underlying_today": summarize_underlyings(self.lab.closed, include_shadow=True)}
        with self.sf() as s, s.begin():
            self.kv_set(s, "options_lab", state)
            log_ = self.kv_get(s, "options_lab_signals", []) or []
            idx = {g["id"]: i for i, g in enumerate(log_) if g.get("id")}
            for g in self.lab.signals:
                if g.get("id") in idx:
                    log_[idx[g["id"]]] = g
                else:
                    log_.append(g)
            self.kv_set(s, "options_lab_signals", log_[-5000:])
            if new_closed:
                hist = self.kv_get(s, "options_lab_history", []) or []
                ids = {p["id"] for p in hist}
                hist += [p for p in new_closed if p["id"] not in ids]
                self.kv_set(s, "options_lab_history", hist[-3000:])
            if new_v:
                vh = self.kv_get(s, "options_lab_variant_history", []) or []
                ids = {v["id"] for v in vh}
                vh += [v for v in new_v if v["id"] not in ids]
                self.kv_set(s, "options_lab_variant_history", vh[-15000:])


def lot_size_resolver(capture_base: Path, fallback: dict):
    """Lot size per (underlying, expiry): the capture's instruments.parquet (lot_size column, newer days) or the
    worker's last-known lot size per underlying (kv lab_lot_sizes) for older days."""
    cache = {}

    def fn(u, e):
        k = (u, e)
        if k not in cache:
            lot = None
            for d in sorted(Path(capture_base).glob("*/instruments.parquet"), reverse=True):
                try:
                    m = pd.read_parquet(d, columns=None)
                except Exception:
                    continue
                if "lot_size" in m:
                    r = m[(m.underlying == u) & (m.expiry.astype(str).str[:10] == e) & m.lot_size.notna()]
                    if len(r):
                        lot = int(r.lot_size.iloc[0])
                        break
            cache[k] = lot or int(fallback.get(u) or 0)
        if not cache[k]:
            raise LookupError(f"LOT_SIZE_UNKNOWN:{u}")
        return cache[k]
    return fn


def run_backtest(sf, kv_get, kv_set, lot_size_fn, charges_fn, risk_budget, index_tokens, capture_base, days=None,
                 strategies=None, key="options_lab_replay", progress=None, underlyings=None, max_lot_risk=None) -> dict:
    """RECORDED OPTION DATA BACKTEST: the live lab logic replayed over recorded days (all, or the ones given),
    optionally limited to some underlyings (indices and/or stocks)."""
    with sf() as s:
        daily = kv_get(s, "lab_daily_bars", {}) or {}
    lab = Lab(lot_size_fn, charges_fn, risk_budget, index_tokens, enabled=strategies, underlyings=underlyings,
              daily_bars=daily, max_lot_risk=max_lot_risk)
    all_days = recorded_days(capture_base)
    days = [d for d in (days or all_days) if d in all_days]
    used = []
    for i, d in enumerate(days):
        if progress:
            progress(i, len(days), d)
        df = load_index_rows(capture_base, d, index_tokens, underlyings)
        if df.empty:
            continue
        lab.on_minute_rows(df)
        lab.end_of_day(pd.to_datetime(df.minute).max().to_pydatetime())
        used.append(d)
    paper = [p for p in lab.closed if not p.get("shadow")]
    per_day = {}
    for p in paper:
        x = per_day.setdefault(p["day"], {"day": p["day"], "trades": 0, "net": 0.0})
        x["trades"] += 1
        x["net"] = round(x["net"] + p["net"], 2)
    eq, cum = [], 0.0
    for p in sorted(paper, key=lambda p: p["exit_at"]):
        cum += p["net"]
        eq.append({"t": p["exit_at"], "cum": round(cum, 2)})
    rep = {"label": LABEL_REPLAY, "days": used, "strategies": sorted(lab.enabled), "summary": lab.summary(),
           "summary_all": lab.summary_all(), "gates": gate_status(lab.closed), "per_day": sorted(per_day.values(), key=lambda x: x["day"]),
           "equity": eq, "trades": lab.closed[-1000:], "signals": lab.signals[-2000:],
           "generated_at": datetime.now(IST).isoformat(timespec="seconds"),
           "spot_sources": {u: ("index" if st.spot else "none") for u, st in lab.u.items()},
           "exit_variants": EXIT_VARIANTS, "variants": summarize_variants(lab.vclosed), "variant_gates": variant_gates(lab.vclosed),
           "underlyings": sorted(underlyings) if underlyings else "ALL",
           "by_underlying": summarize_underlyings(lab.closed), "by_underlying_all": summarize_underlyings(lab.closed, include_shadow=True)}
    with sf() as s, s.begin():
        kv_set(s, key, rep)
        if key == "options_lab_replay":
            kv_set(s, "options_lab_replay_requested", {"active": False})
    return rep


def run_replay(sf, kv_get, kv_set, lot_size_fn, charges_fn, risk_budget, index_tokens, capture_base, max_lot_risk=None) -> dict:
    """Nightly full replay (all recorded days, all strategies) used for the gate status."""
    return run_backtest(sf, kv_get, kv_set, lot_size_fn, charges_fn, risk_budget, index_tokens, capture_base,
                        max_lot_risk=max_lot_risk)
