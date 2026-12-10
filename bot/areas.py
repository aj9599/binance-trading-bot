"""Spot and futures run side by side as two independent areas.

Each area has its own database (positions, trades, settings, coins, risk baselines)
and its own engine. The spot area uses DB_PATH, futures uses the same name with
"-futures" (bot.db -> bot-futures.db). A coin can only be in one area at a time.
"""
import copy
import os
import time

from .config import Settings
from .store import Store

MARKETS = ("spot", "futures")
NAMES = {"spot": "Spot", "futures": "Futures"}
# state that belongs to the account an area trades in
AREA_KEYS = ("settings", "symbols", "enabled", "paused_reason", "peak_equity", "day", "day_start_equity",
             "last_equity", "account", "market")


def db_path(cfg: Settings, market: str) -> str:
    if market == "spot":
        return cfg.db_path
    root, ext = os.path.splitext(cfg.db_path)
    return f"{root}-futures{ext or '.db'}"


def area_cfg(cfg: Settings, market: str) -> Settings:
    c = copy.deepcopy(cfg)
    c.market = market
    if hasattr(cfg, "env_defaults"):
        del c.env_defaults
    return c


def open_stores(cfg: Settings) -> dict:
    stores = {m: Store(db_path(cfg, m)) for m in MARKETS}
    on = migrate(cfg, stores) or cfg.market
    for m, st in stores.items():
        first = m == on   # the market used before 2.0 (dashboard choice, else MARKET in .env) starts on
        if st.get("active") is None:
            st.set("active", first)
        if st.get("symbols") is None and not first:
            st.set("symbols", [])
    return stores


def _futures_since(spot: Store) -> float:
    """When the single-market bot (before 2.0) last switched to futures."""
    last_spot = spot.q("SELECT MAX(ts) AS t FROM events WHERE msg LIKE 'Markt umgestellt auf Spot%' "
                       "OR msg LIKE 'Bot % gestartet % (Spot%'")[0]["t"] or 0
    r = spot.q("SELECT MIN(ts) AS t FROM events WHERE ts >= ? AND (msg LIKE 'Markt umgestellt auf Futures%' "
               "OR msg LIKE 'Bot % gestartet % (Futures%')", (last_spot,))[0]["t"]
    return r if r is not None else time.time()


def migrate(cfg: Settings, stores: dict):
    """Before 2.0 there was one database, used for whichever market was switched on.
    If that was futures, move its open positions, recent trades and settings to the
    futures database once, so nothing is lost and spot starts clean."""
    spot, fut = stores["spot"], stores["futures"]
    if spot.get("areas_migrated"):
        return None
    saved = spot.get("settings") or {}
    legacy = saved.get("market", cfg.market)
    was_futures = legacy == "futures"
    if was_futures and spot.get("active") is None:
        since = _futures_since(spot)
        for p in spot.positions().values():
            fut.save_position(p)
            spot.drop_position(p["symbol"])
        for t in spot.q("SELECT * FROM trades WHERE ts >= ?", (since,)):
            t.pop("id")
            fut.add_trade(**t)
        spot._x("DELETE FROM trades WHERE ts >= ?", (since,))
        for r in spot.q("SELECT ts, equity FROM equity WHERE ts >= ?", (since,)):
            fut._x("INSERT OR REPLACE INTO equity VALUES (?,?)", (r["ts"], r["equity"]))
        spot._x("DELETE FROM equity WHERE ts >= ?", (since,))
        for k in AREA_KEYS:
            v = spot.get(k)
            if v is not None:
                fut.set(k, v)
            spot.set(k, None)
        for r in spot.q("SELECT key, value FROM state WHERE key LIKE 'last_candle:%'"):
            fut._x("INSERT OR REPLACE INTO state VALUES (?,?)", (r["key"], r["value"]))
        spot.set("symbols", [])
        spot.set("active", False)
        fut.set("active", True)
        fut.log("Update auf 2.0: Futures hat jetzt einen eigenen Bereich. Positionen, Trades und "
                "Einstellungen wurden übernommen.")
    if "market" in saved:
        spot.set("settings", {k: v for k, v in (spot.get("settings") or {}).items() if k != "market"})
    if fut.get("settings") and "market" in fut.get("settings"):
        fut.set("settings", {k: v for k, v in fut.get("settings").items() if k != "market"})
    spot.set("areas_migrated", True)
    return legacy


class AllLocks:
    """Holds every engine's step lock, so the updater never restarts mid-order."""

    def __init__(self, locks):
        self.locks = list(locks)

    def acquire(self, timeout=-1):
        deadline = time.time() + timeout if timeout and timeout > 0 else None
        for lk in self.locks:
            left = -1 if deadline is None else max(0.0, deadline - time.time())
            lk.acquire(timeout=left)
        return True
