"""Backtest option legs at REAL Kite prices (opt_pricing = "kite").

For each trade: the ATM option the live engine would pick that day (current instrument master, so only contracts
that have not expired yet), its 1-minute Kite candles for that day (cached in the store), entry at the open of the
first option candle at/after the entry minute (within 2 minutes, else the contract is treated as illiquid), and exit
at the first of:
  * the premium safety stop (opt_hard_stop_pct),
  * the premium trail (opt_trail_act_pct / opt_trail_keep_pct),
  * the underlying's own exit minute (stop / square-off from the equity simulation).
Inside a minute the low is assumed to come before the high (conservative). Nothing is modelled: a trade without
Kite data gets no option result and says why.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime

from . import costs
from .config import IST, StrategyConfig
from .history import shared_limiter
from .risk import opt_lots, opt_trail_floor

MAX_EXPIRY_DAYS = 38      # the monthly contract a trade day would use is at most ~5 weeks + roll days away


def _hm_add(hhmm: str, m: int) -> str:
    h, mm = int(hhmm[:2]), int(hhmm[3:5]) + m
    return f"{h + mm // 60:02d}:{mm % 60:02d}"


def kite_fetcher(kite, rate_per_sec: float):
    rl = shared_limiter(rate_per_sec)

    def fetch(token: int, day: str) -> list[tuple]:
        d = date.fromisoformat(day)
        rl.wait()
        rows = kite.historical_data(token, datetime.combine(d, dtime(9, 15)), datetime.combine(d, dtime(15, 30)), "minute")
        out = []
        for r in rows:
            t = r["date"]
            t = t.astimezone(IST) if getattr(t, "tzinfo", None) else t
            out.append((t.strftime("%Y-%m-%dT%H:%M:%S"), float(r["open"]), float(r["high"]), float(r["low"]),
                        float(r["close"]), float(r.get("volume") or 0)))
        return out
    return fetch


def candles(store, fetch, token: int, day: str) -> list[tuple]:
    rows = store.opt_candles(token, day)
    if rows is None:
        rows = fetch(token, day)
        store.save_opt_candles(token, day, rows)
    return rows


def simulate(rows: list[tuple], entry_t: str, exit_t: str, cfg: StrategyConfig) -> dict | None:
    """rows: (iso time, o, h, l, c, v) for the day. Returns {E, X, why, entry_at, exit_at} or None if illiquid."""
    hm = [r[0][11:16] for r in rows]
    i = next((k for k, t in enumerate(hm) if entry_t <= t <= _hm_add(entry_t, 2)), None)
    if i is None:
        return None
    E = rows[i][1]
    end = next((k for k, t in enumerate(hm) if t >= exit_t), len(rows))
    stop_px = E * (1 - cfg.opt_hard_stop_pct / 100)
    peak = E
    for k in range(i, min(end, len(rows))):
        _, o, h, l, c, _ = rows[k]
        first = k == i
        if l <= stop_px:
            return {"E": E, "X": stop_px if first else min(o, stop_px), "why": "SAFETY_STOP", "entry_at": hm[i], "exit_at": hm[k]}
        fl = opt_trail_floor(cfg, E, peak)
        if fl is not None and l <= fl:
            return {"E": E, "X": fl if first else min(o, fl), "why": "OPT_TRAIL", "entry_at": hm[i], "exit_at": hm[k]}
        peak = max(peak, h)
    if end < len(rows):
        return {"E": E, "X": rows[end][1], "why": "UNDERLYING", "entry_at": hm[i], "exit_at": hm[end]}
    return {"E": E, "X": rows[-1][4], "why": "UNDERLYING", "entry_at": hm[i], "exit_at": hm[-1]}


def price_trades(trades, universe, store, fetch, cfg: StrategyConfig, ch, progress=None, stop_flag=None) -> dict:
    """Fill each trade's option fields from real Kite candles. Returns counts by outcome."""
    n = {"priced": 0, "expired_contract": 0, "no_contract": 0, "illiquid": 0, "fetch_error": 0}
    for idx, t in enumerate(trades):
        if stop_flag is not None and stop_flag.is_set():
            break
        if progress:
            progress(idx, len(trades), t.sym)
        t.opt_kind = t.opt_expiry = ""
        t.opt_strike = t.opt_lot = t.opt_lots = 0
        t.opt_in = t.opt_out = t.opt_cost = t.opt_gross = t.opt_charges = t.opt_net = 0.0
        t.opt_iv = t.opt_delta = 0.0
        st = universe.stocks.get(t.sym) if universe else None
        day = date.fromisoformat(t.day)
        opt = st.pick_option(t.side, t.entry, day, cfg.opt_roll_days) if st else None
        if opt is None:
            t.opt_note = "no option contract in today's instrument list"
            n["no_contract"] += 1
            continue
        if (date.fromisoformat(opt.expiry) - day).days > MAX_EXPIRY_DAYS:
            t.opt_note = "that month's contract has expired — Kite keeps no history for it"
            n["expired_contract"] += 1
            continue
        try:
            rows = candles(store, fetch, opt.token, t.day)
        except Exception as e:
            t.opt_note = f"Kite fetch failed: {e}"[:120]
            n["fetch_error"] += 1
            continue
        sim = simulate(rows, t.entry_t, t.exit_t, cfg)
        t.opt_kind, t.opt_strike, t.opt_expiry, t.opt_lot = opt.kind, opt.strike, opt.expiry, opt.lot_size
        if sim is None:
            t.opt_note = "illiquid: no option trade within 2 min of entry"
            n["illiquid"] += 1
            continue
        os_ = cfg.opt_slippage_pct / 100
        pin, pout = sim["E"] * (1 + os_), max(sim["X"] * (1 - os_), 0.05)
        t.opt_in, t.opt_out = round(pin, 2), round(pout, 2)
        t.opt_lots = opt_lots(cfg, pin, opt.lot_size, 0.5, t.eq_qty)
        t.opt_note = f"REAL Kite · {sim['why'].lower()} {sim['exit_at']}"
        if t.opt_lots == 0:
            t.opt_note = "premium above the cap / budget below one lot"
            continue
        q = t.opt_lots * opt.lot_size
        t.opt_cost = pin * q
        t.opt_gross = (pout - pin) * q
        t.opt_charges = costs.round_trip("OPT", pin, pout, q, ch)
        t.opt_net = t.opt_gross - t.opt_charges
        n["priced"] += 1
    return n
