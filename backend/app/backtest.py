"""RECORDED-TICK BACKTEST: replays ticks saved by TickRecorder through the same Engine, setups, risk gates and
paper fills used live (Auto-trade on, paper mode). Kite provides no historical ticks or depth, so only days this
app recorded can be tested. Results are net of modelled charges (costs.py).

Memory-safe: recorded Parquet files are 30-second chunks, read one at a time.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from .config import IST
from .engine import Engine
from .flow import Tick
from .instruments import Inst
from .reports import pnl_report, setup_stats
from .store import Store

log = logging.getLogger("backtest")


def recorded_days(data_dir: str) -> list[dict]:
    root = Path(data_dir) / "ticks"
    out = []
    for d in sorted(root.glob("????-??-??")) if root.exists() else []:
        files = list(d.glob("*.parquet"))
        if files and (Path(data_dir) / f"instruments-{d.name}.json").exists():
            out.append({"day": d.name, "files": len(files), "mb": round(sum(f.stat().st_size for f in files) / 1e6, 1)})
    return out


def fix_ts(ts: datetime) -> datetime:
    """Ticks recorded before 2026-12-02 ~10:45 IST carry the UTC clock labelled +05:30. NSE has no trading between
    03:00 and 08:00 IST, so a stamp in that window is such a record: shift it by 5h30m."""
    if 3 <= ts.hour < 8:
        return ts + timedelta(hours=5, minutes=30)
    return ts


def iter_ticks(data_dir: str, day: str):
    import pyarrow.parquet as pq
    for f in sorted((Path(data_dir) / "ticks" / day).glob("*.parquet")):
        rows = pq.read_table(f).to_pylist()
        rows.sort(key=lambda r: r["ts"])
        for r in rows:
            yield Tick(int(r["token"]), fix_ts(datetime.fromisoformat(r["ts"])), r["ltp"], r["vol"],
                       [tuple(x) for x in r["bids"]], [tuple(x) for x in r["asks"]], r["tbq"], r["tsq"], r["oi"], r["lq"])


class _Clock:
    t = None

    def __call__(self):
        return self.t


def run_day(settings, data_dir: str, day: str, stop_flag=None) -> list[dict]:
    insts = [Inst(**d) for d in json.loads((Path(data_dir) / f"instruments-{day}.json").read_text())]
    s = replace(settings, feed="replay")
    eng = Engine(s, Store(":memory:"), recorder=None)
    clock = _Clock()
    clock.t = datetime.fromisoformat(day + "T09:00:00").replace(tzinfo=IST)
    eng.clock = clock
    eng.set_instruments(insts)
    eng.store.set("auto", True)
    eng.store.set("exec_mode", "paper")
    last_sec = None
    for t in iter_ticks(data_dir, day):
        if stop_flag and stop_flag.is_set():
            break
        clock.t = t.ts
        eng.on_ticks([t])
        sec = t.ts.replace(microsecond=0)
        if sec != last_sec:
            last_sec = sec
            eng.housekeeping()
    if clock.t:                                   # close anything still open at the end of the recording
        clock.t = clock.t.replace(hour=15, minute=15, second=1)
        eng.housekeeping()
    closed = [p for p in eng.store.positions(n=10_000) if p["status"] == "CLOSED"]
    for p in closed:
        p["day"] = day
    signals = eng.store.signals(n=10_000)
    return closed, signals


class BacktestJob:
    """One background backtest at a time; progress and the last result are kept in the app store."""

    def __init__(self, store: Store, settings):
        self.store, self.settings = store, settings
        self.thread = None
        self.stop_flag = threading.Event()

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, days: list[str], setups: list[str] | None, risk: dict | None, strategy_tf: int | None):
        if self.running():
            return False, "A backtest is already running."
        avail = {d["day"] for d in recorded_days(self.settings.data_dir)}
        days = [d for d in days if d in avail]
        if not days:
            return False, "No recorded tick data for the selected days."
        s = self.settings
        if setups:
            s = replace(s, enabled_setups=setups)
        if strategy_tf:
            s = replace(s, strategy_tf=int(strategy_tf))
        if risk:
            s = replace(s, risk=replace(s.risk, **{k: type(getattr(s.risk, k))(v) for k, v in risk.items() if hasattr(s.risk, k)}))
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._run, args=(s, days), daemon=True, name="backtest")
        self.thread.start()
        return True, ""

    def cancel(self):
        self.stop_flag.set()

    def _run(self, s, days):
        t0 = time.time()
        params = {"days": days, "setups": s.enabled_setups, "strategy_tf": s.strategy_tf,
                  "risk": {k: getattr(s.risk, k) for k in ("risk_per_trade", "max_daily_loss", "max_open_positions", "max_trades_per_day")}}
        self.store.set("backtest_status", {"state": "RUNNING", "done": 0, "total": len(days), "params": params})
        trades, sigs = [], 0
        try:
            for i, day in enumerate(days):
                if self.stop_flag.is_set():
                    break
                closed, signals = run_day(s, s.data_dir, day, self.stop_flag)
                trades += closed
                sigs += len(signals)
                self.store.set("backtest_status", {"state": "RUNNING", "done": i + 1, "total": len(days), "current": day, "params": params})
            res = {"label": "RECORDED-TICK BACKTEST (net of modelled charges)", "params": params, "signals": sigs,
                   "report": pnl_report(trades), "setups": setup_stats(trades),
                   "trades": [{k: p.get(k) for k in ("day", "sym", "setup", "side", "lots", "units", "entry", "stop0", "exit_px",
                                                     "exit_reason", "pnl", "opened", "closed")} for p in trades][-1000:],
                   "seconds": round(time.time() - t0, 1), "finished": datetime.now().isoformat(timespec="seconds"),
                   "cancelled": self.stop_flag.is_set()}
            self.store.set("backtest_result", res)
            self.store.set("backtest_status", {"state": "DONE", "done": len(days), "total": len(days), "params": params})
        except Exception as e:
            log.exception("backtest failed")
            self.store.set("backtest_status", {"state": "ERROR", "error": f"{type(e).__name__}: {e}"[:300], "params": params})
