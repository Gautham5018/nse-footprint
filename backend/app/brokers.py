"""Paper and live brokers share one interface.

Paper fills at the real (live) quote: ask for buys and bid for sells when depth is known, else LTP ± slippage.
Live sends marketable LIMIT orders (MIS) and exchange-side stop-limit (SL) orders through Kite, tagged for idempotency.
A submitted live order is NOT a fill: callers wait() and use the broker-reported quantity and price.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass


@dataclass
class Leg:
    exchange: str          # NSE / NFO
    tradingsymbol: str
    token: int
    tick_size: float


def round_tick(px: float, tick: float) -> float:
    return round(round(px / tick) * tick, 2)


@dataclass
class OrderResult:
    status: str        # COMPLETE / OPEN / REJECTED / CANCELLED / TRIGGER_PENDING
    filled: int
    avg: float
    message: str = ""


class PaperBroker:
    mode = "paper"

    def __init__(self, book_fn, slippage_pct: float = 0.02):
        self.book_fn, self.slip = book_fn, slippage_pct / 100     # book_fn(token) -> (bid, ask, ltp)
        self.ids = itertools.count(1)
        self.orders: dict[str, OrderResult] = {}

    def market(self, leg: Leg, side: str, qty: int, tag: str) -> str:
        bid, ask, ltp = self.book_fn(leg.token)
        oid = f"P{next(self.ids)}"
        if not (ltp or bid or ask):
            self.orders[oid] = OrderResult("REJECTED", 0, 0.0, "no quote")
            return oid
        if side == "BUY":
            px = ask if ask else ltp * (1 + self.slip)
        else:
            px = bid if bid else ltp * (1 - self.slip)
        self.orders[oid] = OrderResult("COMPLETE", qty, round_tick(px, leg.tick_size))
        return oid

    def stop_order(self, leg, side, qty, trigger, tag):
        return None                     # paper stops are simulated by the engine

    def cancel(self, oid):
        pass

    def status(self, oid) -> OrderResult:
        return self.orders.get(oid, OrderResult("REJECTED", 0, 0.0, "unknown order"))

    def wait(self, oid, timeout=8.0):
        return self.status(oid)


class KiteBroker:
    mode = "live"

    def __init__(self, kite, book_fn, buffer_pct: float = 0.3, stop_buffer_pct: float = 1.0):
        self.kite, self.book_fn = kite, book_fn
        self.buffer_pct, self.stop_buffer_pct = buffer_pct, stop_buffer_pct

    def _existing(self, tag):
        for o in self.kite.orders():
            if o.get("tag") == tag and o.get("status") not in ("REJECTED", "CANCELLED"):
                return o["order_id"]
        return None

    def market(self, leg: Leg, side, qty, tag) -> str:
        """Marketable LIMIT (ask + buffer for BUY, bid − buffer for SELL). Idempotent on `tag`."""
        tag = tag[:20]
        ex = self._existing(tag)
        if ex:
            return ex
        bid, ask, ltp = self.book_fn(leg.token)
        ref = (ask or ltp) if side == "BUY" else (bid or ltp)
        if not ref:
            q = self.kite.quote([f"{leg.exchange}:{leg.tradingsymbol}"])[f"{leg.exchange}:{leg.tradingsymbol}"]
            ref = q["last_price"]
        px = ref * (1 + self.buffer_pct / 100) if side == "BUY" else ref * (1 - self.buffer_pct / 100)
        return self.kite.place_order(
            variety=self.kite.VARIETY_REGULAR, exchange=leg.exchange, tradingsymbol=leg.tradingsymbol,
            transaction_type=side, quantity=qty, product=self.kite.PRODUCT_MIS, order_type=self.kite.ORDER_TYPE_LIMIT,
            price=round_tick(px, leg.tick_size), validity=self.kite.VALIDITY_DAY, tag=tag)

    def stop_order(self, leg: Leg, side, qty, trigger, tag) -> str:
        """Exchange-side protective stop: SL (stop-limit) with a limit buffer beyond the trigger."""
        tag = tag[:20]
        ex = self._existing(tag)
        if ex:
            return ex
        lim = trigger * (1 - self.stop_buffer_pct / 100) if side == "SELL" else trigger * (1 + self.stop_buffer_pct / 100)
        return self.kite.place_order(
            variety=self.kite.VARIETY_REGULAR, exchange=leg.exchange, tradingsymbol=leg.tradingsymbol,
            transaction_type=side, quantity=qty, product=self.kite.PRODUCT_MIS, order_type=self.kite.ORDER_TYPE_SL,
            trigger_price=round_tick(trigger, leg.tick_size), price=round_tick(lim, leg.tick_size),
            validity=self.kite.VALIDITY_DAY, tag=tag)

    def modify_stop(self, oid, leg: Leg, side, trigger):
        lim = trigger * (1 - self.stop_buffer_pct / 100) if side == "SELL" else trigger * (1 + self.stop_buffer_pct / 100)
        self.kite.modify_order(variety=self.kite.VARIETY_REGULAR, order_id=oid,
                               trigger_price=round_tick(trigger, leg.tick_size), price=round_tick(lim, leg.tick_size))

    def cancel(self, oid):
        try:
            self.kite.cancel_order(variety=self.kite.VARIETY_REGULAR, order_id=oid)
        except Exception:
            pass

    def status(self, oid) -> OrderResult:
        last = self.kite.order_history(oid)[-1]
        st = last["status"]
        mapped = st if st in ("COMPLETE", "REJECTED", "CANCELLED", "TRIGGER PENDING") else "OPEN"
        return OrderResult(mapped.replace(" ", "_"), int(last.get("filled_quantity") or 0),
                           float(last.get("average_price") or 0), last.get("status_message") or "")

    def wait(self, oid, timeout=8.0, poll=0.5) -> OrderResult:
        waited = 0.0
        st = self.status(oid)
        while st.status == "OPEN" and waited < timeout:
            time.sleep(poll)
            waited += poll
            st = self.status(oid)
        if st.status == "OPEN":
            self.cancel(oid)
            st = self.status(oid)
        return st
