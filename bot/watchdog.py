"""Keeps the bot honest about being alive.

- Inside the container: if a trading loop has not come round for STALE seconds (hung thread,
  stuck connection), the process exits with an error and Docker's restart policy starts it again.
- Outside: with HEALTHCHECK_URL set (e.g. a free healthchecks.io check), the bot pings that URL
  every few minutes while it can talk to Binance. If the pings stop (NAS off, power cut, router down,
  Binance unreachable for long), healthchecks.io sends a message to your phone.
"""
import os
import threading
import time

import requests

STALE = 600          # seconds without a loop pass before the process restarts itself
PING_EVERY = 300     # seconds between pings to HEALTHCHECK_URL


def stale_after(engines) -> float:
    """A loop may sleep LOOP_SECONDS between passes: never call it hung before three of those."""
    loops = [getattr(getattr(e, "cfg", None), "loop_seconds", 30) for e in engines.values()]
    return max([STALE] + [3 * x + 60 for x in loops])


def status(engines, stores, now=None, stale=None) -> dict:
    """{'ok': bool, 'loops': {area: seconds since the loop last came round}, 'binance': {area: seconds since last good pass}}"""
    now = now or time.time()
    loops = {m: round(now - getattr(e, "alive", now)) for m, e in engines.items()}
    good = {}
    for m, st in stores.items():
        hb = st.get("heartbeat")
        good[m] = round(now - hb) if hb else None
    stale = stale or stale_after(engines)
    ok = all(v < stale for v in loops.values())
    return {"ok": ok, "loops": loops, "binance": good}


class Watchdog:
    def __init__(self, engines, stores, url=None, exit_fn=None, log_store=None):
        self.engines, self.stores = engines, stores
        self.url = (url or os.getenv("HEALTHCHECK_URL", "")).strip()
        self.exit_fn = exit_fn or (lambda: os._exit(1))
        self.log = log_store
        self._last_ping = 0.0
        self.stale = stale_after(engines)

    def check(self, now=None):
        now = now or time.time()
        s = status(self.engines, self.stores, now, self.stale)
        if self.engines and not s["ok"]:
            if self.log is not None:
                self.log.log(f"Watchdog: Handelsschleife hängt ({s['loops']} s). Bot startet neu.", "error")
            self.exit_fn()
            return
        if self.url and now - self._last_ping >= PING_EVERY:
            # ping only while at least one area talks to Binance; silence = alarm on the phone
            fresh = [v for v in s["binance"].values() if v is not None and v < self.stale]
            if fresh or not self.engines:
                try:
                    requests.get(self.url, timeout=10)
                    self._last_ping = now
                except Exception:
                    pass        # no internet: the missing ping is exactly the alarm

    def run_forever(self, every=30):
        while True:
            time.sleep(every)
            try:
                self.check()
            except Exception:
                pass


def start(engines, stores, log_store=None) -> Watchdog:
    w = Watchdog(engines, stores, log_store=log_store)
    threading.Thread(target=w.run_forever, daemon=True).start()
    return w
