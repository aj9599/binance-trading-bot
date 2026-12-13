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
from .futures import summarize_trades
from .risk import daily_loss_hit, drawdown_hit, position_size
from . import outlook, settings
from .store import Store
from .strategy import add_indicators, initial_stop, trailed_stop

CRASH_GAP = 0.01   # spot: market-sell if price is this far below a stop that did not fill
FUTURES_FEE = 0.0005   # taker fee estimate, only used until the exact fee is known
LIVE_STOP = ("NEW", "TRIGGERING")   # futures algo stop states that still protect the position


class Engine:
    def __init__(self, cfg: Settings, store: Store, ex: Binance):
        """One engine per area: cfg.market says whether it trades spot or futures."""
        self.cfg, self.st, self.ex = cfg, store, ex
        settings.apply(cfg, store)
        self._synced = False
        self._last_err, self._last_err_at = None, 0.0
        self.busy = threading.Lock()   # held during each step; the updater waits for it
        if self.st.get("enabled") is None:
            self.st.set("enabled", True)

    def symbols(self) -> list:
        """Coins chosen in the dashboard (saved in the database), else SYMBOLS from .env."""
        s = self.st.get("symbols")
        return self.cfg.symbols if s is None else s

    def active(self) -> bool:
        """Area switched on in the dashboard. Off = no new trades; open positions are still managed."""
        a = self.st.get("active")
        return True if a is None else bool(a)

    # --- account ------------------------------------------------------------
    def reserved(self) -> float:
        """Profit set aside (Gewinn beiseitelegen): stays in the wallet, never traded again."""
        return max(0.0, self.st.get("reserved") or 0.0)

    def pot_extra(self) -> float:
        """Kept profits minus losses since the capital was set. Belongs to one capital value only:
        if the capital changed (dashboard, .env, also while the bot was off) it starts at 0 again."""
        if self.st.get("pot_base") != self.cfg.max_capital:
            return 0.0
        return self.st.get("pot_extra") or 0.0

    def pot(self) -> float | None:
        """With a fixed capital: the capital plus kept profits minus losses since it was set. None = whole wallet."""
        if self.cfg.max_capital <= 0:
            return None
        return max(0.0, self.cfg.max_capital + self.pot_extra())

    def equity(self) -> tuple[float, float]:
        """(equity the bot manages, free quote available to the bot). Money set aside is left out."""
        res, pot = self.reserved(), self.pot()
        if self.cfg.futures:
            w = self.ex.wallet(self.cfg.quote_asset)
            equity, free_quote = max(0.0, w["equity"] - res), max(0.0, w["free"] - res)
            if pot is not None:
                margin = sum(p["qty"] * p["entry"] for p in self.st.positions().values()) / self.cfg.leverage
                free_quote = min(free_quote, max(0.0, pot - margin))
                equity = min(equity, pot + w["upnl"])
            return equity, free_quote
        bal = self.ex.balances()
        free_quote = max(0.0, bal.get("_free_" + self.cfg.quote_asset, 0.0) - res)
        pos_value = sum(p["qty"] * self.ex.price(s) for s, p in self.st.positions().items())
        if pot is not None:
            free_quote = min(free_quote, max(0.0, pot - sum(
                p["cost"] for p in self.st.positions().values())))
        return free_quote + pos_value, free_quote

    def book_result(self, pnl: float) -> float:
        """After a closed trade: set the chosen share of a profit aside, the rest stays in the pot.

        A loss always comes out of the pot in full. Returns the amount set aside."""
        out = max(0.0, pnl) * self.cfg.profit_out_pct
        if self.cfg.max_capital > 0:
            self.st.set("pot_extra", self.pot_extra() + pnl - out)
            self.st.set("pot_base", self.cfg.max_capital)
        if out > 0:
            self.st.set("reserved", self.reserved() + out)
            # money set aside is not a loss: move the daily and drawdown baselines down with it
            for key in ("peak_equity", "day_start_equity"):
                v = self.st.get(key)
                if v:
                    self.st.set(key, max(0.0, v - out))
            self.st.log(f"Gewinn {pnl:.2f} {self.cfg.quote_asset}: {out:.2f} beiseitegelegt "
                        f"({self.cfg.profit_out_pct * 100:g} %), {pnl - out:.2f} bleiben zum Weiterhandeln.")
        return out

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
        peak = max(self.st.get("peak_equity") or equity, equity)
        self.st.set("peak_equity", peak)
        if daily_loss_hit(self.st.get("day_start_equity") or equity, equity, self.cfg.risk) \
                and self.st.get("paused_reason") is None:
            self.st.set("paused_reason", "daily_loss")
            self.st.log("Tageslimit erreicht: keine neuen Trades bis zum Tageswechsel (Mitternacht UTC).", "warn")
        if drawdown_hit(peak, equity, self.cfg.risk) and self.st.get("enabled"):
            self.st.set("enabled", False)
            self.st.log("Maximaler Verlust vom Höchststand erreicht: Bot pausiert. Stop-Loss-Orders bleiben aktiv. Manuell wieder starten.", "error")
        return bool(self.st.get("enabled")) and self.st.get("paused_reason") is None

    def signal_side(self, last):
        """'long', 'short' or None for a closed candle."""
        if last["entry_signal"]:
            return "long"
        if self.cfg.shorts and last["short_signal"]:
            return "short"
        return None

    # --- orders -------------------------------------------------------------
    def _place_stop(self, symbol, side, qty, stop):
        if self.cfg.futures:
            return self.ex.stop_market(symbol, "SELL" if side == "long" else "BUY", stop)
        return self.ex.stop_loss(symbol, self.ex.round_qty(symbol, qty), stop)

    def _protect(self, symbol, p, stop) -> bool:
        """Place the stop for position p. If Binance refuses it (e.g. price is already past it),
        close the position at market: a position without a stop is never kept."""
        try:
            p["stop_order_id"] = self._place_stop(symbol, p.get("side") or "long", p["qty"], stop)["orderId"]
            p["stop"] = stop
            self.st.save_position(p)
            return True
        except Exception as e:
            self.st.log(f"{symbol}: Stop-Loss konnte nicht gesetzt werden ({e}). Position wird sofort geschlossen.", "error")
            self.st.save_position(p)
            self.close_position(symbol, "no_stop")
            return False

    def open_position(self, symbol, side, df, equity, free_quote):
        word = "Kaufsignal" if side == "long" else "Short-Signal"
        if len(self.st.positions()) >= self.cfg.risk.max_open_positions:
            return f"{word}, aber schon {self.cfg.risk.max_open_positions} Position(en) offen (Maximum)."
        atr_now = df["atr"].iloc[-1]
        price = self.ex.price(symbol)
        stop = initial_stop(price, atr_now, self.cfg.strategy, side)
        lev = self.cfg.leverage if self.cfg.futures else 1
        qty = self.ex.round_qty(symbol, position_size(equity, price, stop, free_quote, self.cfg.risk, side, lev))
        f = self.ex.filters(symbol)
        if qty < f["min_qty"] or qty * self.ex.round_price(symbol, price) < f["min_notional"]:
            msg = (f"{word}, aber zu wenig Geld: Order wäre {float(qty) * price:.2f} "
                   f"{self.cfg.quote_asset}, Binance verlangt mind. {float(f['min_notional']):.0f}.")
            self.st.log(f"{symbol}: {msg}", "warn")
            return msg
        if self.cfg.futures:
            self.ex.prepare(symbol, lev)
            o, net_qty, avg = None, 0.0, 0.0
            try:
                o = self.ex.market(symbol, "BUY" if side == "long" else "SELL", qty)
                net_qty, avg = float(o.get("executedQty") or 0), float(o.get("avgPrice") or 0)
            except Exception as e:
                # e.g. a timeout: the order may still have filled. Never leave such a position untracked.
                self.st.log(f"{symbol}: Antwort auf die Einstiegs-Order fehlt ({e}). Prüfe die Position bei Binance.", "warn")
            if not net_qty or not avg:
                pos = self.ex.position(symbol)
                if not pos["amt"]:
                    return f"{word}, aber die Order wurde nicht ausgeführt."
                net_qty, avg = abs(pos["amt"]), pos["entry"] or price
            cost = net_qty * avg * (1 + FUTURES_FEE)     # provisional, exact fees below
        else:
            order = self.ex.market_buy(symbol, qty)
            avg, net_qty, cost = fill_summary(order, f["base"])
            net_qty = float(self.ex.round_qty(symbol, net_qty))
        p = dict(symbol=symbol, side=side, qty=net_qty, entry=avg, stop=initial_stop(avg, atr_now, self.cfg.strategy, side),
                 high=avg, cost=cost, opened_at=time.time(), stop_order_id=None)
        self.st.save_position(p)                         # saved before anything else can fail
        if self.cfg.futures and o is not None:
            try:
                fill = self.ex.order_fills(symbol, o["orderId"])
                if fill["qty"]:
                    p["qty"], p["entry"] = fill["qty"], fill["avg"]
                    p["cost"] = fill["qty"] * fill["avg"] + fill["fee"]
                    p["stop"] = initial_stop(fill["avg"], atr_now, self.cfg.strategy, side)
                    p["high"] = fill["avg"]
                    self.st.save_position(p)
            except Exception as e:
                self.st.log(f"{symbol}: Gebühren der Einstiegs-Order nicht lesbar ({e}), Schätzung verwendet.", "warn")
        net_qty, avg, stop, cost = p["qty"], p["entry"], p["stop"], p["cost"]
        self.st.add_trade(symbol=symbol, side="BUY" if side == "long" else "SELL", qty=net_qty, price=avg,
                          quote=cost, reason="entry" if side == "long" else "short")
        if not self._protect(symbol, p, stop):
            return "Eingestiegen, aber Stop-Loss abgelehnt: sofort wieder geschlossen."
        self.st.save_position(p)
        verb = "KAUF" if side == "long" else "SHORT"
        self.st.log(f"{symbol}: {verb} {net_qty} zu {avg:.2f}, Stop-Loss {stop:.2f}")
        return (f"GEKAUFT {net_qty} zu {avg:.2f}" if side == "long" else
                f"SHORT eröffnet: {net_qty} zu {avg:.2f}") + f", Stop-Loss bei {stop:.2f}."

    def close_position(self, symbol, reason):
        p = self.st.positions()[symbol]
        if p["stop_order_id"]:
            self.ex.cancel(symbol, p["stop_order_id"])
        if self.cfg.futures:
            amt = self.ex.position_amt(symbol)
            if amt == 0:
                self._futures_closed(symbol, p, "stop")
                return
            close_side = "SELL" if amt > 0 else "BUY"
            qty = self.ex.round_qty(symbol, abs(amt))
            o = self.ex.market(symbol, close_side, qty, reduce_only=True)
            fill = self.ex.order_fills(symbol, o["orderId"])
            entry_fee = max(0.0, p["cost"] - p["qty"] * p["entry"])
            pnl = fill["pnl"] - fill["fee"] - entry_fee * min(1.0, fill["qty"] / p["qty"] if p["qty"] else 1)
            self._record_exit(symbol, p, fill["qty"] or float(qty), fill["avg"] or float(o["avgPrice"]),
                              fill["quote"], reason, pnl)
            return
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

    # kept for older callers
    def close_long(self, symbol, reason):
        self.close_position(symbol, reason)

    def _record_exit(self, symbol, p, qty, price, quote, reason, pnl=None):
        side = p.get("side") or "long"
        if pnl is None:
            pnl = quote - p["cost"] * (qty / p["qty"] if p["qty"] else 1)
        self.st.add_trade(symbol=symbol, side="SELL" if side == "long" else "BUY", qty=qty, price=price,
                          quote=quote, pnl=pnl, reason=reason)
        self.st.drop_position(symbol)
        what = "VERKAUF" if side == "long" else "SHORT geschlossen:"
        self.st.log(f"{symbol}: {what} {qty} zu {price:.2f} ({reason}), Gewinn {pnl:+.2f} {self.cfg.quote_asset}")
        self.book_result(pnl)

    def _futures_closed(self, symbol, p, reason):
        """The position is already flat on Binance (stop triggered, liquidated or closed by hand)."""
        side = p.get("side") or "long"
        # opened_at is stamped after the entry filled, so earlier trades (e.g. the other side of a flip) are excluded
        rows = self.ex.trades_since(symbol, int(p["opened_at"] * 1000) + getattr(self.ex, "_time_offset", 0))
        closing = [r for r in rows if r["side"] == ("SELL" if side == "long" else "BUY")]
        fill = summarize_trades(closing)
        entry_fee = max(0.0, p["cost"] - p["qty"] * p["entry"])
        if fill["qty"]:
            self._record_exit(symbol, p, fill["qty"], fill["avg"], fill["quote"], reason,
                              fill["pnl"] - fill["fee"] - entry_fee)
        else:
            self.st.log(f"{symbol}: Position ist bei Binance nicht mehr offen, Ausstieg nicht gefunden. "
                        "Aus der Liste entfernt.", "warn")
            self.st.drop_position(symbol)
        if p["stop_order_id"]:
            self.ex.cancel(symbol, p["stop_order_id"])

    def sync_stop(self, symbol, p):
        """Detect a filled exchange stop; otherwise keep the stop order alive."""
        if self.cfg.futures:
            if self.ex.position_amt(symbol) == 0:
                self._futures_closed(symbol, p, "stop")
                return
            try:
                status = self.ex.stop_status(symbol, p["stop_order_id"]) if p["stop_order_id"] else "MISSING"
            except BinanceError as e:
                status = f"unbekannt ({str(e)[:80]})"
            if status not in LIVE_STOP:
                if p["stop_order_id"]:
                    self.ex.cancel(symbol, p["stop_order_id"])
                self.st.log(f"{symbol}: Stop-Loss-Order ist {status}, wird neu gesetzt.", "warn")
                self._protect(symbol, p, p["stop"])
            return
        if not p["stop_order_id"]:   # e.g. a restart between cancelling and re-placing a stop
            self.st.log(f"{symbol}: Stop-Loss-Order fehlte, wird neu gesetzt.", "warn")
            self._protect(symbol, p, p["stop"])
            return
        o = self.ex.get_order(symbol, p["stop_order_id"])
        if o["status"] == "FILLED":
            qty, quote = float(o["executedQty"]), float(o["cummulativeQuoteQty"])
            self._record_exit(symbol, p, qty, quote / qty, quote, "stop")
        elif o["status"] in ("CANCELED", "EXPIRED", "REJECTED"):
            self.st.log(f"{symbol}: Stop-Loss-Order war {o['status']}, wird neu gesetzt.", "warn")
            self._protect(symbol, p, p["stop"])
        elif o["status"] == "NEW" and self.ex.price(symbol) < p["stop"] * (1 - CRASH_GAP):
            # The stop-limit order can no longer fill (price fell through its limit): sell at market.
            self.st.log(f"{symbol}: Kurs ist unter den Stop-Loss gefallen, die Stop-Order hat nicht "
                        "ausgelöst. Notverkauf zum Marktpreis.", "warn")
            self.close_position(symbol, "stop")

    def trail(self, symbol, p, df):
        last = df.iloc[-1]
        side = p.get("side") or "long"
        p["high"] = max(p["high"], last["close"]) if side == "long" else min(p["high"], last["close"])
        new_stop = trailed_stop(p["stop"], p["high"], last["atr"], self.cfg.strategy, side)
        better = new_stop > p["stop"] * 1.002 if side == "long" else new_stop < p["stop"] * 0.998
        if better:   # threshold avoids churning tiny moves
            self.ex.cancel(symbol, p["stop_order_id"])
            p["stop_order_id"] = None
            self.st.save_position(p)
            old = p["stop"]
            if self._protect(symbol, p, new_stop):
                self.st.log(f"{symbol}: Stop-Loss nachgezogen {old:.2f} → {new_stop:.2f}")
            return
        self.st.save_position(p)

    def adopt_unknown(self, symbol, df):
        """A futures position the bot has no record of (e.g. an order whose answer was lost).
        Take it over and protect it with a stop instead of leaving it unmanaged."""
        pos = self.ex.position(symbol)
        if not pos["amt"]:
            return None
        side = "long" if pos["amt"] > 0 else "short"
        entry = pos["entry"] or self.ex.price(symbol)
        stop = initial_stop(entry, df["atr"].iloc[-1], self.cfg.strategy, side)
        p = dict(symbol=symbol, side=side, qty=abs(pos["amt"]), entry=entry, stop=stop, high=entry,
                 cost=abs(pos["amt"]) * entry * (1 + FUTURES_FEE), opened_at=time.time(), stop_order_id=None)
        self.st.log(f"{symbol}: Unbekannte {side.upper()}-Position bei Binance gefunden "
                    f"({abs(pos['amt'])} zu {entry:.2f}). Der Bot übernimmt sie und setzt einen Stop-Loss.", "warn")
        self.st.save_position(p)
        return p if self._protect(symbol, p, stop) else None

    # --- kill switch --------------------------------------------------------
    def kill(self):
        self.st.set("enabled", False)
        self.st.log("NOTSTOPP: Bot pausiert, alle Bot-Positionen werden geschlossen.", "error")
        for s in list(self.st.positions()):
            try:
                self.close_position(s, "kill")
            except Exception as e:  # keep going for the other symbols
                self.st.log(f"{s}: Schliessen beim Notstopp fehlgeschlagen: {e}", "error")

    # --- dashboard snapshots --------------------------------------------------
    def snapshot_account(self, every=60):
        """Balances of the whole Spot wallet (not only what the bot uses), for the dashboard."""
        last = self.st.get("account") or {}
        if time.time() - last.get("updated", 0) < every:
            return
        t0 = time.time()
        acct = self.ex.account()
        latency = (time.time() - t0) * 1000
        q = self.cfg.quote_asset
        if self.cfg.futures:   # USDⓈ-M futures wallet: margin assets plus open positions
            rows = [{"asset": a["asset"], "free": float(a["availableBalance"]),
                     "locked": float(a["marginBalance"]) - float(a["availableBalance"]),
                     "value": float(a["marginBalance"]) if a["asset"] == q else None}
                    for a in acct.get("assets", []) if float(a["marginBalance"]) > 0]
            self.st.set("account", {
                "updated": time.time(), "latency_ms": round(latency),
                "can_trade": acct.get("canTrade", True), "permissions": ["FUTURES"],
                "balances": rows, "total_value": sum(r["value"] or 0 for r in rows),
                "free_quote": next((r["free"] for r in rows if r["asset"] == q), 0.0),
                "positions": [{"symbol": x["symbol"], "amt": float(x["positionAmt"]),
                               "upnl": float(x.get("unrealizedProfit", 0))}
                              for x in acct.get("positions", []) if float(x["positionAmt"]) != 0],
            })
            return
        prices = self.ex.all_prices()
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
        ups, downs = df.index[df["cross_up"]], df.index[df["cross_down"]]
        last_cross = df["time"].iloc[ups[-1]].timestamp() if len(ups) else None
        last_cross_down = df["time"].iloc[downs[-1]].timestamp() if len(downs) else None
        markets[symbol] = {
            "price": live_price, "close": float(last["close"]),
            "ema_fast": float(last["ema_fast"]), "ema_slow": float(last["ema_slow"]),
            "ema_trend": float(last["ema_trend"]), "atr": float(last["atr"]),
            "fast_above_slow": fast_above, "above_trend": above_trend,
            "fast_gap_pct": (last["ema_fast"] / last["ema_slow"] - 1) * 100,
            "trend_gap_pct": (last["close"] / last["ema_trend"] - 1) * 100,
            "last_cross_up": last_cross, "last_cross_down": last_cross_down,
            "in_position": pos is not None, "side": (pos.get("side") or "long") if pos else None,
            "shorts": self.cfg.shorts,
            "stop": pos["stop"] if pos else None, "entry": pos["entry"] if pos else None,
            "candle_time": last["time"].timestamp(),
            "next_check": (last["time"] + 2 * candle_len).timestamp(),
            "labels": {"fast": f"EMA{p.fast}", "slow": f"EMA{p.slow}", "trend": f"EMA{p.trend}"},
            "stop_atr": p.stop_atr, "min_notional": self._min_notional(symbol),
            "decision": decision or prev.get("decision"),
        }
        try:   # display only: a problem here must never stop the trading loop
            markets[symbol]["outlook"] = outlook.outlook(df, p, self.cfg.shorts)
            markets[symbol]["history"] = self._signal_history(symbol)
        except Exception:
            markets[symbol]["outlook"] = prev.get("outlook")
            markets[symbol]["history"] = prev.get("history")
        self.st.set("market", markets)

    def _signal_history(self, symbol):
        """Past signals of this coin (about two years), refreshed twice a day."""
        hist = self.st.get("signal_history") or {}
        h = hist.get(symbol)
        fresh = h and time.time() - h["updated"] < outlook.HISTORY_MAX_AGE and h.get("shorts") == self.cfg.shorts \
            and h.get("interval") == self.cfg.interval
        if not fresh:
            try:
                df = outlook.fetch_history(self.ex, symbol, self.cfg.interval)
                new = outlook.history_stats(df, self.cfg.strategy, self.cfg.shorts)
            except Exception:
                new = None
            if new:
                h = new | {"interval": self.cfg.interval}
            elif h:
                h["updated"] = time.time()   # keep the old numbers, try again later
            else:
                h = {"updated": time.time(), "shorts": self.cfg.shorts, "interval": self.cfg.interval, "signals": None}
            hist[symbol] = h
            self.st.set("signal_history", hist)
        if h.get("signals") is None:
            return None
        return outlook.with_wait(h)          # the current wait grows between refreshes

    def _min_notional(self, symbol):
        try:
            return float(self.ex.filters(symbol)["min_notional"])
        except Exception:
            return None

    def explain_no_entry(self, last, can_enter) -> str:
        p = self.cfg.strategy
        gap = (last["ema_fast"] / last["ema_slow"] - 1) * 100
        trend_gap = (last["close"] / last["ema_trend"] - 1) * 100
        if self.signal_side(last) and not can_enter:
            why = ("Bereich ist ausgeschaltet" if not self.active() else
                   "Bot ist pausiert" if not self.st.get("enabled") else "Tageslimit erreicht")
            return f"Signal, aber kein Einstieg: {why}."
        if last["close"] <= last["ema_trend"]:
            if not self.cfg.shorts:
                return (f"Kein Kauf: Kurs {trend_gap:+.1f}% unter EMA{p.trend} "
                        f"(kein Aufwärtstrend).")
            if last["ema_fast"] < last["ema_slow"]:
                return (f"Kein Short: Abwärtstrend läuft schon (EMA{p.fast} {gap:+.1f}% unter EMA{p.slow}). "
                        f"Der Bot wartet auf eine frische Kreuzung statt spät einzusteigen.")
            return (f"Kein Short: Kurs {trend_gap:+.1f}% unter EMA{p.trend}, aber EMA{p.fast} liegt noch "
                    f"{gap:.1f}% über EMA{p.slow}. Short, sobald sie darunter kreuzt.")
        word = "Kein Long" if self.cfg.futures else "Kein Kauf"
        if last["ema_fast"] > last["ema_slow"]:
            return (f"{word}: Aufwärtstrend läuft schon (EMA{p.fast} {gap:+.1f}% über EMA{p.slow}). "
                    f"Der Bot wartet auf eine frische Kreuzung statt spät einzusteigen.")
        return (f"{word}: EMA{p.fast} liegt noch {abs(gap):.1f}% unter EMA{p.slow}. "
                f"{'Long' if self.cfg.futures else 'Kauf'}, sobald sie darüber kreuzt.")

    # --- main loop ----------------------------------------------------------
    def apply_settings(self):
        """Pick up settings changed in the dashboard (within one loop, no restart)."""
        cap_before = self.cfg.max_capital
        settings.apply(self.cfg, self.st)
        base = self.st.get("pot_base")
        if self.cfg.max_capital != cap_before or (base is not None and base != self.cfg.max_capital):
            # a new budget is not a gain or a loss: restart the daily and drawdown baselines
            for key in ("peak_equity", "day", "day_start_equity"):
                self.st.set(key, None)
            self.st.set("pot_extra", 0.0)      # the new amount is the new pot
            self.st.set("pot_base", self.cfg.max_capital)
            self.st.log("Kapital für den Bot geändert: Tageslimit und Höchststand starten neu.")

    def idle(self) -> bool:
        """Area off and nothing open: no calls to Binance at all."""
        return not self.active() and not self.st.positions() and not self.st.get("kill_requested")

    def step(self):
        self.apply_settings()
        if self.idle():
            self.st.set("heartbeat", time.time())
            return
        if not self._synced:
            self.ex.sync_time()
            self._synced = True
        if self.st.get("kill_requested"):
            self.st.set("kill_requested", False)
            self.kill()
        self.snapshot_account()
        equity, free_quote = self.equity()
        self.st.add_equity(equity)
        self.st.set("last_equity", equity)
        withdraw = (self.st.get("withdraw_until") or 0) > time.time()
        if withdraw:
            # set-aside profit was just released: while Arno moves it out, a falling balance is not a loss
            # and no new trade may use the money
            self.st.set("peak_equity", equity)
            self.st.set("day_start_equity", equity)
        can_enter = self.risk_gate(equity) and self.active() and not withdraw
        selected = self.symbols() if self.active() else []
        # also keep managing open positions of coins that were removed from the list
        for symbol in dict.fromkeys(selected + list(self.st.positions())):
            p = self.st.positions().get(symbol)
            if p:
                self.sync_stop(symbol, p)
                p = self.st.positions().get(symbol)
            df = add_indicators(self.ex.klines(symbol, self.cfg.interval, 500), self.cfg.strategy)
            if self.cfg.futures and not p:
                p = self.adopt_unknown(symbol, df)
            candle = df["time"].iloc[-1].isoformat()
            if self.st.get(f"last_candle:{symbol}") == candle:
                self.snapshot_market(symbol, df)
                continue                      # act once per closed candle
            self.st.set(f"last_candle:{symbol}", candle)
            last = df.iloc[-1]
            if p:
                side = p.get("side") or "long"
                if last["cross_down"] if side == "long" else last["cross_up"]:
                    self.close_position(symbol, "signal")
                    if side == "long":
                        text, action = "VERKAUFT: Trend gedreht (EMA-Kreuzung nach unten).", "sell"
                    else:
                        text, action = "SHORT GESCHLOSSEN: Trend gedreht (EMA-Kreuzung nach oben).", "sell"
                    flip = self.signal_side(last)
                    if flip and flip != side and symbol in selected and can_enter:
                        equity, free_quote = self.equity()
                        res = self.open_position(symbol, flip, df, equity, free_quote)
                        text += " " + res
                        if res.startswith(("GEKAUFT", "SHORT eröffnet")):
                            action = "buy" if flip == "long" else "short"
                else:
                    self.trail(symbol, p, df)
                    p = self.st.positions().get(symbol)
                    what = "Long" if side == "long" else "Short"
                    if p:
                        text, action = f"Halten ({what}): Trend intakt. Stop-Loss bei {p['stop']:.2f}.", "hold"
                    else:
                        text, action = f"{what} geschlossen: Stop-Loss konnte nicht nachgezogen werden.", "sell"
            elif symbol not in selected:
                continue
            elif can_enter and self.signal_side(last):
                side = self.signal_side(last)
                equity, free_quote = self.equity()
                text = self.open_position(symbol, side, df, equity, free_quote)
                ok = text.startswith(("GEKAUFT", "SHORT eröffnet"))
                action = ("buy" if side == "long" else "short") if ok else "skip"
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
        from .version import __version__
        what = (f"Futures {self.cfg.leverage}x, {'Long+Short' if self.cfg.shorts else 'nur Long'}"
                if self.cfg.futures else "Spot, nur Long")
        coins = ", ".join(self.symbols()) or "keine Coins"
        state = "" if self.active() else " Bereich ist ausgeschaltet (im Dashboard einschaltbar)."
        self.st.log(f"Bot {__version__} gestartet im Modus {self.cfg.mode.upper()} ({what}) mit {coins} "
                    f"auf {self.cfg.interval}-Kerzen.{state}")
        while True:
            pause = self.cfg.loop_seconds
            try:
                with self.busy:
                    self.step()
            except BinanceError as e:
                msg = str(e)
                if msg != self._last_err or time.time() - self._last_err_at > 600:   # no log spam every 30 s
                    self.st.log(f"Binance-Fehler: {e}" + (
                        " Prüfe beim API-Key bei Binance „Enable Futures“ und die IP-Freigabe."
                        if "-2015" in msg and self.cfg.futures else ""), "error")
                    self._last_err, self._last_err_at = msg, time.time()
                self._conn_error(msg)
                if "-1021" in str(e):
                    self._synced = False
            except Exception as e:
                if not self._synced:   # e.g. NAS booted before the network is up: keep retrying
                    self._conn_error(f"Cannot reach Binance: {type(e).__name__}")
                    self.st.log(f"Binance noch nicht erreichbar ({type(e).__name__}), neuer Versuch in 60 s.", "warn")
                    pause = 60
                else:
                    self.st.log("Unerwarteter Fehler: " + traceback.format_exc(limit=3), "error")
                    self._conn_error(f"{type(e).__name__}: {e}")
            time.sleep(pause)
