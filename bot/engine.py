"""The trading loop.

Each pass: read account -> enforce risk limits -> sync stops -> act on newly
closed candles. The bot only ever touches positions it opened itself (tracked in
SQLite), so other coins in the account are left alone.
"""
import datetime as dt
import threading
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
        self.busy = threading.Lock()   # held during each step; the updater waits for it
        if self.st.get("enabled") is None:
            self.st.set("enabled", True)

    def symbols(self) -> list:
        """Coins chosen in the dashboard (saved in the database), else SYMBOLS from .env."""
        return self.st.get("symbols") or self.cfg.symbols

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
            return f"Kaufsignal, aber schon {self.cfg.risk.max_open_positions} Position(en) offen (Maximum)."
        price = self.ex.price(symbol)
        stop = initial_stop(price, df["atr"].iloc[-1], self.cfg.strategy)
        qty = self.ex.round_qty(symbol, position_size(equity, price, stop, free_quote, self.cfg.risk))
        f = self.ex.filters(symbol)
        if qty < f["min_qty"] or qty * self.ex.round_price(symbol, price) < f["min_notional"]:
            msg = (f"Kaufsignal, aber zu wenig Geld: Order wäre {float(qty) * price:.2f} "
                   f"{self.cfg.quote_asset}, Binance verlangt mind. {float(f['min_notional']):.0f}.")
            self.st.log(f"{symbol}: {msg}", "warn")
            return msg
        order = self.ex.market_buy(symbol, qty)
        avg, net_qty, quote = fill_summary(order, f["base"])
        net_qty = float(self.ex.round_qty(symbol, net_qty))
        stop = initial_stop(avg, df["atr"].iloc[-1], self.cfg.strategy)
        so = self.ex.stop_loss(symbol, self.ex.round_qty(symbol, net_qty), stop)
        self.st.save_position(dict(symbol=symbol, qty=net_qty, entry=avg, stop=stop, high=avg,
                                   cost=quote, opened_at=time.time(), stop_order_id=so["orderId"]))
        self.st.add_trade(symbol=symbol, side="BUY", qty=net_qty, price=avg, quote=quote, reason="entry")
        self.st.log(f"{symbol}: KAUF {net_qty} zu {avg:.2f}, Stop-Loss {stop:.2f}")
        return f"GEKAUFT {net_qty} zu {avg:.2f}, Stop-Loss bei {stop:.2f}."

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

    def snapshot_market(self, symbol, df, decision=None):
        last = df.iloc[-1]
        p = self.cfg.strategy
        fast_above = bool(last["ema_fast"] > last["ema_slow"])
        above_trend = bool(last["close"] > last["ema_trend"])
        pos = self.st.positions().get(symbol)
        candle_len = df["time"].iloc[-1] - df["time"].iloc[-2]
        markets = self.st.get("market") or {}
        prev = markets.get(symbol, {})
        try:
            live_price = self.ex.price(symbol)
        except Exception:
            live_price = float(last["close"])
        # most recent bullish crossover, to show how long the current trend has been running
        ups = df.index[df["cross_up"]]
        last_cross = df["time"].iloc[ups[-1]].timestamp() if len(ups) else None
        markets[symbol] = {
            "price": live_price, "close": float(last["close"]),
            "ema_fast": float(last["ema_fast"]), "ema_slow": float(last["ema_slow"]),
            "ema_trend": float(last["ema_trend"]), "atr": float(last["atr"]),
            "fast_above_slow": fast_above, "above_trend": above_trend,
            "fast_gap_pct": (last["ema_fast"] / last["ema_slow"] - 1) * 100,
            "trend_gap_pct": (last["close"] / last["ema_trend"] - 1) * 100,
            "last_cross_up": last_cross,
            "in_position": pos is not None,
            "stop": pos["stop"] if pos else None, "entry": pos["entry"] if pos else None,
            "candle_time": last["time"].timestamp(),
            "next_check": (last["time"] + 2 * candle_len).timestamp(),
            "labels": {"fast": f"EMA{p.fast}", "slow": f"EMA{p.slow}", "trend": f"EMA{p.trend}"},
            "decision": decision or prev.get("decision"),
        }
        self.st.set("market", markets)

    def explain_no_entry(self, last, can_enter) -> str:
        p = self.cfg.strategy
        gap = (last["ema_fast"] / last["ema_slow"] - 1) * 100
        if last["entry_signal"] and not can_enter:
            why = "Bot ist pausiert" if not self.st.get("enabled") else "Tageslimit erreicht"
            return f"Kaufsignal, aber kein Kauf: {why}."
        if last["close"] <= last["ema_trend"]:
            return (f"Kein Kauf: Kurs {(last['close'] / last['ema_trend'] - 1) * 100:+.1f}% unter EMA{p.trend} "
                    f"(kein Aufwärtstrend).")
        if last["ema_fast"] > last["ema_slow"]:
            return (f"Kein Kauf: Aufwärtstrend läuft schon (EMA{p.fast} {gap:+.1f}% über EMA{p.slow}). "
                    f"Der Bot wartet auf eine frische Kreuzung statt spät einzusteigen.")
        return (f"Kein Kauf: EMA{p.fast} liegt noch {abs(gap):.1f}% unter EMA{p.slow}. "
                f"Kauf, sobald sie darüber kreuzt.")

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
        selected = self.symbols()
        # also keep managing open positions of coins that were removed from the list
        for symbol in dict.fromkeys(selected + list(self.st.positions())):
            p = self.st.positions().get(symbol)
            if p:
                self.sync_stop(symbol, p)
                p = self.st.positions().get(symbol)
            df = add_indicators(self.ex.klines(symbol, self.cfg.interval, 500), self.cfg.strategy)
            candle = df["time"].iloc[-1].isoformat()
            if self.st.get(f"last_candle:{symbol}") == candle:
                self.snapshot_market(symbol, df)
                continue                      # act once per closed candle
            self.st.set(f"last_candle:{symbol}", candle)
            last = df.iloc[-1]
            if p:
                if last["cross_down"]:
                    self.close_long(symbol, "signal")
                    text, action = "VERKAUFT: Trend gedreht (EMA-Kreuzung nach unten).", "sell"
                else:
                    self.trail(symbol, p, df)
                    p = self.st.positions()[symbol]
                    text = f"Halten: Trend intakt. Stop-Loss bei {p['stop']:.2f}."
                    action = "hold"
            elif symbol not in selected:
                continue
            elif can_enter and last["entry_signal"]:
                equity, free_quote = self.equity()
                text = self.open_long(symbol, df, equity, free_quote)
                action = "buy" if text.startswith("GEKAUFT") else "skip"
            else:
                text, action = self.explain_no_entry(last, can_enter), "wait"
            decision = {"time": time.time(), "candle": last["time"].timestamp(), "action": action, "text": text}
            self.snapshot_market(symbol, df, decision)
            if action in ("wait", "hold"):
                self.st.log(f"{symbol} {self.cfg.interval}-Prüfung: {text}", "check")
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
        from .version import __version__
        self.st.log(f"Bot {__version__} gestartet im Modus {self.cfg.mode.upper()} mit {', '.join(self.symbols())} auf {self.cfg.interval}-Kerzen.")
        while True:
            try:
                with self.busy:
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
