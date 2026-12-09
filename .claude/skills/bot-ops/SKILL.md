---
name: bot-ops
description: Operate the trading bot - check status, pause/resume, kill switch, read logs, restart the service. Use when Arno asks how the bot is doing or wants to stop/start it.
---
# Operating the bot

The dashboard API runs on the bot machine at `http://127.0.0.1:8080` (header `X-Token` if DASHBOARD_TOKEN is set).

- Status: `curl -s localhost:8080/api/status | python -m json.tool`
- Recent trades: `curl -s localhost:8080/api/trades?limit=20`
- Events / errors: `curl -s localhost:8080/api/events?limit=50`
- Pause new entries (stops stay active): `curl -s -X POST localhost:8080/api/bot -H 'Content-Type: application/json' -d '{"enabled": false}'`
- Resume: same with `true`. Ask Arno first.
- Kill switch (disable + market-sell every bot position): `curl -s -X POST localhost:8080/api/kill`. Only on Arno's explicit request, or they press it on the dashboard.
- Service (Pi): `sudo systemctl status|restart trading-bot`, logs `journalctl -u trading-bot -n 100`.

Health checklist when reporting:
1. `heartbeat_age` < 120 s, otherwise the bot is not running.
2. `paused_reason` set? Daily loss limit was hit.
3. `enabled` false? Disabled by hand or by max drawdown.
4. Every open position has a stop below the current price.
5. Look for `error` level events.

Never change BINANCE_MODE or risk limits without Arno's explicit approval.
