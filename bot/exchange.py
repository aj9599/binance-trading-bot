"""Minimal Binance Spot REST client (HMAC-SHA256 signed requests)."""
import hashlib
import hmac
import time
from decimal import ROUND_DOWN, Decimal
from urllib.parse import urlencode

import pandas as pd
import requests


class BinanceError(Exception):
    pass


class Binance:
    def __init__(self, base_url: str, key: str, secret: str):
        self.base = base_url.rstrip("/")
        self.key, self.secret = key, secret.encode()
        self.s = requests.Session()
        self.s.headers["X-MBX-APIKEY"] = key
        self._filters: dict = {}
        self._time_offset = 0

    # --- plumbing -----------------------------------------------------------
    def _req(self, method, path, params=None, signed=False):
        params = dict(params or {})
        if signed:
            params["timestamp"] = int(time.time() * 1000) + self._time_offset
            params["recvWindow"] = 5000
            q = urlencode(params)
            params["signature"] = hmac.new(self.secret, q.encode(), hashlib.sha256).hexdigest()
        r = self.s.request(method, self.base + path, params=params, timeout=15)
        if r.status_code >= 400:
            raise BinanceError(f"{method} {path} -> {r.status_code} {r.text}")
        return r.json()

    def sync_time(self):
        server = self._req("GET", "/api/v3/time")["serverTime"]
        self._time_offset = server - int(time.time() * 1000)

    # --- market data --------------------------------------------------------
    def klines(self, symbol, interval, limit=500, end_time=None) -> pd.DataFrame:
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if end_time:
            params["endTime"] = int(end_time)
        rows = self._req("GET", "/api/v3/klines", params)
        df = pd.DataFrame(rows, columns=["open_time", "open", "high", "low", "close", "volume", "close_time",
                                         "qv", "n", "tb", "tq", "i"])
        for c in ("open", "high", "low", "close", "volume"):
            df[c] = df[c].astype(float)
        df["time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
        now_ms = int(time.time() * 1000) + self._time_offset
        df = df[df["close_time"] < now_ms]           # closed candles only
        return df[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)

    def price(self, symbol) -> float:
        return float(self._req("GET", "/api/v3/ticker/price", {"symbol": symbol})["price"])

    def spot_pairs(self, quote="USDT", max_age=3600) -> dict:
        """All tradable spot pairs for a quote asset: {symbol: base}. Cached for an hour."""
        cache = getattr(self, "_pairs", None)
        if not cache or time.time() - cache[0] > max_age:
            info = self._req("GET", "/api/v3/exchangeInfo", {"permissions": "SPOT", "symbolStatus": "TRADING"})
            cache = (time.time(), {x["symbol"]: (x["baseAsset"], x["quoteAsset"]) for x in info["symbols"]})
            self._pairs = cache
        return {s: b for s, (b, q) in cache[1].items() if q == quote}

    def filters(self, symbol) -> dict:
        if symbol not in self._filters:
            info = self._req("GET", "/api/v3/exchangeInfo", {"symbol": symbol})["symbols"][0]
            f = {x["filterType"]: x for x in info["filters"]}
            self._filters[symbol] = {
                "base": info["baseAsset"], "quote": info["quoteAsset"],
                "step": Decimal(f["LOT_SIZE"]["stepSize"]),
                "min_qty": Decimal(f["LOT_SIZE"]["minQty"]),
                "tick": Decimal(f["PRICE_FILTER"]["tickSize"]),
                "min_notional": Decimal((f.get("NOTIONAL") or f.get("MIN_NOTIONAL") or {}).get("minNotional", "5")),
            }
        return self._filters[symbol]

    def round_qty(self, symbol, qty) -> Decimal:
        step = self.filters(symbol)["step"]
        return (Decimal(str(qty)) / step).to_integral_value(ROUND_DOWN) * step

    def round_price(self, symbol, price) -> Decimal:
        tick = self.filters(symbol)["tick"]
        return (Decimal(str(price)) / tick).to_integral_value(ROUND_DOWN) * tick

    # --- account & orders ---------------------------------------------------
    def account(self) -> dict:
        return self._req("GET", "/api/v3/account", {"omitZeroBalances": "true"}, signed=True)

    def all_prices(self) -> dict:
        return {x["symbol"]: float(x["price"]) for x in self._req("GET", "/api/v3/ticker/price")}

    def balances(self) -> dict:
        acct = self.account()
        return {b["asset"]: float(b["free"]) + float(b["locked"]) for b in acct["balances"]} | \
               {"_free_" + b["asset"]: float(b["free"]) for b in acct["balances"]}

    def market_buy(self, symbol, qty: Decimal, client_id: str | None = None):
        """client_id lets the bot look the order up if the answer gets lost (timeout)."""
        params = {"symbol": symbol, "side": "BUY", "type": "MARKET", "quantity": f"{qty:f}",
                  "newOrderRespType": "FULL"}
        if client_id:
            params["newClientOrderId"] = client_id
        return self._req("POST", "/api/v3/order", params, signed=True)

    def order_by_client_id(self, symbol, client_id) -> dict | None:
        """The order with this client id, or None if Binance does not know it (-2013)."""
        try:
            return self._req("GET", "/api/v3/order", {"symbol": symbol, "origClientOrderId": client_id}, signed=True)
        except BinanceError as e:
            if "-2013" in str(e):
                return None
            raise

    def order_trades(self, symbol, order_id) -> list:
        """The account's trades of one order (with the exact fees)."""
        return self._req("GET", "/api/v3/myTrades", {"symbol": symbol, "orderId": order_id}, signed=True)

    def market_sell(self, symbol, qty: Decimal, client_id: str | None = None):
        params = {"symbol": symbol, "side": "SELL", "type": "MARKET", "quantity": f"{qty:f}",
                  "newOrderRespType": "FULL"}
        if client_id:
            params["newClientOrderId"] = client_id
        return self._req("POST", "/api/v3/order", params, signed=True)

    def stop_loss(self, symbol, qty: Decimal, stop: float, limit_slip=0.005):
        """Exchange-side stop so the position is protected even if the bot is offline."""
        stop_p = self.round_price(symbol, stop)
        limit_p = self.round_price(symbol, stop * (1 - limit_slip))
        return self._req("POST", "/api/v3/order", {
            "symbol": symbol, "side": "SELL", "type": "STOP_LOSS_LIMIT", "timeInForce": "GTC",
            "quantity": f"{qty:f}", "stopPrice": f"{stop_p:f}", "price": f"{limit_p:f}"}, signed=True)

    def get_order(self, symbol, order_id):
        return self._req("GET", "/api/v3/order", {"symbol": symbol, "orderId": order_id}, signed=True)

    def cancel(self, symbol, order_id):
        try:
            return self._req("DELETE", "/api/v3/order", {"symbol": symbol, "orderId": order_id}, signed=True)
        except BinanceError as e:
            if "-2011" in str(e):   # unknown order: already filled or cancelled
                return None
            raise


def fill_summary(order: dict, base_asset: str) -> tuple[float, float, float]:
    """(average price, net base quantity after base-asset fees, quote amount)."""
    executed = float(order["executedQty"])
    quote = float(order["cummulativeQuoteQty"])
    fee_base = sum(float(f["commission"]) for f in order.get("fills", []) if f["commissionAsset"] == base_asset)
    avg = quote / executed if executed else 0.0
    return avg, executed - fee_base, quote
