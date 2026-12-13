"""In-memory stand-in for the Binance client, used by tests."""
import time
from decimal import Decimal

import numpy as np
import pandas as pd

from bot.exchange import Binance
from bot.exchange import BinanceError
from bot.futures import BinanceFutures, summarize_trades


class FakeBinance(Binance):
    def __init__(self, df: pd.DataFrame, usdt=10_000.0):
        self.df, self.i = df, 300
        self.bal = {"USDT": usdt}
        self.orders, self.next_id = {}, 1
        self._filters = {}
        self._time_offset = 0
        self.buys = {}                # client id -> order answer, like GET /api/v3/order
        self.fail = set()             # error paths to simulate (see market_buy / order_by_client_id)

    def sync_time(self): pass
    def filters(self, symbol):
        return {"base": symbol.replace("USDT", ""), "quote": "USDT", "step": Decimal("0.00001"),
                "min_qty": Decimal("0.00001"), "tick": Decimal("0.01"), "min_notional": Decimal("5")}
    def klines(self, symbol, interval, limit=500, end_time=None):
        stop = self.i
        if end_time:
            stop = min(stop, int((self.df["time"].iloc[:self.i] <= pd.Timestamp(end_time, unit="ms", tz="UTC")).sum()))
        return self.df.iloc[max(0, stop - limit):stop].reset_index(drop=True)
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
            if o["status"] in ("NEW", "PARTIALLY_FILLED"):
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

    def market_buy(self, symbol, qty, client_id=None):
        if "buy_refused" in self.fail:            # HTTP 4xx: nothing bought
            self.fail.discard("buy_refused")
            raise BinanceError("POST /api/v3/order -> 400 {\"code\":-2010,\"msg\":\"insufficient balance\"}")
        if "buy_lost_unfilled" in self.fail:      # timeout before Binance got the order
            self.fail.discard("buy_lost_unfilled")
            raise TimeoutError("simulated timeout")
        o = self._fill(symbol, "BUY", qty, self.price(symbol))
        oid = self.next_id; self.next_id += 1
        o["orderId"] = oid
        self.buys[client_id] = {"orderId": oid, "status": "FILLED", "executedQty": o["executedQty"],
                                "cummulativeQuoteQty": o["cummulativeQuoteQty"], "fills": o["fills"]}
        if "buy_lost" in self.fail:               # filled, but the answer never arrives
            self.fail.discard("buy_lost")
            raise TimeoutError("simulated timeout")
        return o

    def order_by_client_id(self, symbol, client_id):
        if "lookup_error" in self.fail:
            self.fail.discard("lookup_error")
            raise ConnectionError("simulated: Binance not reachable")
        o = self.buys.get(client_id)
        return None if o is None else {k: v for k, v in o.items() if k != "fills"}

    def order_trades(self, symbol, order_id):
        o = next(o for o in self.buys.values() if o["orderId"] == order_id)
        return [dict(f, qty=o["executedQty"]) for f in o["fills"]]

    def market_sell(self, symbol, qty, client_id=None):
        o = self._fill(symbol, "SELL", qty, self.price(symbol))
        oid = self.next_id; self.next_id += 1
        o["orderId"] = oid
        self.buys[client_id] = {"orderId": oid, "status": "FILLED", "executedQty": o["executedQty"],
                                "cummulativeQuoteQty": o["cummulativeQuoteQty"], "fills": o["fills"]}
        if "sell_lost" in self.fail:              # sold, but the answer never arrives
            self.fail.discard("sell_lost")
            raise TimeoutError("simulated timeout")
        return o
    def stop_loss(self, symbol, qty, stop, limit_slip=0.005):
        oid = self.next_id; self.next_id += 1
        self.orders[oid] = {"symbol": symbol, "base": symbol.replace("USDT", ""), "qty": float(qty),
                            "stop": stop, "status": "NEW"}
        return {"orderId": oid}
    def get_order(self, symbol, oid):
        o = self.orders[oid]
        return {"orderId": oid, "status": o["status"], "executedQty": str(o.get("filled", 0)),
                "cummulativeQuoteQty": str(o.get("quote", 0))}
    def cancel(self, symbol, oid):
        if self.orders[oid]["status"] in ("NEW", "PARTIALLY_FILLED"):
            self.orders[oid]["status"] = "CANCELED"

    def partial_stop_fill(self, oid, share=0.4, price=None):
        """The stop triggers but only `share` of it sells (e.g. price falls through the limit)."""
        o = self.orders[oid]
        px = price or o["stop"]
        q = o["qty"] * share
        self.bal[o["base"]] -= q
        self.bal["USDT"] += q * px * 0.999
        o["qty"] -= q                                     # the rest stays locked in the order
        o.update(status="PARTIALLY_FILLED", filled=q, quote=q * px * 0.999)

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


class FakeFutures(BinanceFutures):
    """In-memory USDⓈ-M futures account: one-way mode, 0.05% fee, closePosition stop-market orders."""
    FEE = 0.0005

    def __init__(self, df: pd.DataFrame, usdt=10_000.0):
        self.df, self.i = df, 300
        self.wallet_bal = usdt
        self.pos = {}                 # symbol -> {"amt": signed qty, "entry": price}
        self.algos, self.next_id = {}, 1
        self.fills = []               # like /fapi/v1/userTrades rows
        self.prepared = {}
        self._filters = {}
        self._time_offset = 0
        self.fail = set()             # names of calls that should raise once, to test error paths

    def sync_time(self): pass
    def filters(self, symbol):
        return {"base": symbol.replace("USDT", ""), "quote": "USDT", "step": Decimal("0.001"),
                "min_qty": Decimal("0.001"), "max_qty": Decimal("1000"), "tick": Decimal("0.1"),
                "min_notional": Decimal("100" if symbol == "BTCUSDT" else "20")}
    def klines(self, symbol, interval, limit=500, end_time=None):
        stop = self.i
        if end_time:
            stop = min(stop, int((self.df["time"].iloc[:self.i] <= pd.Timestamp(end_time, unit="ms", tz="UTC")).sum()))
        return self.df.iloc[max(0, stop - limit):stop].reset_index(drop=True)
    def price(self, symbol): return float(self.df["close"].iloc[self.i - 1])
    def all_prices(self): return {"BTCUSDT": self.price("BTCUSDT")}
    def spot_pairs(self, quote="USDT", max_age=3600): return {"BTCUSDT": "BTC", "ETHUSDT": "ETH"}
    def prepare(self, symbol, leverage): self.prepared[symbol] = leverage

    def _upnl(self):
        return sum(p["amt"] * (self.price(s) - p["entry"]) for s, p in self.pos.items())

    def account(self):
        used = sum(abs(p["amt"]) * p["entry"] / self.prepared.get(s, 1) for s, p in self.pos.items())
        mb = self.wallet_bal + self._upnl()
        return {"canTrade": True,
                "assets": [{"asset": "USDT", "walletBalance": str(self.wallet_bal), "unrealizedProfit": str(self._upnl()),
                            "marginBalance": str(mb), "availableBalance": str(max(0.0, mb - used))}],
                "positions": [{"symbol": s, "positionAmt": str(p["amt"]), "unrealizedProfit": "0"}
                              for s, p in self.pos.items()]}

    def wallet(self, quote="USDT"):
        a = self.account()["assets"][0]
        return {"equity": float(a["marginBalance"]), "free": float(a["availableBalance"]),
                "wallet": float(a["walletBalance"]), "upnl": float(a["unrealizedProfit"])}

    def position(self, symbol):
        p = self.pos.get(symbol, {})
        return {"amt": p.get("amt", 0.0), "entry": p.get("entry", 0.0)}

    def position_amt(self, symbol):
        return self.position(symbol)["amt"]

    def _maybe_fail(self, name):
        if name in self.fail:
            self.fail.discard(name)
            raise BinanceError(f"simulated failure in {name}")

    def _trade(self, symbol, side, qty, price):
        signed = qty if side == "BUY" else -qty
        p = self.pos.get(symbol, {"amt": 0.0, "entry": price})
        pnl = 0.0
        if p["amt"] and (p["amt"] > 0) != (signed > 0):          # reducing
            closed = min(abs(signed), abs(p["amt"]))
            pnl = closed * (price - p["entry"]) * (1 if p["amt"] > 0 else -1)
            p["amt"] += signed
        else:                                                      # opening / adding
            new = p["amt"] + signed
            p["entry"] = (p["entry"] * abs(p["amt"]) + price * qty) / abs(new)
            p["amt"] = new
        fee = qty * price * self.FEE
        time.sleep(0.002)   # distinct timestamps, like real trades hours apart
        self.wallet_bal += pnl - fee
        if abs(p["amt"]) < 1e-12:
            self.pos.pop(symbol, None)
        else:
            self.pos[symbol] = p
        oid = self.next_id; self.next_id += 1
        self.fills.append({"symbol": symbol, "orderId": oid, "side": side, "qty": str(qty), "price": str(price),
                           "quoteQty": str(qty * price), "commission": str(fee), "commissionAsset": "USDT",
                           "realizedPnl": str(pnl), "time": int(time.time() * 1000)})
        return oid

    def market(self, symbol, side, qty, reduce_only=False):
        q = float(qty)
        if "market_after_fill" in self.fail:    # order fills, but the answer never arrives
            self.fail.discard("market_after_fill")
            self._trade(symbol, side, q, self.price(symbol))
            raise BinanceError("simulated timeout")
        if reduce_only:
            q = min(q, abs(self.position_amt(symbol)))
        oid = self._trade(symbol, side, q, self.price(symbol))
        return {"orderId": oid, "executedQty": str(q), "avgPrice": str(self.price(symbol))}

    def order_fills(self, symbol, order_id):
        return summarize_trades([f for f in self.fills if f["orderId"] == order_id])

    def trades_since(self, symbol, start_ms):
        return [f for f in self.fills if f["symbol"] == symbol and f["time"] >= start_ms]

    def stop_market(self, symbol, side, stop):
        self._maybe_fail("stop_market")
        aid = self.next_id; self.next_id += 1
        self.algos[aid] = {"symbol": symbol, "side": side, "stop": stop, "status": "NEW"}
        return {"orderId": aid, "status": "NEW"}

    def stop_status(self, symbol, algo_id): return self.algos[algo_id]["status"]

    def cancel(self, symbol, algo_id):
        if algo_id in self.algos and self.algos[algo_id]["status"] == "NEW":
            self.algos[algo_id]["status"] = "CANCELED"

    def advance(self):
        self.i += 1
        bar = self.df.iloc[self.i - 1]
        for o in self.algos.values():
            amt = self.position_amt(o["symbol"])
            if o["status"] != "NEW" or not amt:
                continue
            if o["side"] == "SELL" and amt > 0 and bar["low"] <= o["stop"]:
                self._trade(o["symbol"], "SELL", amt, min(o["stop"], bar["open"])); o["status"] = "FINISHED"
            elif o["side"] == "BUY" and amt < 0 and bar["high"] >= o["stop"]:
                self._trade(o["symbol"], "BUY", -amt, max(o["stop"], bar["open"])); o["status"] = "FINISHED"


def downtrend_candles(n=1200, seed=2):
    """Alternating falls and rallies after a warm-up, so the bot opens both shorts and longs."""
    rng = np.random.default_rng(seed)
    legs = [0.0, 0.3, -0.3, 0.0, -0.4, -0.1, -0.6, -0.2]
    trend = np.concatenate([np.linspace(a, b, n // (len(legs) - 1)) for a, b in zip(legs, legs[1:])])
    trend = np.r_[trend, np.full(n - len(trend), legs[-1])]
    close = 30_000 * np.exp(trend + np.cumsum(rng.normal(0, 0.008, n)))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.01, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.01, n))
    t = pd.date_range("2024-01-01", periods=n, freq="4h", tz="UTC")
    return pd.DataFrame({"time": t, "open": open_, "high": high, "low": low, "close": close, "volume": 1.0})
