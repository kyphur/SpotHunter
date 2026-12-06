"""SQLite store: logged QSOs and a callsign lookup cache."""

import json
import os
import sqlite3
import threading
import time

from .config import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS qsos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call TEXT NOT NULL,
    time_on TEXT NOT NULL,      -- ISO UTC
    freq_khz REAL,
    band TEXT,
    mode TEXT,
    rst_sent TEXT,
    rst_rcvd TEXT,
    name TEXT,
    qth TEXT,
    grid TEXT,
    sig TEXT,                   -- POTA / WWFF / ''
    ref TEXT,                   -- park reference(s), comma separated
    comment TEXT,
    adif TEXT
);
CREATE INDEX IF NOT EXISTS qsos_call ON qsos(call);
CREATE INDEX IF NOT EXISTS qsos_ref ON qsos(ref);
CREATE TABLE IF NOT EXISTS lookup_cache (
    call TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    fetched REAL NOT NULL
);
"""


class Database:
    def __init__(self, path=None):
        self.path = path or os.path.join(data_dir(), "spothunter.db")
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # ---- QSOs -------------------------------------------------------------
    def add_qso(self, q, adif):
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO qsos (call,time_on,freq_khz,band,mode,rst_sent,rst_rcvd,name,qth,grid,sig,ref,comment,adif)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (q.get("call", ""), q.get("time_on", ""), q.get("freq_khz"), q.get("band", ""),
                 q.get("mode", ""), q.get("rst_sent", ""), q.get("rst_rcvd", ""), q.get("name", ""),
                 q.get("qth", ""), q.get("grid", ""), q.get("sig", ""), q.get("ref", ""),
                 q.get("comment", ""), adif),
            )
            self.conn.commit()
            return cur.lastrowid

    def worked_summary(self):
        """Everything the spot table needs to mark worked calls/parks in one query each."""
        with self.lock:
            calls = {}
            for r in self.conn.execute("SELECT call, band, substr(time_on,1,10) AS day FROM qsos"):
                calls.setdefault(r["call"], []).append((r["band"], r["day"]))
            refs = {}
            for r in self.conn.execute("SELECT ref FROM qsos WHERE ref <> ''"):
                for ref in r["ref"].split(","):
                    ref = ref.strip().upper()
                    if ref:
                        refs[ref] = refs.get(ref, 0) + 1
        return calls, refs

    def history(self, call, limit=20):
        with self.lock:
            rows = self.conn.execute(
                "SELECT call,time_on,freq_khz,band,mode,ref,rst_sent,rst_rcvd FROM qsos"
                " WHERE call = ? ORDER BY time_on DESC LIMIT ?", (call.upper(), limit)).fetchall()
        return [dict(r) for r in rows]

    def ref_count(self, ref):
        ref = (ref or "").upper()
        if not ref:
            return 0
        with self.lock:
            row = self.conn.execute(
                "SELECT COUNT(*) FROM qsos WHERE ',' || REPLACE(ref,' ','') || ',' LIKE ?",
                (f"%,{ref},%",)).fetchone()
        return row[0]

    def recent(self, limit=50):
        with self.lock:
            rows = self.conn.execute(
                "SELECT id,call,time_on,freq_khz,band,mode,ref,name,rst_sent,rst_rcvd FROM qsos"
                " ORDER BY time_on DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---- lookup cache -----------------------------------------------------
    def cache_get(self, call, max_age):
        with self.lock:
            row = self.conn.execute("SELECT data, fetched FROM lookup_cache WHERE call = ?", (call,)).fetchone()
        if row and time.time() - row["fetched"] < max_age:
            return json.loads(row["data"])
        return None

    def clear_misses(self):
        """Forget failed lookups (for example after a HamQTH login is added)."""
        with self.lock:
            self.conn.execute("DELETE FROM lookup_cache WHERE data LIKE '%\"found\": false%'")
            self.conn.commit()

    def cache_put(self, call, data):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO lookup_cache (call, data, fetched) VALUES (?,?,?)",
                              (call, json.dumps(data), time.time()))
            self.conn.commit()
