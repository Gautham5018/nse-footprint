"""SQLite persistence (WAL) for signals, positions, events, closed bars and small state, plus a Parquet tick recorder."""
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
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, ts TEXT, day TEXT, sym TEXT, tf INT, setup TEXT, side TEXT,
  ref REAL, stop REAL, t1 REAL, t2 REAL, reason TEXT, zone TEXT, oi_context TEXT, bar_t TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY, day TEXT, sym TEXT, setup TEXT, side TEXT, mode TEXT,
  lots INT, units INT, entry REAL, stop REAL, t1 REAL, t2 REAL, status TEXT, opened TEXT, closed TEXT,
  exit_px REAL, exit_reason TEXT, pnl REAL, signal_id INT, t1_done INT DEFAULT 0, sl_order TEXT, entry_order TEXT,
  realised REAL DEFAULT 0, open_units INT, mfe REAL DEFAULT 0, mae REAL DEFAULT 0, stop0 REAL);
CREATE TABLE IF NOT EXISTS bars(sym TEXT, tf INT, t TEXT, data TEXT, PRIMARY KEY(sym, tf, t));
CREATE INDEX IF NOT EXISTS ix_pos_day ON positions(day);
CREATE INDEX IF NOT EXISTS ix_sig_day ON signals(day);
"""


def today() -> str:
    return datetime.now(IST).date().isoformat()


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(positions)")}
        if "stop0" not in cols:                       # migration for databases created before stop0 existed
            self.db.execute("ALTER TABLE positions ADD COLUMN stop0 REAL")
        self.lock = threading.RLock()

    def x(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args)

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
    def add_signal(self, sym, tf, s, status) -> int:
        cur = self.x("INSERT INTO signals(ts,day,sym,tf,setup,side,ref,stop,t1,t2,reason,zone,oi_context,bar_t,status)"
                     " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (datetime.now(IST).isoformat(), today(), sym, tf, s.setup, s.side, s.ref, s.stop, s.t1, s.t2, s.reason,
                      json.dumps(s.zone), s.oi_context, s.bar_t, status))
        return cur.lastrowid

    def set_signal_status(self, sid, status):
        self.x("UPDATE signals SET status=? WHERE id=?", (status, sid))

    def signal(self, sid):
        r = self.x("SELECT * FROM signals WHERE id=?", (sid,)).fetchone()
        return dict(r) if r else None

    def signals(self, day=None, n=200):
        q = "SELECT * FROM signals" + (" WHERE day=?" if day else "") + " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self.x(q, ((day, n) if day else (n,))).fetchall()]

    # positions
    def add_position(self, **p) -> int:
        cols = ",".join(p)
        cur = self.x(f"INSERT INTO positions({cols}) VALUES({','.join('?' * len(p))})", tuple(p.values()))
        return cur.lastrowid

    def update_position(self, pid, **p):
        sets = ",".join(f"{k}=?" for k in p)
        self.x(f"UPDATE positions SET {sets} WHERE id=?", (*p.values(), pid))

    def position(self, pid):
        r = self.x("SELECT * FROM positions WHERE id=?", (pid,)).fetchone()
        return dict(r) if r else None

    def open_positions(self):
        return [dict(r) for r in self.x("SELECT * FROM positions WHERE status IN ('PENDING','OPEN','EXITING')").fetchall()]

    def closed_positions(self, mode=None, since=None):
        q, a = "SELECT * FROM positions WHERE status='CLOSED'", []
        if mode:
            q += " AND mode=?"; a.append(mode)
        if since:
            q += " AND day>=?"; a.append(since)
        return [dict(r) for r in self.x(q + " ORDER BY id", tuple(a)).fetchall()]

    def positions(self, day=None, n=500):
        q = "SELECT * FROM positions" + (" WHERE day=?" if day else "") + " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self.x(q, ((day, n) if day else (n,))).fetchall()]

    # bars
    def save_bar(self, sym, tf, d: dict):
        self.x("INSERT OR REPLACE INTO bars(sym,tf,t,data) VALUES(?,?,?,?)", (sym, tf, d["t"], json.dumps(d)))

    def load_bars(self, sym, tf, since: str):
        return [json.loads(r[0]) for r in
                self.x("SELECT data FROM bars WHERE sym=? AND tf=? AND t>=? ORDER BY t", (sym, tf, since)).fetchall()]


class TickRecorder:
    """Buffers raw ticks and flushes them to /data/ticks/<day>/<HHMMSS>.parquet every `every` seconds.
    These files are the input for replay and, later, for backtesting the setups on real recorded flow."""

    def __init__(self, root: str, every: float = 30.0):
        self.root, self.every = Path(root), every
        self.buf: list[dict] = []
        self.lock = threading.Lock()
        self.last = datetime.now(IST)

    def add(self, row: dict):
        with self.lock:
            self.buf.append(row)
        if (datetime.now(IST) - self.last).total_seconds() >= self.every:
            self.flush()

    def flush(self):
        with self.lock:
            rows, self.buf = self.buf, []
            self.last = datetime.now(IST)
        if not rows:
            return
        import pyarrow as pa
        import pyarrow.parquet as pq
        now = datetime.now(IST)
        d = self.root / now.date().isoformat()
        d.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows), d / f"{now.strftime('%H%M%S%f')}.parquet", compression="zstd")
