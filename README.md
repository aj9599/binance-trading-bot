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

## Backtest (BTC + ETH, Jan 2020 – Nov 2026, 4h, $10,000 start, fees included)

| | Bot | Buy & hold (50/50) |
|---|---|---|
| Total return | **+127.7%** (≈12.6%/yr) | +952% |
| Worst drawdown | **−8.4%** | −79.6% |
| Trades / win rate | 164 / 40% (profit factor 2.1) | – |

By period: 2020–21 **+87.7%**, 2022–23 **−1.0%** (bear market, stayed flat), 2024–Nov 2026 **+24.7%**.
Neighbouring parameters give similar results, and the edge survives doubled fees (+111%).

Read this honestly: the bot gives up most of a bull run in exchange for avoiding crashes. It earns money in strong trends
and treads water in choppy or falling markets. Live results will be worse than the backtest.

### More coins? (small account, Jan 2020 – Nov 2026)

| Coins / max positions | Return | Worst drawdown | 2022–23 bear | 2024–26 |
|---|---|---|---|---|
| BTC only / 1 | +210% | −20.5% | **+21.8%** | **+49.9%** |
| **BTC + ETH / 2** | **+299%** | **−16.9%** | −2.7% | +39.5% |
| 5 coins (BTC ETH SOL BNB XRP) / 2 | +277% | −39.2% | −19.3% | +12.9% |
| 8 coins / 2 | +222% | −49.8% | −32.0% | +12.4% |

Adding altcoins made results worse: they whipsaw more, so a trend-following strategy gets stopped out more often.
BTC + ETH is the best trade-off; BTC only did best in the last few years.

Re-run it: `python -m backtest.run` (results in `backtest/results/stats.json`).

### Futures: long + short (ETH only, 17 USDT start, 3x, Jan 2020 – Nov 2026)

Shorts are the mirror rule: price below EMA200 and EMA20 crosses below EMA50. Futures fee 0.05% per side, funding
+0.01%/8h (longs pay shorts), slippage, the 20 USDT minimum order. Spot price history is used as a stand-in for futures prices.

| Setup | Return | Worst drawdown | 2022–23 | 2024–Nov 2026 | Last 12 months |
|---|---|---|---|---|---|
| Spot, long only, 2.5% risk | +216% | −26% | −16% | **+29%** | **+3%** |
| Futures L+S 3x, 6% risk | **+452%** | **−69%** | −22% | −24% | −3% |
| Futures L+S 3x, 8% risk | +593% | −80% | −24% | +8% | −43% |
| ETH buy & hold | +1179% | – | −39% | −27% | −57% |

Read this honestly: all of the futures advantage comes from 2020–21. Since 2024 long+short with 6% risk **lost money** while
spot long-only made a little. 6% risk per trade is needed only because a 17 USDT account cannot reach the 20 USDT futures minimum
otherwise; it makes the swings much bigger. With 6% risk the default limits (−3% daily pause, −15% drawdown stop) trigger after one
or three losing trades. Leverage itself does not change the result here: position size comes from the risk setting.

Re-run it: `python -m backtest.run --symbols ETHUSDT --futures --leverage 3 --equity 17 --risk 0.06 --max-position 1.5 --max-open 1`.

## Setup

**Synology NAS:** follow [docs/synology.md](docs/synology.md) (Container Manager, no command line needed on the NAS).
Other machines: steps below, or `docker compose up -d --build` with a filled-in `.env`.

### 1. Install (Raspberry Pi, Mac or Linux, Python 3.11+)

```bash
git clone https://github.com/aj9599/binance-trading-bot.git
cd binance-trading-bot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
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
