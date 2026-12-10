"""Portfolio backtest that uses the same strategy and risk code as the live bot.

Rules that keep it honest:
- signals use the closed candle; orders fill at the NEXT candle's open
- stop-losses fill at the stop price, or at the open if price gapped through it
- fees (default 0.1% per side) and slippage are charged on every fill
- futures mode (allow_short): shorts mirror longs; funding is charged per 4h bar
  (positive rate = longs pay shorts); margin = position value / leverage
"""
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from bot.risk import RiskParams, daily_loss_hit, position_size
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
    strategy: StrategyParams = field(default_factory=StrategyParams)
    risk: RiskParams = field(default_factory=RiskParams)


class Backtest:
    def __init__(self, data: dict[str, pd.DataFrame], cfg: BTConfig):
        self.cfg = cfg
        self.frames = {s: add_indicators(df, cfg.strategy).set_index("time") for s, df in data.items()}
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
        if len(self.pos) >= cfg.risk.max_open_positions or daily_loss_hit(day_start, eq, cfg.risk):
            return
        if qty * price < cfg.min_notional:
            self.skipped += 1
            return
        fee = qty * price * cfg.fee
        margin = qty * price / cfg.leverage if futures else qty * price
        self.cash -= margin + fee
        self.pos[s] = dict(side=side, futures=futures, qty=qty, entry=price, stop=stop, ext=price, time=t,
                           cost=margin + fee, margin=margin, last=price)

    def run(self):
        cfg = self.cfg
        times = sorted(set().union(*[f.index for f in self.frames.values()]))
        pending: dict[str, list] = {}
        curve = []
        day, day_start = None, cfg.start_equity
        for t in times:
            if t.date() != day:
                day, day_start = t.date(), self.equity()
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
                # 2) stop-loss inside this candle
                if s in self.pos:
                    p = self.pos[s]
                    if p["side"] == "long" and bar["low"] <= p["stop"]:
                        self._close(s, min(p["stop"], bar["open"]) * (1 - cfg.slippage), t, "stop")
                    elif p["side"] == "short" and bar["high"] >= p["stop"]:
                        self._close(s, max(p["stop"], bar["open"]) * (1 + cfg.slippage), t, "stop")
                # 3) decide on the candle close
                want = None
                if not np.isnan(bar["ema_trend"]):
                    want = "long" if bar["entry_signal"] else "short" if cfg.allow_short and bar["short_signal"] else None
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
                    if bar["cross_down"] if p["side"] == "long" else bar["cross_up"]:
                        pending[s] = ["exit"] + ([want] if want and want != p["side"] else [])
                elif want:
                    pending[s] = [want]
            curve.append((t, self.equity()))
        for s in list(self.pos):
            f = self.frames[s]
            self._close(s, f["close"].iloc[-1], f.index[-1], "end")
        return pd.DataFrame(self.trades), pd.Series(dict(curve))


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
