"""The trading loop.

Each pass: read account -> enforce risk limits -> sync stops -> act on newly
closed candles. The bot only ever touches positions it opened itself (tracked in
SQLite), so other coins in the account are left alone.
"""
import datetime as dt
import time
import traceback

from .config import Settings
from .exchange import Binance, BinanceError, fill_summary
from .risk import daily_loss_hit, drawdown_hit, position_size
from .store import Store
from .strategy import add_indicators, initial_stop, trailed_stop


class Engine:
    def __init__(self, cfg: Settings, store: Store, ex: Binance):
        self.cfg, self.st, self.ex = cfg, store, ex
        if self.st.get("enabled") is None:
            self.st.set("enabled", True)

    # --- account ------------------------------------------------------------
    def equity(self) -> tuple[float, float]:
        """(equity the bot manages, free quote available to the bot)."""
        bal = self.ex.balances()
        free_quote = bal.get("_free_" + self.cfg.quote_asset, 0.0)
        pos_value = sum(p["qty"] * self.ex.price(s) for s, p in self.st.positions().items())
        if self.cfg.max_capital > 0:
            free_quote = min(free_quote, max(0.0, self.cfg.max_capital - sum(
                p["cost"] for p in self.st.positions().values())))
        return free_quote + pos_value, free_quote

    # --- risk gate ----------------------------------------------------------
    def risk_gate(self, equity: float) -> bool:
        """Returns True if new entries are allowed."""
        today = dt.datetime.now(dt.timezone.utc).date().isoformat()
        if self.st.get("day") != today:
            self.st.set("day", today)
            self.st.set("day_start_equity", equity)
            if self.st.get("paused_reason") == "daily_loss":
                self.st.set("paused_reason", None)
                self.st.log("Neuer Tag: Tageslimit-Pause aufgehoben.")
        peak = max(self.st.get("peak_equity", equity), equity)
        self.st.set("peak_equity", peak)
        if daily_loss_hit(self.st.get("day_start_equity", equity), equity, self.cfg.risk) \
                and self.st.get("paused_reason") is None:
            self.st.set("paused_reason", "daily_loss")
            self.st.log("Tageslimit erreicht: keine neuen Trades bis zum Tageswechsel (Mitternacht UTC).", "warn")
        if drawdown_hit(peak, equity, self.cfg.risk) and self.st.get("enabled"):
            self.st.set("enabled", False)
            self.st.log("Maximaler Verlust vom Höchststand erreicht: Bot pausiert. Stop-Loss-Orders bleiben aktiv. Manuell wieder starten.", "error")
        return bool(self.st.get("enabled")) and self.st.get("paused_reason") is None

    # --- orders -------------------------------------------------------------
    def open_long(self, symbol, df, equity, free_quote):
        if len(self.st.positions()) >= self.cfg.risk.max_open_positions:
            return
        price = self.ex.price(symbol)
        stop = initial_stop(price, df["atr"].iloc[-1], self.cfg.strategy)
        qty = self.ex.round_qty(symbol, position_size(equity, price, stop, free_quote, self.cfg.risk))
        f = self.ex.filters(symbol)
        if qty < f["min_qty"] or qty * self.ex.round_price(symbol, price) < f["min_notional"]:
            self.st.log(f"{symbol}: Kaufsignal übersprungen, Menge {qty} unter dem Binance-Minimum.")
            return
        order = self.ex.market_buy(symbol, qty)
        avg, net_qty, quote = fill_summary(order, f["base"])
        net_qty = float(self.ex.round_qty(symbol, net_qty))
        stop = initial_stop(avg, df["atr"].iloc[-1], self.cfg.strategy)
        so = self.ex.stop_loss(symbol, self.ex.round_qty(symbol, net_qty), stop)
        self.st.save_position(dict(symbol=symbol, qty=net_qty, entry=avg, stop=stop, high=avg,
                                   cost=quote, opened_at=time.time(), stop_order_id=so["orderId"]))
        self.st.add_trade(symbol=symbol, side="BUY", qty=net_qty, price=avg, quote=quote, reason="entry")
        self.st.log(f"{symbol}: KAUF {net_qty} zu {avg:.2f}, Stop-Loss {stop:.2f}")

    def close_long(self, symbol, reason):
        p = self.st.positions()[symbol]
        if p["stop_order_id"]:
            self.ex.cancel(symbol, p["stop_order_id"])
        f = self.ex.filters(symbol)
        free = self.ex.balances().get("_free_" + f["base"], 0.0)
        qty = self.ex.round_qty(symbol, min(p["qty"], free))
        if qty <= 0:
            self.st.log(f"{symbol}: nichts zu verkaufen, Position aus der Liste entfernt.", "warn")
            self.st.drop_position(symbol)
            return
        order = self.ex.market_sell(symbol, qty)
        avg, _, quote = fill_summary(order, f["base"])
        self._record_exit(symbol, p, float(qty), avg, quote, reason)

    def _record_exit(self, symbol, p, qty, price, quote, reason):
        pnl = quote - p["cost"] * (qty / p["qty"] if p["qty"] else 1)
        self.st.add_trade(symbol=symbol, side="SELL", qty=qty, price=price, quote=quote, pnl=pnl, reason=reason)
        self.st.drop_position(symbol)
        self.st.log(f"{symbol}: VERKAUF {qty} zu {price:.2f} ({reason}), Gewinn {pnl:+.2f} {self.cfg.quote_asset}")

    def sync_stop(self, symbol, p):
        """Detect a filled exchange stop; otherwise keep the stop order alive."""
        if not p["stop_order_id"]:
            return
        o = self.ex.get_order(symbol, p["stop_order_id"])
        if o["status"] == "FILLED":
            qty, quote = float(o["executedQty"]), float(o["cummulativeQuoteQty"])
            self._record_exit(symbol, p, qty, quote / qty, quote, "stop")
        elif o["status"] in ("CANCELED", "EXPIRED", "REJECTED"):
            so = self.ex.stop_loss(symbol, self.ex.round_qty(symbol, p["qty"]), p["stop"])
            p["stop_order_id"] = so["orderId"]
            self.st.save_position(p)
            self.st.log(f"{symbol}: Stop-Loss-Order war {o['status']}, neu gesetzt.", "warn")

    def trail(self, symbol, p, df):
        last = df.iloc[-1]
        p["high"] = max(p["high"], last["close"])
        new_stop = trailed_stop(p["stop"], p["high"], last["atr"], self.cfg.strategy)
        if new_stop > p["stop"] * 1.002:   # avoid churning tiny moves
            self.ex.cancel(symbol, p["stop_order_id"])
            so = self.ex.stop_loss(symbol, self.ex.round_qty(symbol, p["qty"]), new_stop)
            self.st.log(f"{symbol}: Stop-Loss nachgezogen {p['stop']:.2f} → {new_stop:.2f}")
            p["stop"], p["stop_order_id"] = new_stop, so["orderId"]
        self.st.save_position(p)

    # --- kill switch --------------------------------------------------------
    def kill(self):
        self.st.set("enabled", False)
        self.st.log("NOTSTOPP: Bot pausiert, alle Bot-Positionen werden verkauft.", "error")
        for s in list(self.st.positions()):
            try:
                self.close_long(s, "kill")
            except Exception as e:  # keep going for the other symbols
                self.st.log(f"{s}: Verkauf beim Notstopp fehlgeschlagen: {e}", "error")

    # --- dashboard snapshots --------------------------------------------------
    def snapshot_account(self, every=60):
        """Balances of the whole Spot wallet (not only what the bot uses), for the dashboard."""
        last = self.st.get("account") or {}
        if time.time() - last.get("updated", 0) < every:
            return
        t0 = time.time()
        acct = self.ex.account()
        latency = (time.time() - t0) * 1000
        prices = self.ex.all_prices()
        q = self.cfg.quote_asset
        rows = []
        for b in acct.get("balances", []):
            free, locked = float(b["free"]), float(b["locked"])
            if free + locked <= 0:
                continue
            a = b["asset"]
            px = 1.0 if a == q else prices.get(a + q)
            rows.append({"asset": a, "free": free, "locked": locked,
                         "value": (free + locked) * px if px is not None else None})
        rows.sort(key=lambda r: -(r["value"] or 0))
        self.st.set("account", {
            "updated": time.time(), "latency_ms": round(latency),
            "can_trade": acct.get("canTrade"), "permissions": acct.get("permissions", []),
            "balances": rows, "total_value": sum(r["value"] or 0 for r in rows),
            "free_quote": next((r["free"] for r in rows if r["asset"] == q), 0.0),
        })

    def snapshot_market(self, symbol, df):
        last = df.iloc[-1]
        p = self.cfg.strategy
        fast_above = bool(last["ema_fast"] > last["ema_slow"])
        above_trend = bool(last["close"] > last["ema_trend"])
        in_pos = symbol in self.st.positions()
        if in_pos:
            status = "In position: holding until stop or bearish crossover"
        elif fast_above and above_trend:
            status = "Uptrend already running: waiting for the next fresh crossover (no late entries)"
        elif above_trend:
            status = f"Above EMA{p.trend}: waiting for EMA{p.fast} to cross above EMA{p.slow}"
        else:
            status = f"Below EMA{p.trend} (no uptrend): bot stays out"
        candle_len = df["time"].iloc[-1] - df["time"].iloc[-2]
        markets = self.st.get("market") or {}
        markets[symbol] = {
            "price": float(last["close"]), "ema_fast": float(last["ema_fast"]),
            "ema_slow": float(last["ema_slow"]), "ema_trend": float(last["ema_trend"]),
            "atr": float(last["atr"]), "fast_above_slow": fast_above, "above_trend": above_trend,
            "status": status, "in_position": in_pos,
            "candle_time": last["time"].timestamp(),
            "next_check": (last["time"] + 2 * candle_len).timestamp(),
            "labels": {"fast": f"EMA{p.fast}", "slow": f"EMA{p.slow}", "trend": f"EMA{p.trend}"},
        }
        self.st.set("market", markets)

    # --- main loop ----------------------------------------------------------
    def step(self):
        if self.st.get("kill_requested"):
            self.st.set("kill_requested", False)
            self.kill()
        self.snapshot_account()
        equity, free_quote = self.equity()
        self.st.add_equity(equity)
        self.st.set("last_equity", equity)
        can_enter = self.risk_gate(equity)
        for symbol in self.cfg.symbols:
            p = self.st.positions().get(symbol)
            if p:
                self.sync_stop(symbol, p)
                p = self.st.positions().get(symbol)
            df = add_indicators(self.ex.klines(symbol, self.cfg.interval, 500), self.cfg.strategy)
            self.snapshot_market(symbol, df)
            candle = df["time"].iloc[-1].isoformat()
            if self.st.get(f"last_candle:{symbol}") == candle:
                continue                      # act once per closed candle
            self.st.set(f"last_candle:{symbol}", candle)
            last = df.iloc[-1]
            if p:
                if last["cross_down"]:
                    self.close_long(symbol, "signal")
                else:
                    self.trail(symbol, p, df)
            elif can_enter and last["entry_signal"]:
                equity, free_quote = self.equity()
                self.open_long(symbol, df, equity, free_quote)
        self.st.set("heartbeat", time.time())
        self.st.set("connection", {"ok": True, "last_ok": time.time(), "error": None})

    def _conn_error(self, msg):
        c = self.st.get("connection") or {}
        self.st.set("connection", {"ok": False, "last_ok": c.get("last_ok"), "error": msg[:300]})

    def run_forever(self):
        while True:   # e.g. NAS booted before the network is up: keep retrying, don't die
            try:
                self.ex.sync_time()
                break
            except Exception as e:
                self._conn_error(f"Cannot reach Binance: {type(e).__name__}")
                self.st.log(f"Binance noch nicht erreichbar ({type(e).__name__}), neuer Versuch in 60 s.", "warn")
                time.sleep(60)
        self.st.log(f"Bot gestartet im Modus {self.cfg.mode.upper()} mit {', '.join(self.cfg.symbols)} auf {self.cfg.interval}-Kerzen.")
        while True:
            try:
                self.step()
            except BinanceError as e:
                self.st.log(f"Binance-Fehler: {e}", "error")
                self._conn_error(str(e))
                if "-1021" in str(e):
                    self.ex.sync_time()
            except Exception as e:
                self.st.log("Unerwarteter Fehler: " + traceback.format_exc(limit=3), "error")
                self._conn_error(f"{type(e).__name__}: {e}")
            time.sleep(self.cfg.loop_seconds)
