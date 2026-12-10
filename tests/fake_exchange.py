"""In-memory stand-in for the Binance client, used by tests."""
from decimal import Decimal

import numpy as np
import pandas as pd

from bot.exchange import Binance


class FakeBinance(Binance):
    def __init__(self, df: pd.DataFrame, usdt=10_000.0):
        self.df, self.i = df, 300
        self.bal = {"USDT": usdt}
        self.orders, self.next_id = {}, 1
        self._filters = {}

    def sync_time(self): pass
    def filters(self, symbol):
        return {"base": symbol.replace("USDT", ""), "quote": "USDT", "step": Decimal("0.00001"),
                "min_qty": Decimal("0.00001"), "tick": Decimal("0.01"), "min_notional": Decimal("5")}
    def klines(self, symbol, interval, limit=500):
        return self.df.iloc[max(0, self.i - limit):self.i].reset_index(drop=True)
    def price(self, symbol): return float(self.df["close"].iloc[self.i - 1])
    def account(self):
        b = self.balances()
        return {"canTrade": True, "permissions": ["SPOT"],
                "balances": [{"asset": k, "free": str(b["_free_" + k]), "locked": str(v - b["_free_" + k])}
                             for k, v in self.bal.items()]}

    def spot_pairs(self, quote="USDT", max_age=3600):
        return {"BTCUSDT": "BTC", "ETHUSDT": "ETH", "SHIBUSDT": "SHIB"}

    def all_prices(self):
        return {"BTCUSDT": self.price("BTCUSDT")}

    def balances(self):
        locked = {}
        for o in self.orders.values():
            if o["status"] == "NEW":
                locked[o["base"]] = locked.get(o["base"], 0) + o["qty"]
        out = dict(self.bal)
        out.update({"_free_" + k: v - locked.get(k, 0) for k, v in self.bal.items()})
        return out

    def _fill(self, symbol, side, qty, price):
        base = symbol.replace("USDT", "")
        q = float(qty)
        if side == "BUY":
            self.bal["USDT"] -= q * price
            self.bal[base] = self.bal.get(base, 0) + q * 0.999   # 0.1% fee taken in base
            fills = [{"commission": str(q * 0.001), "commissionAsset": base}]
        else:
            self.bal[base] -= q
            self.bal["USDT"] += q * price * 0.999
            fills = [{"commission": str(q * price * 0.001), "commissionAsset": "USDT"}]
        quote = q * price if side == "BUY" else q * price * 0.999
        return {"executedQty": str(q), "cummulativeQuoteQty": str(quote), "fills": fills, "status": "FILLED"}

    def market_buy(self, symbol, qty): return self._fill(symbol, "BUY", qty, self.price(symbol))
    def market_sell(self, symbol, qty): return self._fill(symbol, "SELL", qty, self.price(symbol))
    def stop_loss(self, symbol, qty, stop, limit_slip=0.005):
        oid = self.next_id; self.next_id += 1
        self.orders[oid] = {"symbol": symbol, "base": symbol.replace("USDT", ""), "qty": float(qty),
                            "stop": stop, "status": "NEW"}
        return {"orderId": oid}
    def get_order(self, symbol, oid):
        o = self.orders[oid]
        return {"status": o["status"], "executedQty": str(o.get("filled", 0)),
                "cummulativeQuoteQty": str(o.get("quote", 0))}
    def cancel(self, symbol, oid):
        if self.orders[oid]["status"] == "NEW":
            self.orders[oid]["status"] = "CANCELED"

    def advance(self):
        """Move one candle forward and trigger stops hit by that candle."""
        self.i += 1
        bar = self.df.iloc[self.i - 1]
        for o in self.orders.values():
            if o["status"] == "NEW" and bar["low"] <= o["stop"]:
                fill = min(o["stop"], bar["open"])
                self.bal[o["base"]] -= o["qty"]
                self.bal["USDT"] += o["qty"] * fill * 0.999
                o.update(status="FILLED", filled=o["qty"], quote=o["qty"] * fill * 0.999)


def synthetic_candles(n=900, seed=1):
    rng = np.random.default_rng(seed)
    trend = np.concatenate([np.linspace(0, 0.6, n // 3), np.linspace(0.6, 0.1, n // 3), np.linspace(0.1, 0.8, n - 2 * (n // 3))])
    close = 30_000 * np.exp(trend + np.cumsum(rng.normal(0, 0.008, n)))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.01, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.01, n))
    t = pd.date_range("2024-01-01", periods=n, freq="4h", tz="UTC")
    return pd.DataFrame({"time": t, "open": open_, "high": high, "low": low, "close": close, "volume": 1.0})
