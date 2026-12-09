---
name: backtest
description: Backtest the trading strategy or a proposed change on historical Binance data and report honestly. Use before any strategy or risk change and when Arno asks if the bot is profitable.
---
# Backtesting

Data comes from data.binance.vision (public, cached in `data/`).

1. Baseline: `python -m backtest.run --symbols BTCUSDT ETHUSDT --start 2020-01 --end <last full month>`. Results go to `backtest/results/`.
2. For a change, run the same command before and after and compare `stats.json`.
3. Always check robustness, not just the headline:
   - split periods (e.g. 2020-21 bull, 2022-23 bear, 2024+), each run separately
   - neighbours of every changed parameter (±25%); if results swing wildly, it is overfit
   - double fees (`BTConfig(fee=0.002)`) to see if the edge survives
4. Report: total return, CAGR, max drawdown, Sharpe, trades, win rate, profit factor, and buy-and-hold for the same period.
5. Say plainly that backtests overstate live results and nothing is guaranteed.
Then ask the `risk-reviewer` agent to review before merging.
