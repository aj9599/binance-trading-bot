"""Risk rules. Every order the bot places goes through these checks."""
from dataclasses import dataclass


@dataclass
class RiskParams:
    risk_per_trade: float = 0.01      # max 1% of equity lost if the stop is hit
    max_position_pct: float = 0.30    # one position may use at most 30% of equity
    max_open_positions: int = 2
    max_daily_loss_pct: float = 0.03  # bot pauses for the day after -3%
    max_drawdown_pct: float = 0.15    # bot disables itself after -15% from peak


def position_size(equity: float, entry: float, stop: float, free_quote: float, r: RiskParams) -> float:
    """Quantity in base asset. Returns 0 if the trade is not allowed."""
    if entry <= 0 or stop <= 0 or stop >= entry or equity <= 0:
        return 0.0
    risk_amount = equity * r.risk_per_trade
    qty_by_risk = risk_amount / (entry - stop)
    qty_by_cap = equity * r.max_position_pct / entry
    qty_by_cash = free_quote * 0.995 / entry   # keep room for fees
    return max(0.0, min(qty_by_risk, qty_by_cap, qty_by_cash))


def daily_loss_hit(day_start_equity: float, equity: float, r: RiskParams) -> bool:
    return day_start_equity > 0 and (equity - day_start_equity) / day_start_equity <= -r.max_daily_loss_pct


def drawdown_hit(peak_equity: float, equity: float, r: RiskParams) -> bool:
    return peak_equity > 0 and (equity - peak_equity) / peak_equity <= -r.max_drawdown_pct
