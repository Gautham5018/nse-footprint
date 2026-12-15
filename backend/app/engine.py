"""Live engine: ticks → 1-minute candles → signal-timeframe candles → POC-break setups → (paper | live) trades.

Threading: feed callbacks and the 1-second housekeeping timer both run engine code under `self.lock`.
Live broker calls run on a single-worker executor so ticks are never blocked by REST round-trips.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from . import costs
from .brokers import KiteBroker, Leg, PaperBroker
from .candles import CandleBuilder, bucket_start
from .config import IST, Settings, StrategyConfig
from .instruments import Stock, Universe
from .optpricing import bs, implied_vol, years_to
from .risk import check, eq_qty, in_entry_window, opt_lots, opt_trail_floor, ret5_before, square_off_due
from .store import Store
from .strategy import Bar, DaySetup, Exits

log = logging.getLogger("engine")


def spread_pct(book) -> float | None:
    """Bid-ask spread as % of mid; None when depth is unknown."""
    bid, ask = book[0], book[1]
    if bid > 0 and ask > 0 and ask >= bid:
        return round((ask - bid) / ((ask + bid) / 2) * 100, 4)
    return None


def adverse_pct(side: str, expected, filled) -> float | None:
    """Fill vs expected price, % — positive = worse for us (paid more on a BUY, got less on a SELL)."""
    if not expected or not filled:
        return None
    d = (filled - expected) / expected * 100
    return round(d if side == "BUY" else -d, 4)
RANK_WAIT_S = 6   # seconds after a candle ends to collect same-candle signals before ranking (rank_weak_first)


class TFAggregator:
    """Groups closed 1-minute candles into signal-timeframe candles anchored at 09:15."""

    def __init__(self, tf: int):
        self.tf = tf
        self.cur: Bar | None = None

    def add(self, m: Bar) -> list[Bar]:
        out = []
        b0 = bucket_start(m.t, self.tf)
        if self.cur is not None and b0 > self.cur.t:
            out.append(self.cur)
            self.cur = None
        if self.cur is None:
            self.cur = Bar(b0, m.o, m.h, m.l, m.c, m.v)
        else:
            c = self.cur
            c.h, c.l, c.c, c.v = max(c.h, m.h), min(c.l, m.l), m.c, c.v + m.v
        if self.cur is not None and m.end(1) >= self.cur.end(self.tf):
            out.append(self.cur)
            self.cur = None
        return out

    def flush_due(self, now: datetime, grace_s: float = 5.0) -> Bar | None:
        if self.cur is not None and now >= self.cur.end(self.tf) + timedelta(seconds=grace_s):
            b, self.cur = self.cur, None
            return b
        return None


class Engine:
    def __init__(self, settings: Settings, store: Store, clock=None):
        self.s, self.store = settings, store
        self.clock = clock or (lambda: datetime.now(IST))
        self.lock = threading.RLock()
        self.cfg = self._load_cfg()
        self.universe: Universe | None = None
        self.stocks: dict[int, Stock] = {}              # token -> stock being scanned
        self.opt_tokens: dict[int, tuple] = {}          # option token -> (Stock, Opt)
        self.minute: dict[int, CandleBuilder] = {}
        self.agg: dict[str, TFAggregator] = {}
        self.minutes_today: dict[str, list[Bar]] = {}
        self.setups: dict[str, DaySetup] = {}
        self.quotes: dict[int, tuple[float, float, float]] = {}   # token -> (bid, ask, ltp)
        self.exits: dict[int, Exits] = {}
        self.day: date | None = None
        self.paper = PaperBroker(self.book, self.cfg.eq_slippage_pct)
        self.live: KiteBroker | None = None
        self.kite = None
        self.feed = None
        self.exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="broker")
        self.version = 0
        self.feed_status = {"state": "STARTING", "note": "", "feed": settings.feed}
        self.warming = False
        self.token_ok = False
        self.last_tick: datetime | None = None
        self.open_syms: set[str] = set()
        self.ema_seeds: dict = {}
        self.auto_q: list[tuple] = []                   # (due, ret5, sid) auto signals waiting for same-candle peers
        self.index_cb = CandleBuilder(1)                # NIFTY 50 1-minute candles (for the NIFTY gate and the header)
        self.index_bars: list[Bar] = []
        self._restore_exits()
        self._refresh_open()

    def _refresh_open(self):
        self.open_syms = {p["sym"] for p in self.store.open_positions()}

    # ---------- config ----------
    def _load_cfg(self) -> StrategyConfig:
        saved = self.store.get("strategy_config")
        base = StrategyConfig()
        if saved:
            try:
                return base.updated({k: v for k, v in saved.items() if hasattr(base, k)})
            except ValueError as e:
                log.warning("saved config invalid (%s) — using defaults", e)
        return base

    def update_config(self, changes: dict) -> StrategyConfig:
        with self.lock:
            new = self.cfg.updated(changes)
            self.store.set("strategy_config", new.to_dict())
            self.store.event("CONFIG_CHANGED", changes=changes)
            old = self.cfg
            self.cfg = new
            self.paper.slip = new.eq_slippage_pct / 100
            if (old.universe, old.custom_symbols) != (new.universe, new.custom_symbols) and self.universe:
                self.set_universe(self.universe)
            else:
                self._rebuild_setups()
            self.version += 1
            return new

    def _rebuild_setups(self):
        """Replay today's 1-minute candles into fresh setups (after a config change). Replayed signals are shown but
        never traded."""
        self.agg = {}
        self.setups = {}
        self.ema_seeds = {}
        for sym, mins in self.minutes_today.items():
            for m in mins:
                self._feed_minute(sym, m, replay=True)

    # ---------- universe ----------
    def set_universe(self, u: Universe):
        with self.lock:
            self.universe = u
            sel = u.select(self.cfg.universe, self.cfg.symbols())
            self.stocks = {s.token: s for s in sel}
            self.minute = {t: self.minute.get(t) or CandleBuilder(1) for t in self.stocks}
            keep = {s.sym for s in sel}
            self.minutes_today = {k: v for k, v in self.minutes_today.items() if k in keep}
            self._rebuild_setups()
            for p in self.store.open_positions():
                if p["instrument"] == "OPT" and p["token"]:
                    st = u.stocks.get(p["sym"])
                    opt = next((o for o in st.options if o.token == p["token"]), None) if st else None
                    if opt:
                        self.opt_tokens[p["token"]] = (st, opt)
            self.version += 1

    def stock(self, sym) -> Stock | None:
        return self.universe.stocks.get(sym) if self.universe else None

    def attach_live(self, kite):
        self.kite = kite
        self.live = KiteBroker(kite, self.book)

    # ---------- market data ----------
    def book(self, token):
        return self.quotes.get(token, (0.0, 0.0, 0.0))

    def ltp(self, token) -> float:
        return self.quotes.get(token, (0, 0, 0))[2]

    def _new_day(self, d: date):
        self.day = d
        self.minutes_today = {}
        self.setups = {}
        self.agg = {}
        for b in self.minute.values():
            b.cur = None
        self.index_bars = []
        self.index_cb.cur = None
        self.store.event("NEW_DAY", day=d.isoformat())

    def warmup(self, minutes: dict[str, list[Bar]]):
        """Rebuild today's state from historical 1-minute candles (process start after 09:15)."""
        with self.lock:
            self.warming = True
            try:
                for st in self.stocks.values():
                    rows = minutes.get(st.sym) or []
                    for m in rows:
                        if self.day != m.t.date():
                            self._new_day(m.t.date())
                        self.minutes_today.setdefault(st.sym, []).append(m)
                        self._feed_minute(st.sym, m, replay=True)
                    if rows:
                        self.minute[st.token].seed(rows[-1])
            finally:
                self.warming = False
            self.version += 1

    def warmup_index(self, bars: list[Bar]):
        with self.lock:
            if bars and self.day != bars[0].t.date():
                self._new_day(bars[0].t.date())
            self.index_bars = list(bars)
            if bars:
                self.index_cb.seed(bars[-1])

    def nifty_state(self) -> dict:
        """NIFTY 50 today: open = first 1-minute candle's open, last = last CLOSED candle's close (no forming data)."""
        b = self.index_bars
        tok = self.universe.index_token if self.universe else 0
        ltp = self.ltp(tok) if tok else 0.0
        if not b:
            return {"available": bool(tok and ltp), "ltp": ltp or None, "open": None, "last_close": None,
                    "chg_pct": None, "below_open": None}
        o, c = b[0].o, b[-1].c
        return {"available": True, "ltp": ltp or c, "open": o, "last_close": c, "chg_pct": round((ltp or c) / o * 100 - 100, 2),
                "below_open": c < o, "as_of": b[-1].end(1).strftime("%H:%M")}

    def nifty_gate_block(self, side: str) -> str:
        """'' if the NIFTY gate allows a `side` entry now, else the reason. Never guesses without index data."""
        if not self.cfg.nifty_gate:
            return ""
        ns = self.nifty_state()
        if ns["open"] is None or ns["last_close"] is None:
            return "NIFTY gate: no NIFTY 50 candles yet"
        if side == "SHORT" and not ns["below_open"]:
            return "NIFTY gate: NIFTY not below its open"
        if side == "LONG" and ns["last_close"] <= ns["open"]:
            return "NIFTY gate: NIFTY not above its open"
        return ""

    def on_ticks(self, ticks):
        with self.lock:
            for t in ticks:
                self.last_tick = t.ts
                q = self.quotes.get(t.token, (0.0, 0.0, 0.0))
                self.quotes[t.token] = (t.bid or q[0], t.ask or q[1], t.ltp or q[2])
                if self.universe and t.token == self.universe.index_token and t.token:
                    if self.day != t.ts.date():
                        self._new_day(t.ts.date())
                    self.index_bars.extend(self.index_cb.on_tick(t.ts, t.ltp, 0))
                    continue
                st = self.stocks.get(t.token)
                if st is None:
                    if t.token in self.opt_tokens:
                        self._check_option_safety(t.token)
                    continue
                if self.day != t.ts.date():
                    self._new_day(t.ts.date())
                for m in self.minute[t.token].on_tick(t.ts, t.ltp, t.volume):
                    self._on_minute(st.sym, m)
                self._manage(st.sym, t.ltp)
            self.version += 1

    def housekeeping(self):
        with self.lock:
            now = self.clock()
            for tok, b in self.minute.items():
                m = b.close_due(now)
                if m is not None:
                    self._on_minute(self.stocks[tok].sym, m)
            m = self.index_cb.close_due(now)
            if m is not None:
                self.index_bars.append(m)
            for sym, a in list(self.agg.items()):
                bar = a.flush_due(now)
                if bar is not None:
                    self._on_bar(sym, bar)
            if square_off_due(self.cfg, now):
                for p in self.store.open_positions():
                    if p["status"] == "OPEN" and p["day"] == now.date().isoformat():
                        self._exit(p["id"], "SQUARE_OFF")
            self._drain_auto(now)
            self._expire_pending(now)
            self._refresh_open()
            if self.mode == "live" and self.live:
                self._poll_live_stops()

    # ---------- candles → setups ----------
    def _on_minute(self, sym, m: Bar):
        self.minutes_today.setdefault(sym, []).append(m)
        self._feed_minute(sym, m, replay=False)

    def _feed_minute(self, sym, m: Bar, replay: bool):
        a = self.agg.get(sym)
        if a is None:
            a = self.agg[sym] = TFAggregator(self.cfg.tf)
        for bar in a.add(m):
            self._on_bar(sym, bar, replay)

    def _on_bar(self, sym, bar: Bar, replay: bool = False):
        st = self.stock(sym)
        su = self.setups.get(sym)
        if su is None:
            su = self.setups[sym] = DaySetup(sym, self.cfg, st.tick_size if st else 0.05,
                                             self._ema_seed(sym, bar.t.date()))
            if bar.o < self.cfg.min_price:
                su.done = {"LONG": True, "SHORT": True}
                su.status = {"LONG": "below min price", "SHORT": "below min price"}
        sigs = su.on_bar(bar)
        if not replay:
            for p in self.store.open_positions():
                if p["sym"] == sym and p["id"] in self.exits and p["status"] == "OPEN":
                    ex = self.exits[p["id"]]
                    hit = ex.close_hit(bar)
                    if hit:
                        self._exit(p["id"], hit[1], spot=bar.c)
                        continue
                    before = ex.stop
                    ex.on_bar_close(bar)
                    if ex.stop != before:
                        self.store.update_position(p["id"], stop=ex.stop, best=ex.best)
                        self._move_live_stop(p, ex.stop)
        for s in sigs:
            if replay:
                continue
            day = bar.t.date().isoformat()
            if not s.accepted:
                self.store.add_signal(day, s, "REJECTED")
                continue
            if self.store.get("auto", False) and not self.warming:
                sid = self.store.add_signal(day, s, "AUTO")
                if self.cfg.rank_weak_first:
                    # wait for the other stocks' candles that end at the same time, then enter weakest first
                    self.auto_q.append((bar.end(self.cfg.tf) + timedelta(seconds=RANK_WAIT_S), self._ret5(sym, day), sid))
                else:
                    self._enter(sid)
            else:
                sid = self.store.add_signal(day, s, "PENDING")
                self.store.event("SIGNAL", sym, side=s.side, at=s.at, entry=s.entry, stop=s.stop, sid=sid)

    def _ret5(self, sym: str, day: str) -> float | None:
        return ret5_before(self.store.daily_closes(sym), day)

    def _drain_auto(self, now):
        due = [q for q in self.auto_q if q[0] <= now]
        if not due:
            return
        self.auto_q = [q for q in self.auto_q if q[0] > now]
        for _, _, sid in sorted(due, key=lambda q: (q[1] is None, q[1] if q[1] is not None else 0.0)):
            self._enter(sid)

    def _ema_seed(self, sym: str, day) -> float | None:
        """EMA carried over from previous days, from the cached history candles (no extra Kite calls)."""
        key = (sym, day, self.cfg.tf, self.cfg.ema_len)
        if key in self.ema_seeds:
            return self.ema_seeds[key]
        seed = None
        if self.cfg.tf % self.s.history_tf == 0:
            from .backtest import aggregate
            rows = self.store.candles(sym, (day - timedelta(days=10)).isoformat(), day.isoformat())
            a = 2 / (self.cfg.ema_len + 1)
            for d in sorted(days := aggregate(rows, self.s.history_tf, self.cfg.tf)):
                for b in days[d]:
                    seed = b.c if seed is None else seed + a * (b.c - seed)
        self.ema_seeds[key] = seed
        return seed

    def _expire_pending(self, now):
        for s in self.store.signals(now.date().isoformat(), 50):
            if s["status"] == "PENDING":
                at = datetime.fromisoformat(s["at"])
                if now > at + timedelta(minutes=self.cfg.tf):
                    self.store.set_signal_status(s["id"], "EXPIRED")

    # ---------- trading ----------
    @property
    def mode(self) -> str:
        return self.store.get("exec_mode", "paper")

    @property
    def killed(self) -> bool:
        return self.store.get("killed_day") == self.clock().date().isoformat()

    def broker(self, mode=None):
        return self.live if (mode or self.mode) == "live" and self.live else self.paper

    def set_mode(self, mode: str) -> tuple[bool, str]:
        if mode == "live":
            if self.killed:
                return False, "kill switch is active for today"
            if not (self.token_ok and self.live):
                return False, "no Kite session today — log in to Kite in the trading agent first"
        self.store.set("exec_mode", mode)
        self.store.event("MODE", mode=mode)
        self.version += 1
        return True, mode

    def set_auto(self, on: bool):
        self.store.set("auto", bool(on))
        self.store.event("AUTO", on=bool(on))
        self.version += 1

    def take_signal(self, sid: int) -> tuple[bool, str]:
        with self.lock:
            s = self.store.signal(sid)
            if not s or s["status"] != "PENDING":
                return False, "signal is no longer pending"
            return self._enter(sid)

    def skip_signal(self, sid: int):
        with self.lock:
            s = self.store.signal(sid)
            if s and s["status"] == "PENDING":
                self.store.set_signal_status(sid, "SKIPPED")
                self.version += 1

    def _option_quote(self, opt) -> tuple[float, float, float]:
        q = self.quotes.get(opt.token)
        if q and (q[1] or q[2]):
            return q
        if self.s.feed == "sim" and self.feed is not None and hasattr(self.feed, "quote"):
            q = self.feed.quote(opt.token)
            self.quotes[opt.token] = q
            return q
        if self.kite is not None:
            k = f"NFO:{opt.tradingsymbol}"
            d = self.kite.quote([k])[k]
            dep = d.get("depth") or {}
            bid = next((float(x["price"]) for x in dep.get("buy", []) if x.get("price")), 0.0)
            ask = next((float(x["price"]) for x in dep.get("sell", []) if x.get("price")), 0.0)
            q = (bid, ask, float(d.get("last_price") or 0))
            self.quotes[opt.token] = q
            return q
        return (0.0, 0.0, 0.0)

    def _option_stale(self, opt, now) -> str:
        """'' when the contract traded within opt_max_stale_min minutes, else the reason. Uses Kite's last trade
        time; the simulated feed has none, so the check is skipped there."""
        lim = self.cfg.opt_max_stale_min
        if lim <= 0 or self.kite is None or self.s.feed == "sim":
            return ""
        try:
            k = f"NFO:{opt.tradingsymbol}"
            ltt = self.kite.quote([k])[k].get("last_trade_time")
        except Exception as e:
            return f"illiquid option: no quote ({e})"
        if not ltt:
            return "illiquid option: no trade today"
        if isinstance(ltt, str):
            ltt = datetime.fromisoformat(ltt)
        if ltt.tzinfo is None:
            ltt = ltt.replace(tzinfo=now.tzinfo)
        age = (now - ltt).total_seconds() / 60
        return f"illiquid option: last trade {age:.0f} min ago" if age > lim else ""

    def _enter(self, sid: int) -> tuple[bool, str]:
        s = self.store.signal(sid)
        now = self.clock()
        cfg = self.cfg
        st = self.stock(s["sym"])
        if st is None:
            self.store.set_signal_status(sid, "REJECTED: unknown stock")
            return False, "unknown stock"
        if not in_entry_window(cfg, now) and not self.warming:
            self.store.set_signal_status(sid, "REJECTED: outside entry window")
            return False, "outside entry window"
        spot = self.ltp(st.token) or s["entry"]
        side, stop = s["side"], s["stop"]
        if (side == "LONG" and spot <= stop) or (side == "SHORT" and spot >= stop):
            self.store.set_signal_status(sid, "REJECTED: price already beyond the stop")
            return False, "price already beyond the stop"
        gate = self.nifty_gate_block(side)
        if gate:
            self.store.set_signal_status(sid, f"REJECTED: {gate}")
            self.store.event("NIFTY_GATE", s["sym"], sid=sid, reason=gate)
            return False, gate
        q_eq = eq_qty(cfg, spot, stop)
        if cfg.instrument == "EQ":
            leg = Leg("NSE", st.sym, st.token, st.tick_size)
            qty, lots, lot, margin, est_px = q_eq, q_eq, 1, q_eq * spot / cfg.eq_leverage, spot
            buy_side = "BUY" if side == "LONG" else "SELL"
            exp_entry = s["entry"] or spot          # the price the strategy/backtest assumes (signal candle close)
        else:
            opt = st.pick_option(side, spot, now.date(), cfg.opt_roll_days)
            if opt is None:
                self.store.set_signal_status(sid, "REJECTED: no option contract")
                return False, "no option contract"
            bid, ask, ltp = self._option_quote(opt)
            prem = ask or ltp
            if not prem:
                self.store.set_signal_status(sid, "REJECTED: no option quote")
                return False, "no option quote"
            stale = self._option_stale(opt, now)
            if stale:
                self.store.set_signal_status(sid, f"REJECTED: {stale}")
                return False, stale
            T = years_to(date.fromisoformat(opt.expiry), now)
            iv = implied_vol(prem, spot, opt.strike, T, opt.kind) or 0.3
            delta = bs(spot, opt.strike, T, iv, opt.kind)[1]
            lots = opt_lots(cfg, prem, opt.lot_size, delta, q_eq)
            lot, qty = opt.lot_size, lots * opt.lot_size
            margin, est_px = prem * qty, prem
            exp_entry = ltp or prem
            leg = Leg("NFO", opt.tradingsymbol, opt.token, opt.tick_size)
            buy_side = "BUY"
            self.opt_tokens[opt.token] = (st, opt)
            if self.feed and hasattr(self.feed, "add_full"):
                self.feed.add_full(opt.token)
        if qty <= 0:
            why = "budget below one lot" if cfg.instrument == "OPT" else "size is zero"
            self.store.set_signal_status(sid, f"REJECTED: {why}")
            return False, why
        day = now.date().isoformat()
        open_pos = self.store.open_positions()
        day_pos = [p for p in self.store.positions(day) if p["mode"] == self.mode]
        dec = check(cfg, st.sym, margin, open_pos, day_pos, self.unrealised(), self.killed)
        if not dec.ok:
            self.store.set_signal_status(sid, f"REJECTED: {dec.reason}")
            self.store.event("RISK_BLOCK", st.sym, reason=dec.reason, sid=sid)
            return False, dec.reason
        mode = self.mode
        target = None
        ex = Exits(side, spot, stop, cfg)
        if ex.target is not None:
            target = ex.target
        pid = self.store.add_position(
            day=day, sym=st.sym, side=side, mode=mode, instrument=cfg.instrument, tradingsymbol=leg.tradingsymbol,
            token=leg.token, exchange=leg.exchange, lot_size=lot, lots=lots, qty=qty, entry_spot=spot, stop0=stop,
            stop=stop, target=target, entry_px=est_px, status="PENDING", opened=now.isoformat(), margin=margin,
            signal_id=sid, best=spot, exp_entry=round(exp_entry, 2), entry_spread_pct=spread_pct(self.book(leg.token)))
        self.store.set_signal_status(sid, f"TAKEN #{pid}")
        self.exits[pid] = ex
        self.open_syms.add(st.sym)
        tag = f"PB{pid}"
        if mode == "paper":
            self._fill_entry(pid, leg, buy_side, qty, tag, self.paper)
        else:
            self.exec.submit(self._fill_entry, pid, leg, buy_side, qty, tag, self.live)
        self.version += 1
        return True, f"#{pid} {side} {st.sym} {cfg.instrument} qty {qty}"

    def _fill_entry(self, pid, leg, side, qty, tag, broker):
        try:
            oid = broker.market(leg, side, qty, tag)
            r = broker.wait(oid)
        except Exception as e:
            log.exception("entry order failed")
            with self.lock:
                self.store.update_position(pid, status="CLOSED", exit_reason=f"ORDER_ERROR {type(e).__name__}", pnl=0.0,
                                           gross=0.0, charges=0.0, closed=self.clock().isoformat(), qty=0)
                self.exits.pop(pid, None)
            return
        with self.lock:
            p = self.store.position(pid)
            if r.status != "COMPLETE" or r.filled <= 0:
                self.store.update_position(pid, status="CLOSED", exit_reason=f"NOT_FILLED {r.message}"[:80], pnl=0.0,
                                           gross=0.0, charges=0.0, closed=self.clock().isoformat(), qty=0)
                self.exits.pop(pid, None)
                return
            upd = {"status": "OPEN", "entry_px": r.avg, "qty": r.filled, "entry_order": oid,
                   "entry_slip_pct": adverse_pct(side, p.get("exp_entry"), r.avg)}
            if p["instrument"] == "EQ":
                upd["margin"] = r.filled * r.avg / self.cfg.eq_leverage
            else:
                upd["margin"] = r.filled * r.avg
            self.store.update_position(pid, **upd)
            self.store.event("ENTRY", p["sym"], pid=pid, mode=p["mode"], px=r.avg, qty=r.filled)
        if broker.mode == "live":
            try:
                if p["instrument"] == "EQ":
                    sl_side = "SELL" if p["side"] == "LONG" else "BUY"
                    ex = self.exits.get(pid)
                    trig = ex.safety_stop() if ex and ex.on_close else p["stop"]   # close-stops: app exits on close
                    sl = broker.stop_order(leg, sl_side, r.filled, trig, f"PS{pid}")
                else:
                    sl = broker.stop_order(leg, "SELL", r.filled, r.avg * (1 - self.cfg.opt_hard_stop_pct / 100), f"PS{pid}")
                with self.lock:
                    self.store.update_position(pid, sl_order=sl)
            except Exception as e:
                log.exception("protective stop failed")
                self.store.event("SL_ORDER_FAILED", p["sym"], pid=pid, error=str(e)[:200])

    def _move_live_stop(self, p, new_stop):
        if p["mode"] != "live" or p["instrument"] != "EQ" or not p.get("sl_order") or not self.live:
            return
        leg = Leg(p["exchange"], p["tradingsymbol"], p["token"], (self.stock(p["sym"]) or Stock("", 0, 0.05, 1)).tick_size)
        side = "SELL" if p["side"] == "LONG" else "BUY"
        ex = self.exits.get(p["id"])
        if ex and ex.on_close:
            new_stop = ex.safety_stop()
        self.exec.submit(self._safe, self.live.modify_stop, p["sl_order"], leg, side, new_stop)

    @staticmethod
    def _safe(fn, *a):
        try:
            fn(*a)
        except Exception:
            log.exception("broker call failed")

    def _manage(self, sym, ltp):
        if sym not in self.open_syms:
            return
        for p in self.store.open_positions():
            if p["sym"] != sym or p["status"] != "OPEN":
                continue
            ex = self.exits.get(p["id"])
            if ex is None:
                continue
            r = ex.r_of(ltp)
            if r > (p.get("mfe_r") or 0) or r < (p.get("mae_r") or 0):
                self.store.update_position(p["id"], mfe_r=max(r, p.get("mfe_r") or 0), mae_r=min(r, p.get("mae_r") or 0))
            hit = ex.hit(ltp, ltp)
            if hit:
                self._exit(p["id"], hit[1], spot=ltp)

    def _check_option_safety(self, token):
        """Option premium exits on each option tick: the safety stop for paper trades (live trades have it as an
        exchange SL order) and, for every mode, the premium trail (opt_trail_act_pct / opt_trail_keep_pct)."""
        bid, ask, ltp = self.quotes[token]
        px = bid or ltp
        for p in self.store.open_positions():
            if p["token"] != token or p["status"] != "OPEN" or p["instrument"] != "OPT":
                continue
            if p["mode"] == "paper" and px and px <= p["entry_px"] * (1 - self.cfg.opt_hard_stop_pct / 100):
                self._exit(p["id"], "SAFETY_STOP")
                continue
            if ltp and ltp > (p.get("opt_peak") or p["entry_px"]):
                self.store.update_position(p["id"], opt_peak=ltp)
                p["opt_peak"] = ltp
            floor = opt_trail_floor(self.cfg, p["entry_px"], p.get("opt_peak") or p["entry_px"])
            if floor is not None and px and px <= floor:
                self.store.event("OPT_TRAIL", p["sym"], pid=p["id"], peak=p.get("opt_peak"), floor=round(floor, 2), px=px)
                self._exit(p["id"], "OPT_TRAIL")

    def exit_position(self, pid: int) -> tuple[bool, str]:
        with self.lock:
            p = self.store.position(pid)
            if not p or p["status"] != "OPEN":
                return False, "position is not open"
            self._exit(pid, "MANUAL")
            return True, "exiting"

    def _exit(self, pid, reason, spot=None):
        p = self.store.position(pid)
        if not p or p["status"] != "OPEN":
            return
        self.store.update_position(pid, status="EXITING", exit_reason=reason)
        st = self.stock(p["sym"])
        tick = (st.tick_size if st else 0.05) if p["instrument"] == "EQ" else \
            (self.opt_tokens[p["token"]][1].tick_size if p["token"] in self.opt_tokens else 0.05)
        leg = Leg(p["exchange"], p["tradingsymbol"], p["token"], tick)
        side = ("SELL" if p["side"] == "LONG" else "BUY") if p["instrument"] == "EQ" else "SELL"
        spot = spot or (self.ltp(st.token) if st else 0)
        self.store.update_position(pid, exp_exit=self._expected_exit(p, reason, spot),
                                   exit_spread_pct=spread_pct(self.book(p["token"])))
        if p["mode"] == "live" and self.live:
            self.exec.submit(self._fill_exit, pid, leg, side, spot, self.live)
        else:
            self._fill_exit(pid, leg, side, spot, self.paper)

    def _expected_exit(self, p, reason, spot) -> float | None:
        """What the strategy/backtest would book: the stop or target level when one was hit, else the price now."""
        if p["instrument"] == "EQ":
            ex = self.exits.get(p["id"])
            if reason == "STOP":
                return ex.stop if ex else p["stop"]
            if reason == "TARGET" and p.get("target"):
                return p["target"]
            return spot or None
        bid, ask, ltp = self.book(p["token"])
        return ltp or bid or None

    def _fill_exit(self, pid, leg, side, spot, broker):
        p = self.store.position(pid)
        try:
            if broker.mode == "live" and p.get("sl_order"):
                st = broker.status(p["sl_order"])
                if st.status == "COMPLETE":
                    return self._close(pid, st.avg, spot, p["exit_reason"] or "STOP")
                broker.cancel(p["sl_order"])
            oid = broker.market(leg, side, p["qty"], f"PX{pid}")
            r = broker.wait(oid)
            if r.status != "COMPLETE":
                raise RuntimeError(f"exit not filled: {r.status} {r.message}")
            self._close(pid, r.avg, spot, p["exit_reason"])
        except Exception as e:
            log.exception("exit failed")
            with self.lock:
                self.store.update_position(pid, status="OPEN", note=f"exit failed: {e}"[:200])
                self.store.event("EXIT_FAILED", p["sym"], pid=pid, error=str(e)[:200])

    def _close(self, pid, px, spot, reason):
        with self.lock:
            p = self.store.position(pid)
            q = p["qty"]
            if p["instrument"] == "EQ":
                sgn = 1 if p["side"] == "LONG" else -1
                gross = sgn * (px - p["entry_px"]) * q
                buy, sell = (p["entry_px"], px) if sgn > 0 else (px, p["entry_px"])
                ch = costs.round_trip("EQ", buy, sell, q, self.s.charges)
            else:
                gross = (px - p["entry_px"]) * q
                ch = costs.round_trip("OPT", p["entry_px"], px, q, self.s.charges)
            exp_exit = p.get("exp_exit") or self._expected_exit(p, reason, spot)
            ex_side = ("SELL" if p["side"] == "LONG" else "BUY") if p["instrument"] == "EQ" else "SELL"
            en_side = "BUY" if ex_side == "SELL" else "SELL"
            ent_slip = p.get("entry_slip_pct")
            ext_slip = adverse_pct(ex_side, exp_exit, px)
            cost = 0.0
            if p.get("exp_entry"):
                cost += (p["entry_px"] - p["exp_entry"]) * q * (1 if en_side == "BUY" else -1)
            if exp_exit:
                cost += (exp_exit - px) * q * (1 if ex_side == "SELL" else -1)
            self.store.update_position(pid, status="CLOSED", exit_px=px, exit_spot=spot, closed=self.clock().isoformat(),
                                       gross=round(gross, 2), charges=round(ch, 2), pnl=round(gross - ch, 2),
                                       exit_reason=reason, exp_exit=round(exp_exit, 2) if exp_exit else None,
                                       exit_slip_pct=ext_slip, slip_cost=round(cost, 2),
                                       entry_slip_pct=ent_slip)
            self.exits.pop(pid, None)
            self.store.event("EXIT", p["sym"], pid=pid, reason=reason, px=px, pnl=round(gross - ch, 2))
            self.version += 1

    def _poll_live_stops(self):
        for p in self.store.open_positions():
            if p["mode"] == "live" and p["status"] == "OPEN" and p.get("sl_order"):
                self.exec.submit(self._check_sl_fill, p["id"])

    def _check_sl_fill(self, pid):
        p = self.store.position(pid)
        if not p or p["status"] != "OPEN" or not self.live:
            return
        try:
            st = self.live.status(p["sl_order"])
        except Exception:
            return
        if st.status == "COMPLETE":
            with self.lock:
                stock = self.stock(p["sym"])
                self._close(pid, st.avg, self.ltp(stock.token) if stock else 0, "STOP" if p["instrument"] == "EQ" else "SAFETY_STOP")

    def kill(self) -> int:
        with self.lock:
            self.store.set("killed_day", self.clock().date().isoformat())
            self.store.set("auto", False)
            n = 0
            for p in self.store.open_positions():
                if p["status"] == "OPEN":
                    self._exit(p["id"], "KILL")
                    n += 1
            self.store.set("exec_mode", "paper")
            self.store.event("KILL", closed=n)
            self.version += 1
            return n

    def resume(self):
        self.store.set("killed_day", None)
        self.store.event("RESUME")
        self.version += 1

    def _restore_exits(self):
        for p in self.store.open_positions():
            if p["status"] == "OPEN":
                ex = Exits(p["side"], p["entry_spot"], p["stop0"], self.cfg)
                ex.stop, ex.best = p["stop"], p.get("best") or p["entry_spot"]
                self.exits[p["id"]] = ex

    # ---------- views ----------
    def mark(self, p) -> float:
        if p["status"] != "OPEN":
            return 0.0
        if p["instrument"] == "EQ":
            ltp = self.ltp(p["token"])
            return (1 if p["side"] == "LONG" else -1) * (ltp - p["entry_px"]) * p["qty"] if ltp else 0.0
        bid, ask, ltp = self.book(p["token"])
        px = bid or ltp
        return (px - p["entry_px"]) * p["qty"] if px else 0.0

    def unrealised(self) -> float:
        return sum(self.mark(p) for p in self.store.open_positions())

    def status(self) -> dict:
        with self.lock:
            now = self.clock()
            day = now.date().isoformat()
            todays = self.store.positions(day)
            open_pos = []
            for p in self.store.open_positions():
                st = self.stock(p["sym"])
                spot = self.ltp(st.token) if st else 0
                ex = self.exits.get(p["id"])
                open_pos.append(p | {"mark": round(self.mark(p), 2), "spot": spot,
                                     "r_now": round(ex.r_of(spot), 2) if ex and spot else None,
                                     "stop": ex.stop if ex else p["stop"]})
            realised = sum(p.get("pnl") or 0 for p in todays if p["status"] == "CLOSED")
            return {
                "now": now.isoformat(), "mode": self.mode, "auto": self.store.get("auto", False), "killed": self.killed,
                "feed": self.feed_status, "simulated": self.s.feed == "sim", "token_ok": self.token_ok,
                "warming": self.warming, "stocks": len(self.stocks), "instrument": self.cfg.instrument,
                "tf": self.cfg.tf, "entry_window": [self.cfg.entry_start, self.cfg.entry_end],
                "square_off": self.cfg.square_off, "nifty": self.nifty_state(), "nifty_gate": self.cfg.nifty_gate,
                "day": {"realised": round(realised, 2), "unrealised": round(self.unrealised(), 2),
                        "trades": len([p for p in todays if p["qty"]]),
                        "margin_used": round(sum(p.get("margin") or 0 for p in open_pos), 2), "capital": self.cfg.capital},
                "open": open_pos,
                "signals": self.store.signals(day, 80),
                "closed_today": [p for p in todays if p["status"] == "CLOSED"][:50],
                "version": self.version,
            }

    def scanner(self) -> list[dict]:
        with self.lock:
            rows = []
            for st in self.stocks.values():
                su = self.setups.get(st.sym)
                if su is None or not su.bars:
                    continue
                snap = su.snapshot()
                ltp = self.ltp(st.token) or snap["ltp"]
                snap["ltp"] = ltp
                snap["chg_pct"] = round((ltp - snap["open"]) / snap["open"] * 100, 2)
                if snap.get("poc"):
                    snap["vs_poc_pct"] = round((ltp - snap["poc"]) / snap["poc"] * 100, 2)
                snap.pop("fired", None)
                snap["active"] = bool(snap["long"] or snap["short"])
                rows.append(snap)
            rows.sort(key=lambda r: (not r["active"], -max(r["early_drop_pct"], r["early_rise_pct"])))
            return rows

    def chart(self, sym: str) -> dict:
        with self.lock:
            su = self.setups.get(sym)
            if su is None:
                return {"sym": sym, "bars": []}
            va = su.profile.value_area() if su.profile else None
            st = self.stock(sym)
            return {"sym": sym, "tf": self.cfg.tf, "bars": [b.to_dict() for b in su.bars], "ema": su.emas,
                    "ema_len": self.cfg.ema_len,
                    "forming": self.agg[sym].cur.to_dict() if sym in self.agg and self.agg[sym].cur else None,
                    "ltp": self.ltp(st.token) if st else None,
                    "profile": su.profile.rows() if su.profile else [], "poc": su.profile.poc() if su.profile else None,
                    "va": va, "row": su.profile.row if su.profile else None,
                    "signals": [s.to_dict() for s in su.signals], "status": su.status,
                    "positions": [p for p in self.store.positions(self.clock().date().isoformat()) if p["sym"] == sym]}
