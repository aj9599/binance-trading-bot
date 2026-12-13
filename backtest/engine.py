"""Portfolio backtest that uses the same strategy and risk code as the live bot.

Rules that keep it honest:
- signals use the closed candle; orders fill at the NEXT candle's open
- stop-losses fill at the stop price, or at the open if price gapped through it
- fees (default 0.1% per side) and slippage are charged on every fill
- futures mode (allow_short): shorts mirror longs; funding is charged per 4h bar
  (positive rate = longs pay shorts); margin = position value / leverage
- like the live bot: -X% in a day blocks new entries until the next UTC day, and
  -MAX_DRAWDOWN_PCT from the peak switches the bot off (open positions keep their
  stops). Live, Arno switches it back on by hand; here that is modelled as
  "back on after dd_resume_days" (None = never), with a fresh peak like the dashboard
- optional finer candles (e.g. 1h) inside each signal candle: stops are checked
  in time order on them, and with trail_intrabar the stop is also moved up on
  every finer close instead of only once per signal candle
"""
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from bot.risk import RiskParams, daily_loss_hit, drawdown_hit, position_size
from bot.strategy import StrategyParams, add_indicators, initial_stop, trailed_stop


@dataclass
class BTConfig:
    start_equity: float = 10_000.0
    fee: float = 0.001
    slippage: float = 0.0005
    allow_short: bool = False
    leverage: float = 1.0
    funding_per_bar: float = 0.0      # e.g. 0.0001 per 8h = 0.00005 per 4h bar
    min_notional: float = 10.0
    drawdown_stop: bool = True        # -max_drawdown_pct from the peak switches entries off, like live
    dd_resume_days: float | None = 7  # live: Arno switches it on again; None = stays off
    trail_intrabar: bool = False      # with finer candles: trail the stop on every finer close
    # --- research variants (not used by the live bot) ---
    exit_on_cross: bool = True        # False: leave only through the trailing stop
    reentry: str | None = None        # after a stop: "trend" = buy again while EMA fast>slow and above trend,
                                      # "breakout" = same, but only once a close beats the old high
    adx_min: float = 0.0              # > 0: entries only when ADX(14) is above this (no sideways markets)
    daily_filter: bool = False        # entries only when the last FINISHED day closed above its EMA50
    momentum_top: int = 0             # > 0: longs only in the N coins with the best 30-day return (shorts: worst N)
    strategy: StrategyParams = field(default_factory=StrategyParams)
    risk: RiskParams = field(default_factory=RiskParams)


class Backtest:
    def __init__(self, data: dict[str, pd.DataFrame], cfg: BTConfig, fine: dict[str, pd.DataFrame] | None = None):
        self.cfg = cfg
        self.frames = {s: _extra(add_indicators(df, cfg.strategy), cfg).set_index("time") for s, df in data.items()}
        if cfg.momentum_top:
            mom = pd.concat({s: f["close"] / f["close"].shift(180) - 1 for s, f in self.frames.items()}, axis=1)
            best, worst = mom.rank(axis=1, ascending=False), mom.rank(axis=1, ascending=True)
            for s, f in self.frames.items():
                f["mom_best"], f["mom_worst"] = best[s].reindex(f.index), worst[s].reindex(f.index)
        self.last_stop: dict[str, dict] = {}   # symbol -> {"side", "ext"} of the last stopped-out position
        # finer candles grouped by the signal candle they belong to
        self.fine = {}
        for s, f in (fine or {}).items():
            idx = self.frames[s].index
            f = f.set_index("time")
            pos = np.searchsorted(idx.values, f.index.values, side="right") - 1
            f = f[pos >= 0]                      # finer candles before the first signal candle are not used
            self.fine[s] = {t: g for t, g in f.groupby(idx[pos[pos >= 0]])}
        self.disabled_at = None   # time the drawdown stop switched entries off
        self.dd_events = []       # (time it switched off, time it came back or None)
        self.cash = cfg.start_equity
        self.pos: dict[str, dict] = {}
        self.trades: list[dict] = []
        self.skipped = 0   # entries skipped because the order would be below the exchange minimum

    def equity(self) -> float:
        return self.cash + sum(self._value(p) for p in self.pos.values())

    @staticmethod
    def _value(p) -> float:
        """What closing at the last price would add to cash (before exit fees)."""
        if p["side"] == "long":
            return p["qty"] * p["last"] if not p["futures"] else p["margin"] + p["qty"] * (p["last"] - p["entry"])
        return p["margin"] + p["qty"] * (p["entry"] - p["last"])

    def _close(self, s: str, price: float, t, reason: str):
        p = self.pos.pop(s)
        if reason == "stop":
            self.last_stop[s] = {"side": p["side"], "ext": p["ext"]}
        else:
            self.last_stop.pop(s, None)
        p["last"] = price
        fee = p["qty"] * price * self.cfg.fee
        back = self._value(p) - fee
        self.cash += back
        pnl = back - p["cost"]
        self.trades.append(dict(symbol=s, side=p["side"], entry_time=p["time"], exit_time=t, entry=p["entry"],
                                exit=price, qty=p["qty"], pnl=pnl, ret=pnl / (p["qty"] * p["entry"]), reason=reason))

    def _open(self, s, side, bar, atr_prev, t, day_start):
        cfg = self.cfg
        futures = cfg.allow_short or cfg.leverage > 1
        price = bar["open"] * (1 + cfg.slippage if side == "long" else 1 - cfg.slippage)
        stop = initial_stop(price, atr_prev, cfg.strategy, side)
        eq = self.equity()
        qty = position_size(eq, price, stop, self.cash, cfg.risk, side, cfg.leverage if futures else 1)
        if len(self.pos) >= cfg.risk.max_open_positions or daily_loss_hit(day_start, eq, cfg.risk) \
                or self.disabled_at is not None:
            return
        if qty * price < cfg.min_notional:
            self.skipped += 1
            return
        fee = qty * price * cfg.fee
        margin = qty * price / cfg.leverage if futures else qty * price
        self.cash -= margin + fee
        self.pos[s] = dict(side=side, futures=futures, qty=qty, entry=price, stop=stop, ext=price, time=t,
                           cost=margin + fee, margin=margin, last=price)

    def _reentry(self, s, bar):
        ls = self.last_stop[s]
        if ls["side"] == "long":
            intact = bar["ema_fast"] > bar["ema_slow"] and bar["close"] > bar["ema_trend"]
            beat = bar["close"] > ls["ext"]
        else:
            intact = bar["ema_fast"] < bar["ema_slow"] and bar["close"] < bar["ema_trend"]
            beat = bar["close"] < ls["ext"]
        if not intact:
            if (bar["ema_fast"] > bar["ema_slow"]) != (ls["side"] == "long"):
                self.last_stop.pop(s, None)     # trend over: no re-entry until a fresh cross
            return None
        if self.cfg.reentry == "breakout" and not beat:
            return None
        return ls["side"]

    def _filters_ok(self, side, bar) -> bool:
        cfg = self.cfg
        if cfg.adx_min and not bar["adx"] > cfg.adx_min:
            return False
        if cfg.momentum_top and not bar["mom_best" if side == "long" else "mom_worst"] <= cfg.momentum_top:
            return False
        if cfg.daily_filter and not np.isnan(bar["d_ema"]):
            up = bar["d_close"] > bar["d_ema"]
            if up != (side == "long"):
                return False
        return True

    def _stop_check(self, s, bar, t) -> bool:
        """Close position s if this candle reached its stop. Returns True if it closed."""
        p, slip = self.pos[s], self.cfg.slippage
        if p["side"] == "long" and bar["low"] <= p["stop"]:
            self._close(s, min(p["stop"], bar["open"]) * (1 - slip), t, "stop")
            return True
        if p["side"] == "short" and bar["high"] >= p["stop"]:
            self._close(s, max(p["stop"], bar["open"]) * (1 + slip), t, "stop")
            return True
        return False

    def run(self):
        cfg = self.cfg
        times = sorted(set().union(*[f.index for f in self.frames.values()]))
        pending: dict[str, list] = {}
        curve = []
        day, day_start = None, cfg.start_equity
        peak = cfg.start_equity
        for t in times:
            if t.date() != day:
                day, day_start = t.date(), self.equity()
            if self.disabled_at is not None and cfg.dd_resume_days is not None \
                    and t - self.disabled_at >= pd.Timedelta(days=cfg.dd_resume_days):
                self.dd_events[-1] = (self.disabled_at, t)
                self.disabled_at, peak = None, self.equity()     # switched on again: fresh peak
            for s, f in self.frames.items():
                if t not in f.index:
                    continue
                bar = f.loc[t]
                if s in self.pos:
                    self.pos[s]["last"] = bar["open"]
                # 1) fill decisions from the previous candle at this open
                for order in pending.pop(s, []):
                    if order == "exit" and s in self.pos:
                        slip = 1 - cfg.slippage if self.pos[s]["side"] == "long" else 1 + cfg.slippage
                        self._close(s, bar["open"] * slip, t, "signal")
                    elif order in ("long", "short") and s not in self.pos:
                        self._open(s, order, bar, f["atr"].iloc[f.index.get_loc(t) - 1], t, day_start)
                # 2) stop-loss inside this candle (on finer candles if given, in time order)
                if s in self.pos:
                    sub = self.fine.get(s, {}).get(t)
                    if sub is None or not len(sub):
                        self._stop_check(s, bar, t)
                    else:
                        atr_prev = f["atr"].iloc[f.index.get_loc(t) - 1]
                        for ft, fb in sub.iterrows():
                            if self._stop_check(s, fb, ft):
                                break
                            if cfg.trail_intrabar and not np.isnan(atr_prev):
                                p = self.pos[s]
                                p["ext"] = max(p["ext"], fb["close"]) if p["side"] == "long" else min(p["ext"], fb["close"])
                                p["stop"] = trailed_stop(p["stop"], p["ext"], atr_prev, cfg.strategy, p["side"])
                # 3) decide on the candle close
                want = None
                if not np.isnan(bar["ema_trend"]):
                    want = "long" if bar["entry_signal"] else "short" if cfg.allow_short and bar["short_signal"] else None
                    if want is None and cfg.reentry and s not in self.pos and s in self.last_stop:
                        want = self._reentry(s, bar)
                    if want and not self._filters_ok(want, bar):
                        want = None
                if s in self.pos:
                    p = self.pos[s]
                    p["last"] = bar["close"]
                    if p["futures"]:   # funding: positive rate means longs pay shorts
                        f_amt = p["qty"] * bar["close"] * cfg.funding_per_bar
                        p["margin"] += -f_amt if p["side"] == "long" else f_amt
                    if p["side"] == "long":
                        p["ext"] = max(p["ext"], bar["close"])
                    else:
                        p["ext"] = min(p["ext"], bar["close"])
                    p["stop"] = trailed_stop(p["stop"], p["ext"], bar["atr"], cfg.strategy, p["side"])
                    if cfg.exit_on_cross and (bar["cross_down"] if p["side"] == "long" else bar["cross_up"]):
                        pending[s] = ["exit"] + ([want] if want and want != p["side"] else [])
                elif want:
                    pending[s] = [want]
            eq = self.equity()
            curve.append((t, eq))
            peak = max(peak, eq)
            if cfg.drawdown_stop and self.disabled_at is None and drawdown_hit(peak, eq, cfg.risk):
                self.disabled_at = t
                self.dd_events.append((t, None))
        for s in list(self.pos):
            f = self.frames[s]
            self._close(s, f["close"].iloc[-1], f.index[-1], "end")
        return pd.DataFrame(self.trades), pd.Series(dict(curve))


def _extra(df: pd.DataFrame, cfg: BTConfig) -> pd.DataFrame:
    """Indicators only some research variants need. Everything uses closed candles only."""
    if cfg.adx_min:
        df["adx"] = adx(df, 14)
    if cfg.daily_filter:
        d = df.set_index("time")["close"].resample("1D").last().dropna()
        daily = pd.DataFrame({"d_close": d, "d_ema": d.ewm(span=50, adjust=False).mean()})
        daily.index = daily.index + pd.Timedelta(days=1)      # a day is known only once it has finished
        df = pd.merge_asof(df.sort_values("time"), daily, left_on="time", right_index=True, direction="backward")
    return df


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up, down = df["high"].diff(), -df["low"].diff()
    plus = np.where((up > down) & (up > 0), up, 0.0)
    minus = np.where((down > up) & (down > 0), down, 0.0)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - df["close"].shift()).abs(),
                    (df["low"] - df["close"].shift()).abs()], axis=1).max(axis=1)
    a = 1 / n
    atr_ = tr.ewm(alpha=a, adjust=False).mean()
    pdi = 100 * pd.Series(plus, index=df.index).ewm(alpha=a, adjust=False).mean() / atr_
    mdi = 100 * pd.Series(minus, index=df.index).ewm(alpha=a, adjust=False).mean() / atr_
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=a, adjust=False).mean()


def stats(trades: pd.DataFrame, equity: pd.Series, start_equity: float) -> dict:
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    final = equity.iloc[-1]
    dd = (equity / equity.cummax() - 1).min()
    daily = equity.resample("1D").last().pct_change().dropna()
    sharpe = daily.mean() / daily.std() * np.sqrt(365) if daily.std() > 0 else 0.0
    wins = trades[trades.pnl > 0] if len(trades) else trades
    losses = trades[trades.pnl <= 0] if len(trades) else trades
    return {
        "final_equity": round(final, 2),
        "total_return_pct": round((final / start_equity - 1) * 100, 1),
        "cagr_pct": round(((final / start_equity) ** (1 / years) - 1) * 100, 1) if years > 0 else 0,
        "max_drawdown_pct": round(dd * 100, 1),
        "sharpe": round(sharpe, 2),
        "trades": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if len(trades) else 0,
        "profit_factor": round(wins.pnl.sum() / -losses.pnl.sum(), 2) if len(losses) and losses.pnl.sum() < 0 else None,
    }
