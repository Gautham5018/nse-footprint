"""SQLite persistence (WAL): settings, events, signals, positions, cached historical candles and backtest runs."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .config import IST

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, sym TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, ts TEXT, day TEXT, sym TEXT, side TEXT, at TEXT, entry REAL,
  stop REAL, poc REAL, move_pct REAL, stop_pct REAL, strong INT, accepted INT, reason TEXT, status TEXT, details TEXT);
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY, day TEXT, sym TEXT, side TEXT, mode TEXT, instrument TEXT,
  tradingsymbol TEXT, token INT, exchange TEXT, lot_size INT, lots INT, qty INT, entry_spot REAL, stop0 REAL, stop REAL,
  target REAL, entry_px REAL, exit_px REAL, exit_spot REAL, status TEXT, opened TEXT, closed TEXT, exit_reason TEXT,
  gross REAL, charges REAL, pnl REAL, margin REAL, signal_id INT, entry_order TEXT, sl_order TEXT, best REAL,
  mfe_r REAL DEFAULT 0, mae_r REAL DEFAULT 0, note TEXT);
CREATE TABLE IF NOT EXISTS candles(sym TEXT, t TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY(sym, t));
CREATE TABLE IF NOT EXISTS daily(sym TEXT, d TEXT, c REAL, PRIMARY KEY(sym, d));
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, created TEXT, name TEXT, config TEXT, summary TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS fut_daily(sym TEXT, d TEXT, c REAL, oi REAL, PRIMARY KEY(sym, d));
CREATE TABLE IF NOT EXISTS daily_ohlc(sym TEXT, d TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY(sym, d));
CREATE TABLE IF NOT EXISTS opt_candles(token INTEGER, t TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY(token, t));
CREATE TABLE IF NOT EXISTS opt_fetched(token INTEGER, d TEXT, n INTEGER, PRIMARY KEY(token, d));
CREATE INDEX IF NOT EXISTS ix_pos_day ON positions(day);
CREATE INDEX IF NOT EXISTS ix_sig_day ON signals(day);
CREATE INDEX IF NOT EXISTS ix_candles_t ON candles(t);
"""


def today() -> str:
    return datetime.now(IST).date().isoformat()


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()
        self._migrate()

    # columns added after the first release (ALTER TABLE is a no-op when they already exist)
    POSITION_COLUMNS = {"exp_entry": "REAL", "exp_exit": "REAL", "entry_spread_pct": "REAL", "exit_spread_pct": "REAL",
                        "entry_slip_pct": "REAL", "exit_slip_pct": "REAL", "slip_cost": "REAL",
                        "opt_peak": "REAL"}

    def _migrate(self):
        have = {r[1] for r in self.db.execute("PRAGMA table_info(positions)").fetchall()}
        for col, typ in self.POSITION_COLUMNS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE positions ADD COLUMN {col} {typ}")

    def x(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    def many(self, sql, rows):
        with self.lock:
            self.db.execute("BEGIN")
            try:
                self.db.executemany(sql, rows)
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    # kv
    def get(self, key, default=None):
        r = self.x("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def set(self, key, value):
        self.x("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value, default=str)))

    def event(self, kind, sym="", **payload):
        self.x("INSERT INTO events(ts,kind,sym,payload) VALUES(?,?,?,?)",
               (datetime.now(IST).isoformat(), kind, sym, json.dumps(payload, default=str)))

    def events(self, n=100):
        return [dict(r) | {"payload": json.loads(r["payload"])} for r in
                self.x("SELECT * FROM events ORDER BY id DESC LIMIT ?", (n,)).fetchall()]

    # signals
    def add_signal(self, day: str, s, status: str) -> int:
        cur = self.x("INSERT INTO signals(ts,day,sym,side,at,entry,stop,poc,move_pct,stop_pct,strong,accepted,reason,status,details)"
                     " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (datetime.now(IST).isoformat(), day, s.sym, s.side, s.at, s.entry, s.stop, s.poc, s.move_pct, s.stop_pct,
                      int(s.strong), int(s.accepted), s.reason, status, json.dumps(s.details)))
        return cur.lastrowid

    def set_signal_status(self, sid, status):
        self.x("UPDATE signals SET status=? WHERE id=?", (status, sid))

    def signal(self, sid):
        r = self.x("SELECT * FROM signals WHERE id=?", (sid,)).fetchone()
        return dict(r) if r else None

    def signals(self, day=None, n=300):
        q = "SELECT * FROM signals" + (" WHERE day=?" if day else "") + " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self.x(q, ((day, n) if day else (n,))).fetchall()]

    # positions
    def add_position(self, **p) -> int:
        cols = ",".join(p)
        return self.x(f"INSERT INTO positions({cols}) VALUES({','.join('?' * len(p))})", tuple(p.values())).lastrowid

    def update_position(self, pid, **p):
        self.x(f"UPDATE positions SET {','.join(f'{k}=?' for k in p)} WHERE id=?", (*p.values(), pid))

    def position(self, pid):
        r = self.x("SELECT * FROM positions WHERE id=?", (pid,)).fetchone()
        return dict(r) if r else None

    def open_positions(self):
        return [dict(r) for r in self.x("SELECT * FROM positions WHERE status IN ('PENDING','OPEN','EXITING')").fetchall()]

    def positions(self, day=None, n=500):
        q = "SELECT * FROM positions" + (" WHERE day=?" if day else "") + " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self.x(q, ((day, n) if day else (n,))).fetchall()]

    def closed_positions(self, mode=None):
        q, a = "SELECT * FROM positions WHERE status='CLOSED'", []
        if mode:
            q += " AND mode=?"
            a.append(mode)
        return [dict(r) for r in self.x(q + " ORDER BY id", tuple(a)).fetchall()]

    # candles (historical cache, one timeframe)
    def save_candles(self, sym: str, rows: list[tuple]):
        """rows: (t_iso, o, h, l, c, v)"""
        self.many("INSERT OR REPLACE INTO candles(sym,t,o,h,l,c,v) VALUES(?,?,?,?,?,?,?)", [(sym, *r) for r in rows])

    def save_daily(self, sym: str, rows: list[tuple]):
        self.many("INSERT OR REPLACE INTO daily(sym,d,c) VALUES(?,?,?)", [(sym, *r) for r in rows])

    def save_opt_candles(self, token: int, day: str, rows: list[tuple]):
        """Real Kite 1-minute candles of one option contract for one day; an empty day is remembered too."""
        self.many("INSERT OR REPLACE INTO opt_candles(token,t,o,h,l,c,v) VALUES(?,?,?,?,?,?,?)", [(token, *r) for r in rows])
        self.x("INSERT OR REPLACE INTO opt_fetched(token,d,n) VALUES(?,?,?)", (token, day, len(rows)))

    def opt_candles(self, token: int, day: str) -> list[tuple] | None:
        """None = never fetched; [] = fetched, no trades that day."""
        if not self.x("SELECT 1 FROM opt_fetched WHERE token=? AND d=?", (token, day)).fetchone():
            return None
        return [tuple(r) for r in self.x("SELECT t,o,h,l,c,v FROM opt_candles WHERE token=? AND t>=? AND t<? ORDER BY t",
                                         (token, day, day + "~")).fetchall()]

    def save_fut_daily(self, sym: str, rows: list[tuple]):
        """rows: (d, close, oi) of the near-month future."""
        self.many("INSERT OR REPLACE INTO fut_daily(sym,d,c,oi) VALUES(?,?,?,?)", [(sym, *r) for r in rows])

    def fut_daily(self, sym: str, n: int = 10) -> list[tuple]:
        return [tuple(r) for r in self.x("SELECT d,c,oi FROM fut_daily WHERE sym=? ORDER BY d DESC LIMIT ?",
                                         (sym, n)).fetchall()][::-1]

    def save_daily_ohlc(self, sym: str, rows: list[tuple]):
        """rows: (d, o, h, l, c, v) from Kite daily candles."""
        self.many("INSERT OR REPLACE INTO daily_ohlc(sym,d,o,h,l,c,v) VALUES(?,?,?,?,?,?,?)", [(sym, *r) for r in rows])

    def daily_ohlc(self, sym: str, n: int = 60) -> list[tuple]:
        return [tuple(r) for r in self.x("SELECT d,o,h,l,c,v FROM daily_ohlc WHERE sym=? ORDER BY d DESC LIMIT ?",
                                         (sym, n)).fetchall()][::-1]

    def candles(self, sym: str, start: str, end: str) -> list[tuple]:
        return [tuple(r) for r in self.x("SELECT t,o,h,l,c,v FROM candles WHERE sym=? AND t>=? AND t<? ORDER BY t",
                                         (sym, start, end)).fetchall()]

    def daily_closes(self, sym: str) -> list[tuple]:
        return [tuple(r) for r in self.x("SELECT d,c FROM daily WHERE sym=? ORDER BY d", (sym,)).fetchall()]

    def candle_coverage(self) -> dict:
        r = self.x("SELECT COUNT(DISTINCT sym), MIN(t), MAX(t), COUNT(*) FROM candles").fetchone()
        return {"stocks": r[0], "first": r[1], "last": r[2], "candles": r[3]}

    def last_candle(self, sym: str) -> str | None:
        r = self.x("SELECT MAX(t) FROM candles WHERE sym=?", (sym,)).fetchone()
        return r[0] if r else None

    def candle_days(self) -> list[str]:
        return [r[0] for r in self.x("SELECT DISTINCT substr(t,1,10) FROM candles ORDER BY 1").fetchall()]

    # backtest runs
    def add_run(self, name, config, summary, result) -> int:
        return self.x("INSERT INTO runs(created,name,config,summary,result) VALUES(?,?,?,?,?)",
                      (datetime.now(IST).isoformat(), name, json.dumps(config), json.dumps(summary),
                       json.dumps(result, default=str))).lastrowid

    def runs(self, n=50):
        return [{"id": r["id"], "created": r["created"], "name": r["name"], "config": json.loads(r["config"]),
                 "summary": json.loads(r["summary"])}
                for r in self.x("SELECT id,created,name,config,summary FROM runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()]

    def run(self, rid):
        r = self.x("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        if not r:
            return None
        return {"id": r["id"], "created": r["created"], "name": r["name"], "config": json.loads(r["config"]),
                "summary": json.loads(r["summary"]), "result": json.loads(r["result"])}

    def delete_run(self, rid):
        self.x("DELETE FROM runs WHERE id=?", (rid,))
