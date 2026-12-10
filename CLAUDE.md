# Binance trading bot – rules for Claude

Automated spot trend-following bot for Binance with a local dashboard.
Code: `bot/` (live engine), `backtest/` (same strategy on history), `dashboard/` (FastAPI + one HTML page), `tests/`.

## Hard rules
- Never put API keys or secrets in code, commits, chat, or logs. They live only in `.env` on the machine running the bot.
- API keys must have **withdrawals disabled**. Prefer IP-restricted keys.
- Default mode is `demo`. Never switch `BINANCE_MODE` to `live` or set `LIVE_TRADING_CONFIRMED` unless Arno explicitly asks for it in the conversation.
- Never place, cancel or modify real-money orders yourself (via the Binance MCP or otherwise) without Arno confirming that specific action.
- Any change to `bot/strategy.py` or `bot/risk.py` must be backtested (`python -m backtest.run`) and reviewed by the `risk-reviewer` agent before it is merged. Report results against buy-and-hold and include fees.
- Do not loosen risk limits (risk per trade, daily loss, drawdown, position cap) without Arno's explicit approval.
- Run `python -m pytest -q` before committing.
- Releases use semantic version numbers (MAJOR.MINOR.PATCH), never commit hashes, in anything Arno sees. Every change that reaches `main` bumps `bot/version.py` and adds a German entry at the top of `CHANGELOG.md` (the dashboard's update button shows those entries). After merging, tag the commit `vX.Y.Z` and create a GitHub release with the same notes.

## Honesty
Profit is never guaranteed. Past backtests do not predict the future. Say so when reporting results.
