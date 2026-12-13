# Binance trading bot

An automated trading bot for Binance with risk controls and a live dashboard. It trades **spot** (long only, no leverage) by default,
or **USDⓈ-M futures** (long and short, leverage 1–5x) with `MARKET=futures`.
It starts on **Binance Demo Mode** with fake money. Real money is locked until you explicitly unlock it.

![Dashboard](docs/dashboard.png)

> **Risk warning.** No bot guarantees profit. Most retail trading bots lose money after fees.
> The backtest below is history, not a forecast. Only ever trade money you can afford to lose.

## What it does

| Part | What |
|---|---|
| Strategy (`bot/strategy.py`) | Trend following on 4h candles: buy when EMA20 crosses above EMA50 while price is above EMA200. Exit on the opposite cross or a stop. |
| Stop-loss | 2.5 × ATR below entry, placed **on the exchange** (so it works even if the bot is offline), trailed upward at 3 × ATR below the highest close. |
| Risk (`bot/risk.py`) | Max 1% of equity lost per trade · max 30% of equity in one coin · max 2 positions · −3% in a day pauses new trades until the next UTC day · −15% from peak disables the bot. |
| Kill switch | Dashboard button: disables the bot and market-sells every position **the bot opened**. Your own coins are never touched. |
| Dashboard (German) | Bot balance, today's/total P&L, risk-limit bars, equity chart (24h/7d/30d/all), Binance connection + wallet balances, live market signal per coin, positions with stops, trades, events, pause and emergency stop. Login is remembered per device for a year; installable on the phone home screen with its own icon. |
| Backtester (`backtest/`) | Same strategy code on Binance history, with 0.1% fees + slippage, next-candle fills, no look-ahead. |

## Backtest

All numbers: 4h candles from data.binance.vision, Jan 2020 – Nov 2026, the same strategy and risk code as the live bot,
0.1% spot fee (0.05% futures) per side, 0.05% slippage, fills at the next candle's open, stops at the stop price or worse,
the −3% daily pause and the −15% drawdown stop. Live, the drawdown stop switches the bot off until you switch it on again;
the backtest assumes you do that after 7 days (with a fresh peak, like the dashboard). Each period is a separate run.
**Past results do not predict the future, and live results will be worse than the backtest.**

Recompute every table below: `python -m backtest.readme_tables` (single runs: `python -m backtest.run --help`).

### Spot, BTC + ETH, 10,000 USDT, default limits (1% risk, 30% per coin, 2 positions)

| Setup | 2020-01 – 2026-11 | 2022–23 | 2024-01 – 2026-11 | last 12 months | Worst drawdown | Drawdown stops |
|---|---|---|---|---|---|---|
| Bot | +128% | −1% | +25% | +9% | −8% | 0 |
| Buy & hold | +952% | −24% | +7% | −36% | −80% | – |

Read this honestly: the bot gives up most of a bull run in exchange for avoiding crashes. It earns money in strong trends
and treads water in choppy or falling markets.

### Spot, small account 25 USDT (2.5% risk, 45% per coin, 2 positions), more coins?

| Setup | 2020-01 – 2026-11 | 2022–23 | 2024-01 – 2026-11 | last 12 months | Worst drawdown | Drawdown stops |
|---|---|---|---|---|---|---|
| BTC only, 1 position | +159% | +17% | +39% | +18% | −14% | 0 |
| **BTC + ETH, 2 positions** | +299% | −3% | +40% | +10% | −17% | 1 |
| 5 coins, 2 positions | +270% | −28% | +17% | −10% | −40% | 7 |
| 8 coins, 2 positions | +245% | −30% | +12% | −11% | −45% | 13 |
| Buy & hold | +952% | −24% | +7% | −36% | −80% | – |

Adding altcoins made results worse: they whipsaw more, so a trend-following strategy gets stopped out more often.
BTC + ETH is the best trade-off. If you never switch the bot back on after a drawdown stop, BTC + ETH ends at +196%
instead of +299% (it stopped once, in March 2023).

### ETH, 17 USDT: spot long only vs futures long + short 3x

| Setup | 2020-01 – 2026-11 | 2022–23 | 2024-01 – 2026-11 | last 12 months | Worst drawdown | Drawdown stops |
|---|---|---|---|---|---|---|
| Spot long only, 2.5% risk | +216% | −16% | +29% | +10% | −26% | 3 |
| Futures L+S 3x, 6% risk | +383% | −22% | +55% | +34% | −57% | 19 |
| Futures L+S 3x, 6% risk, no drawdown stop | +452% | −22% | −24% | +30% | −69% | 0 |
| Buy & hold | +1179% | −39% | −27% | −41% | −81% | – |

Shorts are the mirror rule: price below EMA200 and EMA20 crosses below EMA50. Futures: funding +0.01%/8h (longs pay shorts),
the 20 USDT minimum order; spot prices stand in for futures prices. With 6% risk per trade the −15% drawdown stop fires
19 times in 7 years, so this setup only works if you switch the bot on again each time. If you leave it off, it stopped for good in
March 2020 at +57%.

### Robustness checks

- **Out-of-sample** (`python -m backtest.oos`): 108 parameter sets picked on 2020–2023, then tested on 2024 – Nov 2026
  (spot, BTC + ETH, small account). The default parameters ranked 18th in training and made +40% (DD −13%) in the test.
  The 5 best training sets made +64% to +82% in the test, but with −20% to −25% drawdown, so per unit of drawdown no better
  than the defaults. Train and test ranks correlate only moderately (0.51). The defaults are kept.
- **Stops between candles** (`--intrabar 1h`): checking stops on 1h candles gives exactly the same result as on 4h, so the
  4h stop model is not flattering. Trailing the stop on every 1h close (`--trail-intrabar`) was worse: +177% instead of +299%.

## Setup

**Synology NAS:** follow [docs/synology.md](docs/synology.md) (Container Manager, no command line needed on the NAS).
Other machines: steps below, or `docker compose up -d --build` with a filled-in `.env`.

### 1. Install (Raspberry Pi, Mac or Linux, Python 3.11+)

```bash
git clone https://github.com/aj9599/binance-trading-bot.git
cd binance-trading-bot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt -c constraints.txt
python -m pytest -q
cp .env.example .env
```

### 2. Create a Demo Mode API key (fake money)

1. Log in to Binance on a desktop browser and open **https://demo.binance.com**.
2. Go to **API Management** and create a key (HMAC / system-generated).
3. Allow **Spot trading** only. Leave withdrawals **off**.
4. Open `.env` **on the bot machine** in a text editor and paste the key and secret into `BINANCE_API_KEY` and `BINANCE_API_SECRET`.
   Never paste keys into a chat, an issue, or a commit. `.env` is git-ignored.

### 3. Run

```bash
python run.py
```

Open http://127.0.0.1:8080. To keep it running on a Pi, use `deploy/trading-bot.service` (instructions inside).
To view the dashboard from another device on your network, set `DASHBOARD_HOST=0.0.0.0` **and** a long random `DASHBOARD_TOKEN`.

### Futures mode

1. API key: tick **Enable Futures** (keep withdrawals disabled). Best: a sub-account used only by the bot, because the bot
   closes whole positions of its coins and takes over positions it finds on them.
2. In the Binance app, transfer USDT from Spot to the **USDⓈ-M futures** wallet.
3. Dashboard → **Einstellungen** → **Futures**: pick coins (a coin can be in spot or futures, not both), set the capital
   (e.g. 50 USDT), leverage and shorts, then switch the area on. Spot keeps running with its own coins and capital.
   The bot sets isolated margin, one-way mode and the leverage itself. Futures data lives in `bot-futures.db` next to `bot.db`.
4. Stops are STOP_MARKET orders on Binance that close the whole position. Minimum position value: 20 USDT for ETH, 100 USDT for BTC.

### 4. Going live (later, only after weeks of demo)

1. Create a **new** API key on binance.com with **Spot trading only**, **withdrawals disabled**, and **restricted to your IP**.
2. Consider a sub-account holding only the money the bot may use, and set `MAX_CAPITAL`.
3. In `.env`: `BINANCE_MODE=live` and `LIVE_TRADING_CONFIRMED=I_ACCEPT_THE_RISK`. The bot refuses to start live without it.

## Claude tooling in this repo

| | |
|---|---|
| `CLAUDE.md` | Safety rules every Claude session follows in this repo |
| `.mcp.json` | Binance Agentic MCP server, for read-only market/account checks and trades you confirm one by one |
| `.claude/agents/risk-reviewer.md` | Reviews every strategy/risk change before merge |
| `.claude/agents/market-analyst.md` | Short read-only market + bot status check |
| `.claude/skills/backtest` | How to backtest a change honestly |
| `.claude/skills/bot-ops` | Status, pause/resume, kill switch, logs |

**About the Binance MCP:** it asks you to confirm every order, so it can't run an unattended bot. That's why the bot itself uses
the regular Binance API with its own key. The MCP connects through a Binance sign-in screen and only acts inside a dedicated
"Agentic" sub-account. Connect it in Claude Code with `/mcp`.

## Layout

```
bot/          live engine: strategy, risk, exchange client, SQLite store
backtest/     historical data loader, backtest engine, CLI
dashboard/    FastAPI API + single-page dashboard
tests/        unit + end-to-end tests with a fake exchange
deploy/       systemd service for a Pi
Dockerfile, docker-compose.yml   container setup (Synology / any Docker host)
run.py        starts bot + dashboard
```
