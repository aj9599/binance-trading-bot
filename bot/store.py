"""SQLite storage shared by the bot loop and the dashboard."""
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS positions (
  symbol TEXT PRIMARY KEY, qty REAL, entry REAL, stop REAL, high REAL,
  cost REAL, opened_at REAL, stop_order_id INTEGER, side TEXT DEFAULT 'long');
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, side TEXT, qty REAL, price REAL,
  quote REAL, pnl REAL, reason TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS equity (ts REAL PRIMARY KEY, equity REAL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, level TEXT, msg TEXT);
"""


class Store:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            # WAL: the dashboard can read while the bot writes, and a crash cannot leave a half-written page
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.executescript(SCHEMA)
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(positions)")}
            if "side" not in cols:   # databases from before 1.4.0 only had long positions
                self.db.execute("ALTER TABLE positions ADD COLUMN side TEXT DEFAULT 'long'")
                self.db.commit()

    def _x(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # key/value state
    def get(self, key, default=None):
        r = self.q("SELECT value FROM state WHERE key=?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def set(self, key, value):
        self._x("INSERT OR REPLACE INTO state VALUES (?,?)", (key, json.dumps(value)))

    def log(self, msg, level="info"):
        print(f"[{level}] {msg}", flush=True)
        self._x("INSERT INTO events (ts, level, msg) VALUES (?,?,?)", (time.time(), level, msg))

    # positions
    def positions(self):
        return {r["symbol"]: r for r in self.q("SELECT * FROM positions")}

    def save_position(self, p: dict):
        p = {"side": "long"} | dict(p)
        self._x("INSERT OR REPLACE INTO positions (symbol, qty, entry, stop, high, cost, opened_at, stop_order_id, side) "
                "VALUES (:symbol,:qty,:entry,:stop,:high,:cost,:opened_at,:stop_order_id,:side)", p)

    def drop_position(self, symbol):
        self._x("DELETE FROM positions WHERE symbol=?", (symbol,))

    def add_trade(self, **t):
        t.setdefault("ts", time.time())
        t.setdefault("pnl", None)
        self._x("INSERT INTO trades (symbol, side, qty, price, quote, pnl, reason, ts) "
                "VALUES (:symbol,:side,:qty,:price,:quote,:pnl,:reason,:ts)", t)

    def add_equity(self, equity):
        self._x("INSERT OR REPLACE INTO equity VALUES (?,?)", (time.time(), equity))

    def prune_equity(self, keep_days=7, now=None) -> int:
        """Older than keep_days: keep only the last value of each hour (charts over weeks need no more).
        Returns the number of rows removed."""
        cutoff = (now or time.time()) - keep_days * 86400
        cur = self._x("DELETE FROM equity WHERE ts < ? AND ts NOT IN ("
                      "SELECT MAX(ts) FROM equity WHERE ts < ? GROUP BY CAST(ts / 3600 AS INTEGER))", (cutoff, cutoff))
        return cur.rowcount
