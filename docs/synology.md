# Run the bot on a Synology NAS (Container Manager)

Tested setup: DS224+ with DSM 7.4 and Container Manager. The bot and dashboard run in one container, which restarts
by itself after a reboot or a crash. Your API key lives only in a `.env` file on the NAS.

**Time needed:** about 15 minutes.

## 1. Install Container Manager

DSM → **Package Center** → search **Container Manager** → **Install**.
This also creates a shared folder called `docker`.

## 2. Get the code onto your Mac

1. Open https://github.com/aj9599/binance-trading-bot (you need to be signed in, the repo is private).
2. **Code → Download ZIP**, then double-click the ZIP to unpack it. You get a folder `binance-trading-bot-main`.

## 3. Create your `.env` file (with your Demo key)

1. Make a Demo Mode API key: log in at https://demo.binance.com → **API Management** → create key →
   allow **Spot trading** only, withdrawals **off**. Keep the page open, the secret is shown only once.
2. In Terminal:
   ```bash
   cd ~/Downloads/binance-trading-bot-main
   cp .env.example .env
   openssl rand -hex 24      # copy this output: it is your dashboard password
   open -e .env              # opens the file in TextEdit
   ```
3. In TextEdit fill in:
   - `BINANCE_API_KEY=` your Demo API key
   - `BINANCE_API_SECRET=` your Demo secret
   - `DASHBOARD_TOKEN=` the random string from `openssl` above
   - leave `BINANCE_MODE=demo`
4. Save and close. Never paste the key or secret anywhere else (chat, email, GitHub).

## 4. Upload to the NAS

1. DSM → **File Station** → open the `docker` shared folder → **Create → Create folder** → `binance-trading-bot`.
2. Open that folder → **Upload → Upload - Skip** and select **everything inside** `binance-trading-bot-main`
   (folders `bot`, `dashboard`, files `Dockerfile`, `docker-compose.yml`, `requirements.txt`, `run.py`, ...).
   Folders: use drag and drop from Finder into File Station.
3. Upload `.env` too. In the Mac file picker press **Cmd + Shift + .** to show hidden files so you can select it.
   Check that `/docker/binance-trading-bot/.env` exists.

## 5. Start it

1. DSM → **Container Manager → Project → Create**.
2. Project name: `binance-trading-bot`. Path: `/docker/binance-trading-bot`.
   Source: **Use existing docker-compose.yml**.
3. **Next**, skip the Web Station page, **Next → Done**. Container Manager builds the image (2–5 minutes the first
   time) and starts it.
4. **Container** tab: `binance-trading-bot` should show **Running** (and later *healthy*).

## 6. Open the dashboard

On any device on your home network: **http://192.168.1.96:8080**. Enter the `DASHBOARD_TOKEN` when asked.
Within a minute the event log should say *Bot started in DEMO mode*. The equity chart fills in over the next hours;
the first trade only happens when a trend signal appears on a closed 4h candle, which can take days.

## Keep it on your home network only

- **Never** add a port-forward for 8080 on your router, and don't publish it through QuickConnect or a reverse proxy.
- The dashboard needs the token for every data request and for the on/off and kill buttons.
- Want to check it from outside? Use a VPN into your home network (e.g. Synology VPN Server or Tailscale) instead.

## Everyday use

| Task | How |
|---|---|
| See logs | Container Manager → **Container** → `binance-trading-bot` → **Log** |
| Pause new trades | Dashboard → **Turn bot off** (stop-losses on Binance stay active) |
| Close everything | Dashboard → **Kill switch** |
| Stop the container | Container Manager → **Project** → select → **Stop** |
| Update to new code | Download the new ZIP, upload/overwrite the files (keep `.env`), then **Project → Action → Build** and start it again. Trade history is kept in the `bot-state` volume. |
| Change settings | Edit `.env` (DSM **Text Editor** package or re-upload), then stop and start the project |

## Troubleshooting

- *"bot not running"* on the dashboard: look at the container log. A typo in the key shows as `Exchange error ... -2014/-2015`.
- *Cannot reach Binance yet* in the events: the NAS has no internet yet, the bot retries every minute.
- Dashboard doesn't load: check the container is running and that nothing else on the NAS uses port 8080
  (then change the left number in `docker-compose.yml`, e.g. `"8090:8080"`).
