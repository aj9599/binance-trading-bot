"""Coin scanner: where every USDT coin on Binance stands for the bot's strategy. Display only.

Once per candle (and on request) it reads the candles of every tradable USDT spot pair, plus the
USDⓈ-M perpetuals that have no spot pair, and computes the same things the bot looks at:
trend filter (EMA200), distance EMA20 to EMA50 and whether it shrinks, fresh signals, and whether
the coin exists as a futures contract and how big the smallest futures order is.

Only public market data is used (no API key, nothing is traded). It reads from Binance's live
market data even when the bot runs in demo mode, because the demo exchange lists far fewer coins.
"""
import math
import re
import threading
import time

import pandas as pd

from . import outlook
from .exchange import Binance, BinanceError
from .futures import BinanceFutures
from .strategy import StrategyParams, add_indicators

SPOT_DATA_URL = "https://data-api.binance.vision"     # Binance's public, market-data-only endpoint
SPOT_FALLBACK_URL = "https://api.binance.com"
FUTURES_URL = "https://fapi.binance.com"
CANDLES = 499            # weight 2 per request on both APIs; enough to warm up EMA200
FRESH_CANDLES = 6        # a signal in the last 6 candles (one day on 4h) counts as fresh
MIN_GAP = 300            # seconds between two scans started by hand
PAUSE = 0.15             # seconds between two candle requests, keeps well under Binance's limits
STABLE = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "EUR", "EURI", "AEUR", "USD1", "USDE", "BFUSD",
          "RLUSD", "PYUSD", "XUSD", "USDS", "GBP", "TRY", "BRL", "UST", "USTC", "SUSD", "USDB", "U"}
SCALED = re.compile(r"^(1000000|1000|1M)(?=[A-Z])")   # futures contracts like 1000SHIB, 1MBABYDOGE


def base_of_contract(base: str) -> str:
    return SCALED.sub("", base)


def candle_seconds(interval: str) -> int:
    n, unit = int(interval[:-1]), interval[-1]
    return n * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]


def _clean(v):
    """NaN/inf (e.g. a coin whose price never moved) cannot go into JSON."""
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return v


def coin_row(df: pd.DataFrame, p: StrategyParams) -> dict:
    """Everything the scanner shows for one coin. df: raw closed candles, oldest first."""
    return {k: _clean(v) for k, v in _coin_row(df, p).items()}


def _coin_row(df: pd.DataFrame, p: StrategyParams) -> dict:
    last_close = float(df["close"].iloc[-1])
    step = (df["time"].iloc[-1] - df["time"].iloc[-2]).total_seconds() if len(df) > 1 else 0
    week = int(7 * 86400 / step) if step else 0
    row = {"price": last_close, "candles": len(df),
           "ch7d": (last_close / float(df["close"].iloc[-1 - week]) - 1) * 100 if week and len(df) > week else None}
    if len(df) < p.trend + 20:              # too new: EMA200 not meaningful yet
        return row | {"new": True}
    d = add_indicators(df, p)
    last = d.iloc[-1]
    o = outlook.outlook(d, p, shorts=True)
    recent = d.tail(FRESH_CANDLES)
    fresh_long = recent.loc[recent["entry_signal"], "time"]
    fresh_short = recent.loc[recent["short_signal"], "time"]
    longs, shorts = d.loc[d["entry_signal"], "time"], d.loc[d["short_signal"], "time"]
    return row | {
        "new": False,
        "above_trend": bool(last["close"] > last["ema_trend"]),
        "trend_gap": o["trend_gap_pct"],
        "fast_above": bool(last["ema_fast"] > last["ema_slow"]),
        "gap": o["gap_pct"], "pace": o["pace_pct"], "closing": o["closing"],
        "eta_h": o["eta_hours"], "typical_h": o["typical_hours"],
        "direction": o["direction"], "signal": o["signal"],      # what the next cross would be (with shorts)
        "cross_price": o["cross_price"], "cross_move": o["cross_move_pct"],
        "fresh": "long" if len(fresh_long) else "short" if len(fresh_short) else None,
        "fresh_time": (fresh_long.iloc[-1] if len(fresh_long) else fresh_short.iloc[-1]).timestamp()
        if len(fresh_long) or len(fresh_short) else None,
        "last_long": longs.iloc[-1].timestamp() if len(longs) else None,
        "last_short": shorts.iloc[-1].timestamp() if len(shorts) else None,
        "atr_pct": float(last["atr"] / last["close"] * 100),
        "candle_time": last["time"].timestamp(),
    }


class Scanner:
    def __init__(self, store, strategy: StrategyParams, interval: str = "4h", quote: str = "USDT",
                 spot=None, futures=None, pause: float = PAUSE):
        self.store, self.p, self.interval, self.quote = store, strategy, interval, quote
        self.spot = spot or Binance(SPOT_DATA_URL, "", "")
        self.fut = futures or BinanceFutures(FUTURES_URL, "", "")
        self.pause = pause
        self.lock = threading.Lock()
        self.progress = None                 # (done, total) while a scan runs
        self.started = 0.0

    # --- state ----------------------------------------------------------------
    def result(self) -> dict | None:
        return self.store.get("scanner")

    def status(self) -> dict:
        r = self.result() or {}
        return {"running": self.progress is not None, "progress": self.progress,
                "updated": r.get("updated"), "next": self.next_due(r.get("updated"))}

    def next_due(self, updated: float | None) -> float:
        """A scan is due a few minutes after the first candle that closed after the last scan."""
        step = candle_seconds(self.interval)
        if not updated:
            return 0.0
        return (updated // step + 1) * step + 180

    def due(self, now: float | None = None) -> bool:
        r = self.result() or {}
        return (now or time.time()) >= self.next_due(r.get("updated"))

    # --- running --------------------------------------------------------------
    def start(self, force: bool = False) -> bool:
        """Start a scan in the background. False if one runs, or a manual one ran a moment ago."""
        if self.progress is not None:
            return False
        r = self.result() or {}
        if force and r.get("updated") and time.time() - r["updated"] < MIN_GAP:
            return False
        if not self.lock.acquire(blocking=False):
            return False
        self.progress = (0, 0)
        threading.Thread(target=self._run_locked, daemon=True).start()
        return True

    def _run_locked(self):
        try:
            self.scan()
        except Exception as e:                 # keep the old result, remember why
            r = self.result() or {}
            self.store.set("scanner", r | {"error": f"{type(e).__name__}: {e}", "error_time": time.time()})
        finally:
            self.progress = None
            self.lock.release()

    def run_forever(self, sleep=time.sleep):
        sleep(20)                                # let the bot start first
        while True:
            if self.due():
                self.start()
            sleep(60)

    # --- the scan ---------------------------------------------------------------
    def universe(self) -> tuple[list[dict], list[str]]:
        """[{symbol, base, source, futures}] and warnings. Spot pairs first, then futures-only contracts."""
        warns = []
        try:
            pairs = self.spot.spot_pairs(self.quote)
        except Exception:
            if getattr(self.spot, "base", None) != SPOT_DATA_URL:
                raise
            self.spot = Binance(SPOT_FALLBACK_URL, "", "")     # market-data host blocked: use the main API
            pairs = self.spot.spot_pairs(self.quote)
        spot = {s: b for s, b in pairs.items() if b not in STABLE}
        futs = {}
        try:
            info = self.fut._info()
            for x in info["symbols"]:
                if x.get("contractType") != "PERPETUAL" or x.get("status") != "TRADING" or x.get("quoteAsset") != self.quote:
                    continue
                f = {y["filterType"]: y for y in x.get("filters", [])}
                mn = (f.get("MIN_NOTIONAL") or {}).get("notional")
                futs[base_of_contract(x["baseAsset"])] = {"symbol": x["symbol"], "min_notional": float(mn) if mn else None,
                                                         "scaled": x["baseAsset"] != base_of_contract(x["baseAsset"])}
        except Exception as e:
            warns.append(f"Futures-Liste nicht lesbar ({e}). Gezeigt werden nur Spot-Coins.")
        coins = [{"symbol": s, "base": b, "source": "spot", "futures": futs.get(b)} for s, b in spot.items()]
        have = {c["base"] for c in coins}
        coins += [{"symbol": f["symbol"], "base": b, "source": "futures", "futures": f}
                  for b, f in futs.items() if b not in have and b not in STABLE]
        return coins, warns

    def tickers(self) -> tuple[dict, dict]:
        def get(client, path):
            try:
                return {x["symbol"]: x for x in client._req("GET", path)}
            except Exception:
                return {}
        return get(self.spot, "/api/v3/ticker/24hr"), get(self.fut, "/fapi/v1/ticker/24hr")

    def scan(self):
        t0 = time.time()
        coins, warns = self.universe()
        tk_spot, tk_fut = self.tickers()
        self.progress = (0, len(coins))
        rows, failed = [], 0
        for i, c in enumerate(coins):
            client = self.spot if c["source"] == "spot" else self.fut
            df = None
            for attempt in range(2):
                try:
                    df = client.klines(c["symbol"], self.interval, CANDLES)
                    break
                except BinanceError as e:
                    if " 429 " in str(e) or " 418 " in str(e):   # too many requests: back off
                        time.sleep(60)
                        continue
                    break
                except Exception:
                    break
            self.progress = (i + 1, len(coins))
            if df is None or len(df) < 2:
                failed += 1
                continue
            tk = (tk_spot if c["source"] == "spot" else tk_fut).get(c["symbol"]) or {}
            fut_tk = tk_fut.get(c["futures"]["symbol"]) if c["futures"] else None
            rows.append({"symbol": c["symbol"], "base": c["base"], "source": c["source"],
                         "futures": c["futures"],
                         "vol": float(tk.get("quoteVolume") or 0), "fut_vol": float(fut_tk["quoteVolume"]) if fut_tk else None,
                         "ch24": float(tk["priceChangePercent"]) if tk.get("priceChangePercent") else None}
                        | coin_row(df, self.p))
            if self.pause:
                time.sleep(self.pause)
        if failed > len(coins) / 2:
            raise RuntimeError(f"{failed} von {len(coins)} Coins nicht lesbar")
        rows.sort(key=lambda r: -(r["vol"] or 0))
        self.store.set("scanner", {"updated": time.time(), "seconds": round(time.time() - t0), "interval": self.interval,
                                   "count": len(rows), "failed": failed, "warnings": warns, "coins": rows})
