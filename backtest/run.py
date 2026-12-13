"""Run a backtest:  python -m backtest.run --symbols BTCUSDT ETHUSDT --start 2020-01 --end 2026-11"""
import argparse
import json
from pathlib import Path

import pandas as pd

from backtest.data import load
from backtest.engine import Backtest, BTConfig, stats
from bot.risk import RiskParams


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    ap.add_argument("--interval", default="4h")
    ap.add_argument("--start", default="2020-01")
    ap.add_argument("--end", default="2026-11")
    ap.add_argument("--equity", type=float, default=10_000)
    ap.add_argument("--out", default="backtest/results")
    ap.add_argument("--futures", action="store_true", help="long+short on USDⓈ-M futures (fee 0.05%%)")
    ap.add_argument("--long-only", action="store_true", help="with --futures: no shorts")
    ap.add_argument("--leverage", type=float, default=1.0)
    ap.add_argument("--fee", type=float, default=None, help="per side, default 0.001 spot / 0.0005 futures")
    ap.add_argument("--funding", type=float, default=0.0001, help="futures funding per 8h (longs pay shorts)")
    ap.add_argument("--min-notional", type=float, default=None, help="smallest order, default 10 spot / 20 futures")
    ap.add_argument("--risk", type=float, default=None, help="RISK_PER_TRADE")
    ap.add_argument("--max-position", type=float, default=None, help="MAX_POSITION_PCT")
    ap.add_argument("--max-open", type=int, default=None, help="MAX_OPEN_POSITIONS")
    ap.add_argument("--no-dd-stop", action="store_true", help="ignore MAX_DRAWDOWN_PCT (old behaviour)")
    ap.add_argument("--dd-resume-days", type=float, default=7,
                    help="days until the bot is switched on again after the drawdown stop (-1 = never)")
    ap.add_argument("--max-dd", type=float, default=None, help="MAX_DRAWDOWN_PCT, default 0.15")
    ap.add_argument("--intrabar", default=None, help="finer candles for stops inside a candle, e.g. 1h or 15m")
    ap.add_argument("--trail-intrabar", action="store_true", help="with --intrabar: trail the stop on every finer close")
    a = ap.parse_args()

    data = {s: load(s, a.interval, a.start, a.end) for s in a.symbols}
    risk = RiskParams()
    for k, v in (("max_drawdown_pct", a.max_dd), ("risk_per_trade", a.risk), ("max_position_pct", a.max_position), ("max_open_positions", a.max_open)):
        if v is not None:
            setattr(risk, k, v)
    cfg = BTConfig(start_equity=a.equity, risk=risk,
                   fee=a.fee if a.fee is not None else (0.0005 if a.futures else 0.001),
                   allow_short=a.futures and not a.long_only,
                   leverage=a.leverage if a.futures else 1.0,
                   funding_per_bar=a.funding / 2 if a.futures else 0.0,
                   min_notional=a.min_notional if a.min_notional is not None else (20.0 if a.futures else 10.0),
                   drawdown_stop=not a.no_dd_stop,
                   dd_resume_days=None if a.dd_resume_days < 0 else a.dd_resume_days,
                   trail_intrabar=a.trail_intrabar)
    fine = {s: load(s, a.intrabar, a.start, a.end) for s in a.symbols} if a.intrabar else None
    bt = Backtest(data, cfg, fine)
    trades, equity = bt.run()
    st = stats(trades, equity, a.equity)
    st["fee_per_side_pct"] = cfg.fee * 100
    st["skipped_too_small"] = bt.skipped
    st["settings"] = {"symbols": a.symbols, "interval": a.interval, "start": a.start, "end": a.end,
                      "equity": a.equity, "risk_per_trade": risk.risk_per_trade,
                      "max_position_pct": risk.max_position_pct, "max_open_positions": risk.max_open_positions,
                      "max_daily_loss_pct": risk.max_daily_loss_pct,
                      "max_drawdown_pct": risk.max_drawdown_pct if cfg.drawdown_stop else None,
                      "dd_resume_days": cfg.dd_resume_days, "futures": a.futures, "leverage": cfg.leverage,
                      "intrabar": a.intrabar, "trail_intrabar": a.trail_intrabar}
    st["drawdown_stops"] = [{"off": str(o.date()), "on": str(n.date()) if n is not None else None}
                            for o, n in bt.dd_events]
    if len(trades) and "side" in trades:
        st["short_trades"] = int((trades.side == "short").sum())
        st["short_pnl"] = round(float(trades[trades.side == "short"].pnl.sum()), 2)

    # buy-and-hold benchmark, equal weight
    bh = sum((d["close"].iloc[-1] / d["close"].iloc[0]) for d in data.values()) / len(data)
    bh_eq = pd.concat([d.set_index("time")["close"] / d["close"].iloc[0] for d in data.values()], axis=1).mean(axis=1)
    st["buy_hold_return_pct"] = round((bh - 1) * 100, 1)
    st["buy_hold_max_drawdown_pct"] = round((bh_eq / bh_eq.cummax() - 1).min() * 100, 1)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    trades.to_csv(out / "trades.csv", index=False)
    equity.rename("equity").to_csv(out / "equity.csv")
    (out / "stats.json").write_text(json.dumps(st, indent=2))
    print(json.dumps(st, indent=2))


if __name__ == "__main__":
    main()
