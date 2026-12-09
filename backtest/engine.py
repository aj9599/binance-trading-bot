"""Portfolio backtest that uses the same strategy and risk code as the live bot.

Rules that keep it honest:
- signals use the closed candle; orders fill at the NEXT candle's open
- stop-losses fill at the stop price, or at the open if price gapped through it
- fees (default 0.1% per side) and slippage are charged on every fill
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
    strategy: StrategyParams = field(default_factory=StrategyParams)
    risk: RiskParams = field(default_factory=RiskParams)


class Backtest:
    def __init__(self, data: dict[str, pd.DataFrame], cfg: BTConfig):
        self.cfg = cfg
        self.frames = {s: add_indicators(df, cfg.strategy).set_index("time") for s, df in data.items()}
        self.cash = cfg.start_equity
        self.pos: dict[str, dict] = {}
        self.trades: list[dict] = []

    def equity(self) -> float:
        return self.cash + sum(p["qty"] * p["last"] for p in self.pos.values())

    def _close(self, s: str, price: float, t, reason: str):
        p = self.pos.pop(s)
        proceeds = p["qty"] * price * (1 - self.cfg.fee)
        self.cash += proceeds
        self.trades.append(dict(symbol=s, entry_time=p["time"], exit_time=t, entry=p["entry"],
                                exit=price, qty=p["qty"], pnl=proceeds - p["cost"],
                                ret=proceeds / p["cost"] - 1, reason=reason))

    def run(self):
        cfg = self.cfg
        times = sorted(set().union(*[f.index for f in self.frames.values()]))
        pending: dict[str, str] = {}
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
                order = pending.pop(s, None)
                if order == "buy" and s not in self.pos:
                    a = f["atr"].iloc[f.index.get_loc(t) - 1]
                    price = bar["open"] * (1 + cfg.slippage)
                    stop = initial_stop(price, a, cfg.strategy)
                    eq = self.equity()
                    qty = position_size(eq, price, stop, self.cash, cfg.risk)
                    if (qty * price >= 10 and len(self.pos) < cfg.risk.max_open_positions
                            and not daily_loss_hit(day_start, eq, cfg.risk)):
                        cost = qty * price * (1 + cfg.fee)
                        self.cash -= cost
                        self.pos[s] = dict(qty=qty, entry=price, stop=stop, high=price,
                                           time=t, cost=cost, last=price)
                elif order == "sell" and s in self.pos:
                    self._close(s, bar["open"] * (1 - cfg.slippage), t, "signal")
                # 2) stop-loss inside this candle
                if s in self.pos and bar["low"] <= self.pos[s]["stop"]:
                    fill = min(self.pos[s]["stop"], bar["open"]) * (1 - cfg.slippage)
                    self._close(s, fill, t, "stop")
                # 3) decide on the candle close
                if s in self.pos:
                    p = self.pos[s]
                    p["last"] = bar["close"]
                    p["high"] = max(p["high"], bar["close"])
                    p["stop"] = trailed_stop(p["stop"], p["high"], bar["atr"], cfg.strategy)
                    if bar["cross_down"]:
                        pending[s] = "sell"
                elif bar["entry_signal"] and not np.isnan(bar["ema_trend"]):
                    pending[s] = "buy"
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
