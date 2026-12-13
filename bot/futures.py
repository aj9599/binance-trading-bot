"""Minimal Binance USDⓈ-M futures REST client, for long AND short trading.

Same request signing as the spot client. Differences that matter:
- one-way position mode, isolated margin, leverage set per symbol before trading
- stop-losses are STOP_MARKET "algo" orders with closePosition=true. They close
  the whole position at market once triggered, so (unlike a spot stop-limit)
  they cannot be skipped over in a fast crash.
- a closed position is detected from the position itself (positionAmt == 0),
  and the result is read from the account's trade list (exact fees and PnL).
"""
import time
from decimal import Decimal

import pandas as pd

from .exchange import Binance, BinanceError


class BinanceFutures(Binance):
    is_futures = True

    # --- plumbing -----------------------------------------------------------
    def sync_time(self):
        server = self._req("GET", "/fapi/v1/time")["serverTime"]
        self._time_offset = server - int(time.time() * 1000)

    # --- market data --------------------------------------------------------
    def klines(self, symbol, interval, limit=500, end_time=None) -> pd.DataFrame:
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if end_time:
            params["endTime"] = int(end_time)
        rows = self._req("GET", "/fapi/v1/klines", params)
        df = pd.DataFrame(rows, columns=["open_time", "open", "high", "low", "close", "volume", "close_time",
                                         "qv", "n", "tb", "tq", "i"])
        for c in ("open", "high", "low", "close", "volume"):
            df[c] = df[c].astype(float)
        df["time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
        now_ms = int(time.time() * 1000) + self._time_offset
        df = df[df["close_time"] < now_ms]           # closed candles only
        return df[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)

    def price(self, symbol) -> float:
        return float(self._req("GET", "/fapi/v1/ticker/price", {"symbol": symbol})["price"])

    def all_prices(self) -> dict:
        return {x["symbol"]: float(x["price"]) for x in self._req("GET", "/fapi/v1/ticker/price")}

    def _info(self, max_age=3600):
        cache = getattr(self, "_info_cache", None)
        if not cache or time.time() - cache[0] > max_age:
            cache = (time.time(), self._req("GET", "/fapi/v1/exchangeInfo"))
            self._info_cache = cache
        return cache[1]

    def spot_pairs(self, quote="USDT", max_age=3600) -> dict:
        """Tradable perpetual contracts for a quote asset: {symbol: base} (same shape as the spot client)."""
        return {x["symbol"]: x["baseAsset"] for x in self._info(max_age)["symbols"]
                if x.get("contractType") == "PERPETUAL" and x.get("status") == "TRADING"
                and x.get("quoteAsset") == quote}

    def filters(self, symbol) -> dict:
        if symbol not in self._filters:
            info = next(x for x in self._info()["symbols"] if x["symbol"] == symbol)
            f = {x["filterType"]: x for x in info["filters"]}
            lot = f.get("MARKET_LOT_SIZE") or f["LOT_SIZE"]
            self._filters[symbol] = {
                "base": info["baseAsset"], "quote": info["quoteAsset"],
                "step": max(Decimal(lot["stepSize"]), Decimal(f["LOT_SIZE"]["stepSize"])),
                "min_qty": max(Decimal(lot["minQty"]), Decimal(f["LOT_SIZE"]["minQty"])),
                "max_qty": Decimal(lot["maxQty"]),
                "tick": Decimal(f["PRICE_FILTER"]["tickSize"]),
                "min_notional": Decimal(f.get("MIN_NOTIONAL", {}).get("notional", "5")),
            }
        return self._filters[symbol]

    # --- account setup ------------------------------------------------------
    def prepare(self, symbol, leverage: int):
        """One-way mode, isolated margin and the configured leverage. Safe to call repeatedly."""
        if getattr(self, "_prepared", {}).get(symbol) == leverage:
            return
        if not getattr(self, "_one_way_checked", False):
            if self._req("GET", "/fapi/v1/positionSide/dual", signed=True).get("dualSidePosition"):
                try:
                    self._req("POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "false"}, signed=True)
                except BinanceError as e:
                    raise BinanceError("Futures-Konto ist im Hedge-Modus und kann nicht auf One-Way "
                                       f"umgestellt werden (offene Positionen/Orders?): {e}")
            self._one_way_checked = True
        try:
            self._req("POST", "/fapi/v1/marginType", {"symbol": symbol, "marginType": "ISOLATED"}, signed=True)
        except BinanceError as e:
            if "-4046" not in str(e):   # "No need to change margin type"
                raise
        self._req("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": leverage}, signed=True)
        self._prepared = getattr(self, "_prepared", {}) | {symbol: leverage}

    # --- account ------------------------------------------------------------
    def account(self) -> dict:
        return self._req("GET", "/fapi/v3/account", signed=True)

    def wallet(self, quote="USDT") -> dict:
        """{'equity': margin balance incl. open PnL, 'free': available for new margin, 'wallet': realised}."""
        a = self.account()
        asset = next((x for x in a.get("assets", []) if x["asset"] == quote), None)
        if asset is None:
            return {"equity": 0.0, "free": 0.0, "wallet": 0.0, "upnl": 0.0}
        return {"equity": float(asset["marginBalance"]), "free": float(asset["availableBalance"]),
                "wallet": float(asset["walletBalance"]), "upnl": float(asset["unrealizedProfit"])}

    def position(self, symbol) -> dict:
        """{'amt': signed quantity (>0 long, <0 short, 0 flat), 'entry': average entry price}."""
        rows = [r for r in self._req("GET", "/fapi/v3/positionRisk", {"symbol": symbol}, signed=True)
                if r["symbol"] == symbol]
        amt = sum(float(r["positionAmt"]) for r in rows)
        entry = next((float(r["entryPrice"]) for r in rows if float(r["positionAmt"]) != 0), 0.0)
        return {"amt": amt, "entry": entry}

    def position_amt(self, symbol) -> float:
        return self.position(symbol)["amt"]

    # --- orders -------------------------------------------------------------
    def market(self, symbol, side: str, qty: Decimal, reduce_only=False) -> dict:
        params = {"symbol": symbol, "side": side, "type": "MARKET", "quantity": f"{qty:f}",
                  "newOrderRespType": "RESULT"}
        if reduce_only:
            params["reduceOnly"] = "true"
        return self._req("POST", "/fapi/v1/order", params, signed=True)

    def order_fills(self, symbol, order_id) -> dict:
        """Average price, quantity, fees and realised PnL of one order, from the trade list."""
        for _ in range(5):   # trades can show up a moment after the order response
            rows = self._req("GET", "/fapi/v1/userTrades", {"symbol": symbol, "orderId": order_id}, signed=True)
            if rows:
                break
            time.sleep(0.5)
        return summarize_trades(rows)

    def trades_since(self, symbol, start_ms: int) -> list:
        """All own trades since start_ms. Binance allows at most 7 days per request, so walk in windows."""
        week = 7 * 24 * 3600 * 1000 - 1
        now = int(time.time() * 1000) + self._time_offset
        rows, t = [], start_ms
        while t <= now:
            rows += self._req("GET", "/fapi/v1/userTrades", {"symbol": symbol, "startTime": t,
                                                              "endTime": min(t + week, now), "limit": 1000}, signed=True)
            t += week + 1
        return rows

    def stop_market(self, symbol, side: str, stop: float) -> dict:
        """Close the whole position at market when the last price crosses `stop`.

        side is the closing side: SELL for a long, BUY for a short.
        Returns a dict with 'orderId' (the algo id) like the spot client.
        """
        r = self._req("POST", "/fapi/v1/algoOrder", {
            "algoType": "CONDITIONAL", "symbol": symbol, "side": side, "type": "STOP_MARKET",
            "triggerPrice": f"{self.round_price(symbol, stop):f}", "closePosition": "true",
            "workingType": "CONTRACT_PRICE"}, signed=True)
        return {"orderId": r["algoId"], "status": r.get("algoStatus")}

    def stop_status(self, symbol, algo_id) -> str:
        return self._req("GET", "/fapi/v1/algoOrder", {"algoId": algo_id}, signed=True).get("algoStatus", "")

    def cancel(self, symbol, order_id):
        try:
            return self._req("DELETE", "/fapi/v1/algoOrder", {"algoId": order_id}, signed=True)
        except BinanceError as e:
            if any(c in str(e) for c in ("-2011", "-2013", "not exist", "Unknown")):
                return None   # already triggered or cancelled
            raise


def summarize_trades(rows: list) -> dict:
    qty = sum(float(r["qty"]) for r in rows)
    quote = sum(float(r["quoteQty"]) for r in rows)
    return {
        "qty": qty, "quote": quote, "avg": quote / qty if qty else 0.0,
        "fee": sum(float(r["commission"]) for r in rows if r.get("commissionAsset") in ("USDT", "USDC", None)),
        "pnl": sum(float(r.get("realizedPnl", 0)) for r in rows),
    }
