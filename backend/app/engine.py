"""The engine: ticks -> order flow -> signals -> (paper | live) execution, with risk gates and a kill switch.

Threading: feed callbacks and the 1-second housekeeping timer both run engine code under `self.lock`.
Live broker calls run on a single-worker executor so ticks are never blocked by REST round-trips.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta

from . import costs
from .brokers import KiteBroker, PaperBroker
from .config import IST, Settings
from .flow import Bar, BarBuilder, Classifier, DepthTracker, Tick, Trade
from .instruments import Inst
from .risk import Risk
from .store import Store, TickRecorder, today
from .strategies import Signal, evaluate

log = logging.getLogger("engine")


def bar_from_dict(d: dict) -> Bar:
    b = Bar(start=datetime.fromisoformat(d["t"]), tf=d["tf"], row=d["row"], open=d["o"], high=d["h"], low=d["l"],
            close=d["c"], volume=d["v"], delta=d["d"], cvd=d["cvd"], oi_open=d.get("oi0", 0), oi_close=d.get("oi", 0),
            closed=True)
    for c in d["cells"]:
        b.cells[c[0]] = [c[1], c[2]]
        if len(c) > 4 and (c[4] or c[5]):
            b.refills[c[0]] = [c[4], c[5]]
    return b


class InstState:
    def __init__(self, inst: Inst, tfs: list[int]):
        self.inst = inst
        self.cls = Classifier()
        self.depth = DepthTracker()
        self.builders = {tf: BarBuilder(tf, inst.row) for tf in tfs}
        self.last: Tick | None = None
        self.prev_close = 0.0
        self.has_depth = False


class Engine:
    def __init__(self, settings: Settings, store: Store, recorder: TickRecorder | None = None, clock=None):
        self.s, self.store, self.rec = settings, store, recorder
        self.clock = clock or (lambda: datetime.now(IST))
        self.lock = threading.RLock()
        self.insts: dict[int, InstState] = {}
        self.by_name: dict[str, InstState] = {}
        self.risk = Risk(settings.risk)
        self.paper = PaperBroker(self.book, settings.risk.slippage_ticks)
        self.live: KiteBroker | None = None
        self.exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="broker")
        self.version = 0
        self.feed_status = {"state": "STARTING", "note": "", "feed": settings.feed}
        self.warming = False
        self.token_ok = False
        self.stop_breach: dict[int, float] = {}
        self.last_live_poll = 0.0

    # ---------- setup ----------
    def set_instruments(self, insts: list[Inst]):
        with self.lock:
            self.insts = {i.token: InstState(i, self.s.timeframes) for i in insts}
            self.by_name = {st.inst.name: st for st in self.insts.values()}
            since = self.clock().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
            for st in self.insts.values():
                for tf, b in st.builders.items():
                    rows = self.store.load_bars(st.inst.name, tf, since)
                    b.bars = [bar_from_dict(d) for d in rows][-b.keep:]
                    if b.bars:
                        b.cvd, b.session_day = b.bars[-1].cvd, b.bars[-1].start.date()
            self.version += 1

    def attach_live(self, kite):
        self.live = KiteBroker(kite, self.book, stop_buffer_pct=self.s.risk.stop_limit_buffer_pct) if kite else None

    # ---------- state (persisted) ----------
    @property
    def mode(self):
        return self.store.get("exec_mode", "paper")

    @property
    def auto(self):
        return self.store.get("auto", False)

    @property
    def killed(self):
        return self.store.get("killed_day") == today()

    def set_mode(self, mode: str) -> tuple[bool, str]:
        if mode == "live":
            if not (self.token_ok and self.live):
                return False, "Kite is not connected for today. Log in to Kite in the trading agent first."
            if self.killed:
                return False, "Kill switch is active for today. Resume first."
        self.store.set("exec_mode", mode)
        self.store.event("MODE", mode=mode)
        self.version += 1
        return True, ""

    def set_auto(self, on: bool):
        self.store.set("auto", bool(on))
        self.store.event("AUTO", on=bool(on))

    def book(self, token):
        st = self.insts.get(token)
        if not st or not st.last:
            return 0.0, 0.0, 0.0
        t = st.last
        return t.best_bid, t.best_ask, t.ltp

    # ---------- ticks ----------
    def on_ticks(self, ticks: list[Tick]):
        with self.lock:
            for t in ticks:
                st = self.insts.get(t.token)
                if not st:
                    continue
                if t.bids or t.asks:
                    st.has_depth = True
                if self.rec and not self.warming:
                    self.rec.add({"token": t.token, "ts": t.ts.isoformat(), "ltp": t.ltp, "vol": t.volume, "oi": t.oi,
                                  "tbq": t.total_buy_qty, "tsq": t.total_sell_qty, "lq": t.last_qty,
                                  "bids": [list(x) for x in t.bids], "asks": [list(x) for x in t.asks]})
                lt = t.ts.astimezone(IST)
                if (lt.hour, lt.minute) < (9, 15) or (lt.hour, lt.minute) >= (15, 30):
                    # pre-open auction / post-close: keep as baseline only, so auction volume is never booked as a trade
                    st.cls.prev, st.depth.prev, st.last = t, t, t
                    continue
                tr = st.cls.on_tick(t)
                refills = st.depth.on_tick(t, tr)
                st.last = t
                if tr:
                    for tf, b in st.builders.items():
                        closed = b.on_trade(tr, t.oi)
                        if closed:
                            self._on_close(st, tf, closed)
                        for px, side in refills:
                            b.note_refill(px, side)
                self._manage_positions(st)

    def _on_close(self, st: InstState, tf: int, bar: Bar):
        self.store.save_bar(st.inst.name, tf, bar.to_dict(self.s.flow.imbalance_ratio, self.s.flow.imbalance_min_vol))
        self.version += 1
        if tf != self.s.strategy_tf or self.warming:
            return
        # expire stale manual signals for this instrument
        for sg in self.store.signals(day=today(), n=50):
            if sg["sym"] == st.inst.name and sg["status"] == "PENDING":
                self.store.set_signal_status(sg["id"], "EXPIRED")
        bars = st.builders[tf].closed_bars()
        for sig in evaluate(bars, self.s.flow, self.s.enabled_setups, st.has_depth, st.inst.kind == "FUT"):
            sid = self.store.add_signal(st.inst.name, tf, sig, "PENDING")
            self.store.event("SIGNAL", st.inst.name, id=sid, setup=sig.setup, side=sig.side, reason=sig.reason)
            if self.auto:
                self._enter(st, sig, sid)

    # ---------- entries ----------
    def take_signal(self, sid: int) -> tuple[bool, str]:
        with self.lock:
            sg = self.store.signal(sid)
            if not sg or sg["status"] != "PENDING":
                return False, "Signal is no longer active."
            st = self.by_name.get(sg["sym"])
            sig = Signal(sg["setup"], sg["side"], sg["ref"], sg["stop"], sg["t1"], sg["t2"], sg["bar_t"], sg["reason"])
            return self._enter(st, sig, sid)

    def skip_signal(self, sid: int):
        self.store.set_signal_status(sid, "SKIPPED")

    def manual_order(self, name: str, side: str, stop_rows: int) -> tuple[bool, str]:
        with self.lock:
            st = self.by_name.get(name)
            if not st or not st.last:
                return False, "No live price for this instrument yet."
            px, row = st.last.ltp, st.inst.row
            sgn = 1 if side == "LONG" else -1
            stop = px - sgn * stop_rows * row
            r = abs(px - stop)
            sig = Signal("MANUAL", side, px, stop, px + sgn * self.s.flow.t1_r * r, px + sgn * self.s.flow.t2_r * r,
                         self.clock().isoformat(), f"manual {side.lower()} with {stop_rows}-row stop")
            sid = self.store.add_signal(name, self.s.strategy_tf, sig, "PENDING")
            return self._enter(st, sig, sid)

    def _unrealised(self):
        tot = 0.0
        for p in self.store.open_positions():
            st = self.by_name.get(p["sym"])
            if st and st.last and p["entry"]:
                sgn = 1 if p["side"] == "LONG" else -1
                tot += sgn * (st.last.ltp - p["entry"]) * (p["open_units"] or 0)
        return tot

    def _enter(self, st: InstState, sig: Signal, sid: int) -> tuple[bool, str]:
        if st is None or st.last is None:
            return False, "No live price."
        now = self.clock()
        px = st.last.ltp
        # price already through the stop or past T1 -> the setup is gone
        if (sig.side == "LONG" and (px <= sig.stop or px >= sig.t1)) or (sig.side == "SHORT" and (px >= sig.stop or px <= sig.t1)):
            self.store.set_signal_status(sid, "MOVED_AWAY")
            return False, "Price moved away from the setup."
        d = self.risk.check(now, st.inst, px, sig.stop, self.store.open_positions(), self.store.positions(day=today()),
                            self._unrealised(), self.killed)
        if not d.ok:
            self.store.set_signal_status(sid, f"BLOCKED:{d.reason}"[:60])
            self.store.event("BLOCKED", st.inst.name, signal=sid, reason=d.reason)
            return False, d.reason
        mode = self.mode
        if mode == "live" and not (self.token_ok and self.live):
            self.store.set_signal_status(sid, "BLOCKED:NO_KITE_SESSION")
            return False, "Live mode needs today's Kite session."
        pid = self.store.add_position(day=today(), sym=st.inst.name, setup=sig.setup, side=sig.side, mode=mode, lots=d.lots,
                                      units=d.units, open_units=d.units, entry=0.0, stop=sig.stop, stop0=sig.stop, t1=sig.t1, t2=sig.t2,
                                      status="PENDING", opened=now.isoformat(), signal_id=sid)
        self.store.set_signal_status(sid, "TAKEN")
        side = "BUY" if sig.side == "LONG" else "SELL"
        if mode == "paper":
            oid = self.paper.market(st.inst, side, d.units, f"E{pid}")
            r = self.paper.status(oid)
            self._filled_entry(pid, r.avg, r.filled, None, oid)
        else:
            self.exec.submit(self._live_entry, st.inst, pid, side, d.units, sig.stop)
        self.version += 1
        return True, f"{mode.upper()} {sig.side} {d.lots} {'lot' if st.inst.kind == 'FUT' else 'sh'}"

    def _filled_entry(self, pid, avg, filled, sl_oid, oid):
        p = self.store.position(pid)
        self.store.update_position(pid, entry=avg, units=filled, open_units=filled, status="OPEN", sl_order=sl_oid, entry_order=oid)
        self.store.event("ENTRY", p["sym"], id=pid, mode=p["mode"], side=p["side"], price=avg, units=filled, setup=p["setup"])

    def _live_entry(self, inst, pid, side, units, stop):
        try:
            oid = self.live.market(inst, side, units, f"FPE{pid}")
            r = self.live.wait(oid)
            if r.filled <= 0:
                with self.lock:
                    self.store.update_position(pid, status="CANCELLED", exit_reason=f"ENTRY_{r.status}:{r.message}"[:60], closed=self.clock().isoformat(), pnl=0)
                    self.store.event("ENTRY_FAILED", inst.name, id=pid, status=r.status, message=r.message)
                return
            sl = self.live.stop_order(inst, "SELL" if side == "BUY" else "BUY", r.filled, stop, f"FPS{pid}")
            with self.lock:
                self._filled_entry(pid, r.avg, r.filled, sl, oid)
        except Exception as e:
            log.exception("live entry failed")
            with self.lock:
                self.store.update_position(pid, status="ERROR", exit_reason=f"{type(e).__name__}"[:60], closed=self.clock().isoformat(), pnl=0)
                self.store.event("LIVE_ERROR", inst.name, id=pid, error=str(e)[:300])

    # ---------- exits ----------
    def _manage_positions(self, st: InstState):
        if not st.last or self.warming:
            return
        px = st.last.ltp
        for p in self.store.open_positions():
            if p["sym"] != st.inst.name or p["status"] != "OPEN":
                continue
            long_ = p["side"] == "LONG"
            sgn = 1 if long_ else -1
            move = sgn * (px - p["entry"])
            self.store.update_position(p["id"], mfe=max(p["mfe"] or 0, move), mae=min(p["mae"] or 0, move))
            hit_stop = px <= p["stop"] if long_ else px >= p["stop"]
            hit_t1 = px >= p["t1"] if long_ else px <= p["t1"]
            hit_t2 = px >= p["t2"] if long_ else px <= p["t2"]
            if p["mode"] == "paper":
                if hit_stop:
                    self._paper_exit(st, p, p["open_units"], "STOP" if not p["t1_done"] else "BREAKEVEN")
                elif hit_t2:
                    self._paper_exit(st, p, p["open_units"], "T2")
                elif hit_t1 and not p["t1_done"]:
                    step = st.inst.lot_size if st.inst.kind == "FUT" else 1
                    half = (p["open_units"] // step // 2) * step
                    if half < step and self.s.risk.single_lot_t1 == "EXIT":
                        # cannot split: bank the full T1 instead of turning a 1.5R winner into a breakeven scratch
                        self._paper_exit(st, p, p["open_units"], "T1")
                        continue
                    if half >= step:
                        self._paper_exit(st, p, half, "T1", partial=True)
                    self.store.update_position(p["id"], t1_done=1, stop=p["entry"])
                    self.store.event("STOP_TO_BREAKEVEN", p["sym"], id=p["id"])
            else:
                if hit_stop:
                    self.stop_breach.setdefault(p["id"], time.time())
                else:
                    self.stop_breach.pop(p["id"], None)
                if hit_t2:
                    self._live_exit_async(st, p, p["open_units"], "T2")
                elif hit_t1 and not p["t1_done"]:
                    step = st.inst.lot_size if st.inst.kind == "FUT" else 1
                    if (p["open_units"] // step // 2) * step < step and self.s.risk.single_lot_t1 == "EXIT":
                        self.store.update_position(p["id"], t1_done=1)
                        self._live_exit_async(st, p, p["open_units"], "T1")
                        continue
                    self.store.update_position(p["id"], t1_done=1)
                    self.exec.submit(self._live_t1, st.inst, p["id"])

    def _book_exit(self, p, units, px, reason, partial):
        sgn = 1 if p["side"] == "LONG" else -1
        st = self.by_name.get(p["sym"])
        kind = st.inst.kind if st else "FUT"
        buy_px, sell_px = (p["entry"], px) if sgn > 0 else (px, p["entry"])
        charges = costs.round_trip(kind, buy_px, sell_px, units, self.s.risk)
        pnl = sgn * (px - p["entry"]) * units - charges          # NET of brokerage, STT, exchange, stamp, GST
        realised = (p["realised"] or 0) + pnl
        left = p["open_units"] - units
        if partial and left > 0:
            self.store.update_position(p["id"], open_units=left, realised=realised)
        else:
            self.store.update_position(p["id"], open_units=0, realised=realised, pnl=round(realised, 2), status="CLOSED",
                                       exit_px=px, exit_reason=reason, closed=self.clock().isoformat())
        self.store.event("EXIT", p["sym"], id=p["id"], reason=reason, price=px, units=units, pnl=round(pnl, 2),
                         charges=round(charges, 2), mode=p["mode"])
        self.version += 1

    def _paper_exit(self, st, p, units, reason, partial=False):
        side = "SELL" if p["side"] == "LONG" else "BUY"
        r = self.paper.status(self.paper.market(st.inst, side, units, f"X{p['id']}"))
        self._book_exit(p, units, r.avg, reason, partial)

    def _live_exit_async(self, st, p, units, reason):
        self.store.update_position(p["id"], status="EXITING")
        self.exec.submit(self._live_exit, st.inst, p["id"], units, reason)

    def _live_exit(self, inst, pid, units, reason):
        try:
            p = self.store.position(pid)
            if p["sl_order"]:
                self.live.cancel(p["sl_order"])
                slr = self.live.status(p["sl_order"])
                if slr.status == "COMPLETE":            # stop filled first
                    with self.lock:
                        self._book_exit(p, slr.filled, slr.avg, "STOP", False)
                    return
            side = "SELL" if p["side"] == "LONG" else "BUY"
            r = self.live.wait(self.live.market(inst, side, units, f"FPX{pid}{reason}"))
            with self.lock:
                p = self.store.position(pid)
                if r.filled > 0:
                    self._book_exit(p, r.filled, r.avg, reason, False)
                else:
                    self.store.update_position(pid, status="OPEN")
                    self.store.event("EXIT_FAILED", inst.name, id=pid, status=r.status, message=r.message)
        except Exception as e:
            log.exception("live exit failed")
            self.store.event("LIVE_ERROR", inst.name, id=pid, error=str(e)[:300])

    def _live_t1(self, inst, pid):
        """T1: book half (if >1 lot), then replace the protective stop at breakeven for what is left."""
        try:
            p = self.store.position(pid)
            step = inst.lot_size if inst.kind == "FUT" else 1
            half = (p["open_units"] // step // 2) * step
            if p["sl_order"]:
                self.live.cancel(p["sl_order"])
            side = "SELL" if p["side"] == "LONG" else "BUY"
            if half >= step:
                r = self.live.wait(self.live.market(inst, side, half, f"FPT{pid}"))
                with self.lock:
                    if r.filled > 0:
                        self._book_exit(self.store.position(pid), r.filled, r.avg, "T1", True)
            p = self.store.position(pid)
            sl = self.live.stop_order(inst, side, p["open_units"], p["entry"], f"FPB{pid}")
            with self.lock:
                self.store.update_position(pid, stop=p["entry"], sl_order=sl)
                self.store.event("STOP_TO_BREAKEVEN", inst.name, id=pid)
        except Exception as e:
            log.exception("live T1 failed")
            self.store.event("LIVE_ERROR", inst.name, id=pid, error=str(e)[:300])

    def exit_position(self, pid: int, reason="MANUAL") -> tuple[bool, str]:
        with self.lock:
            p = self.store.position(pid)
            if not p or p["status"] != "OPEN":
                return False, "Position is not open."
            st = self.by_name[p["sym"]]
            if p["mode"] == "paper":
                self._paper_exit(st, p, p["open_units"], reason)
            else:
                self._live_exit_async(st, p, p["open_units"], reason)
            return True, ""

    def kill(self) -> int:
        """Flatten everything, force paper + manual, block entries for the rest of the day."""
        with self.lock:
            n = 0
            for p in self.store.open_positions():
                if p["status"] == "OPEN":
                    self.exit_position(p["id"], "KILL_SWITCH")
                    n += 1
            self.store.set("exec_mode", "paper")
            self.store.set("auto", False)
            self.store.set("killed_day", today())
            self.store.event("KILL_SWITCH", positions=n)
            self.version += 1
            return n

    def resume(self):
        self.store.set("killed_day", None)
        self.store.event("RESUMED")

    # ---------- housekeeping (every second) ----------
    def warmup(self, ticks) -> int:
        """Rebuild today's bars from recorded ticks on (re)start. No signals, no orders, nothing re-recorded."""
        with self.lock:
            real, self.warming = self.clock, True
            for st in self.insts.values():
                for tf in st.builders:
                    st.builders[tf].bars, st.builders[tf].cvd, st.builders[tf].session_day = [], 0, None
            box = {"t": real()}
            self.clock = lambda: box["t"]
            n = 0
            try:
                for t in ticks:
                    box["t"] = t.ts
                    self.on_ticks([t])
                    n += 1
            finally:
                self.clock, self.warming = real, False
                self.version += 1
            return n

    def housekeeping(self):
        now = self.clock()
        with self.lock:
            for st in self.insts.values():
                for tf, b in st.builders.items():
                    closed = b.roll(now)
                    if closed:
                        self._on_close(st, tf, closed)
            if self.risk.square_off_due(now):
                for p in self.store.open_positions():
                    if p["status"] == "OPEN":
                        self.exit_position(p["id"], "SQUARE_OFF")
            if self.mode == "live" and not self.token_ok:
                self.store.set("exec_mode", "paper")
                self.store.event("MODE", mode="paper", why="Kite session lost")
            # live: protective stop status, and backup exit if price is through the stop but the SL has not filled
            if self.live and time.time() - self.last_live_poll > 2:
                self.last_live_poll = time.time()
                for p in self.store.open_positions():
                    if p["mode"] == "live" and p["status"] == "OPEN":
                        self.exec.submit(self._poll_live, p["id"])
        if self.rec and now.second == 0:
            self.rec.flush()

    def _poll_live(self, pid):
        try:
            p = self.store.position(pid)
            if not p or p["status"] != "OPEN" or not p["sl_order"]:
                return
            r = self.live.status(p["sl_order"])
            with self.lock:
                if r.status == "COMPLETE":
                    self._book_exit(p, r.filled, r.avg, "STOP" if not p["t1_done"] else "BREAKEVEN", False)
                    self.stop_breach.pop(pid, None)
                    return
                since = self.stop_breach.get(pid)
                st = self.by_name[p["sym"]]
            if since and time.time() - since > 3:
                self._live_exit(st.inst, pid, p["open_units"], "STOP_BACKUP")
        except Exception as e:
            log.warning("poll live failed: %s", e)

    # ---------- views ----------
    def snapshot(self, name: str, tf: int, n_bars: int = 0) -> dict:
        with self.lock:
            st = self.by_name.get(name)
            if not st:
                return {}
            b = st.builders.get(tf)
            t = st.last
            ratio, mv = self.s.flow.imbalance_ratio, self.s.flow.imbalance_min_vol
            out = {
                "sym": name, "tf": tf, "version": self.version, "row": st.inst.row,
                "ltp": t.ltp if t else None, "ts": t.ts.isoformat() if t else None,
                "bids": [list(x) for x in t.bids] if t else [], "asks": [list(x) for x in t.asks] if t else [],
                "tbq": t.total_buy_qty if t else 0, "tsq": t.total_sell_qty if t else 0, "oi": t.oi if t else 0,
                "live": b.live.to_dict(ratio, mv) if b and b.live else None,
            }
            if n_bars and b:
                out["bars"] = [x.to_dict(ratio, mv) for x in b.closed_bars()[-n_bars:]]
            return out

    def status(self) -> dict:
        open_ = self.store.open_positions()
        day = self.store.positions(day=today())
        realised = sum((p["pnl"] or 0) for p in day if p["status"] == "CLOSED") + sum((p["realised"] or 0) for p in open_)
        return {
            "mode": self.mode, "auto": self.auto, "killed": self.killed, "token_ok": self.token_ok,
            "feed": self.feed_status, "version": self.version,
            "pnl": {"realised": round(realised, 2), "unrealised": round(self._unrealised(), 2)},
            "positions": [self._pos_view(p) for p in open_],
            "signals": [s for s in self.store.signals(day=today(), n=30)],
            "risk": asdict(self.s.risk),
            "instruments": [st.inst.to_dict() for st in self.insts.values()],
        }

    def _pos_view(self, p):
        st = self.by_name.get(p["sym"])
        ltp = st.last.ltp if st and st.last else None
        sgn = 1 if p["side"] == "LONG" else -1
        upnl = sgn * (ltp - p["entry"]) * (p["open_units"] or 0) if ltp and p["entry"] else 0
        return p | {"ltp": ltp, "upnl": round(upnl, 2)}
