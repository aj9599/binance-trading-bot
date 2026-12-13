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

## Running 24/7

**DSM updates.** An automatic DSM update restarts the NAS and with it the bot (open positions keep their stops on
Binance, but the bot is offline for a few minutes). DSM → **Control Panel → Update & Restore → Update Settings**:
choose **Notify me and let me decide whether to install it** (or only important fixes, with a fixed time such as
Sunday 04:00, when you can look afterwards). After an update, open the dashboard once and check *läuft*.

**Power cuts (UPS).** A small USB UPS (e.g. APC Back-UPS 500–700 VA) keeps NAS **and router** running through short
cuts; without the router the bot can't reach Binance anyway. Connect the UPS by USB, then DSM → **Control Panel →
Hardware & Power → UPS** → **Enable UPS support**, type *Local UPS*, **Time before DiskStation enters Safe Mode**: 5 minutes.
The NAS then shuts down cleanly instead of losing power mid-write. Also enable **Control Panel → Hardware & Power →
General → Restart automatically when power supply issue is fixed**, so it comes back by itself.

**Hung bot.** Since 2.6.0 the bot restarts itself if a trading loop stops coming round for 10 minutes (Docker's
restart policy starts it again). Container Manager shows the container as *unhealthy* while that is the case
(the check is `http://<NAS-IP>:8080/healthz`).

**Phone alarm (optional, not set up).** With `HEALTHCHECK_URL` in `.env` (a free check at healthchecks.io) the bot
pings every 5 minutes while it reaches Binance; if the pings stop, healthchecks.io sends you a message.

**Backups.** The database runs in WAL mode: next to `bot.db` there are `bot.db-wal` and `bot.db-shm`. A backup
must copy all three (Hyper Backup of the volume does), or stop the container first.

## One-click updates (set up once)

After this, new versions are installed with a button on the dashboard: no more stopping containers or deleting images.

1. **Create a read-only GitHub token** (the repo is private, so the NAS needs permission to download it):
   GitHub → your picture → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**
   - Name: `NAS Trading Bot`, Expiration: 1 year
   - Repository access: **Only select repositories** → `binance-trading-bot`
   - Permissions → Repository permissions → **Contents: Read-only** (nothing else)
   - **Generate token** and copy it. Don't paste it into a chat.
2. Add it to `.env` on the NAS: `GITHUB_TOKEN=github_pat_…`
3. Do the manual update **one last time** (upload the new files, delete container and image, Build, Start), so the
   update function is inside the container.

From then on the dashboard shows **⬆ Update** at the top when a new version exists. Open *Software-Update*, read what's
new, press **Update installieren**. The bot downloads the new version from GitHub, checks it, installs it and restarts
(about 30 seconds). Stop-loss orders stay active on Binance meanwhile. If the new version doesn't start, the previous one
is restored automatically.

Since 2.0.1 updates are stored in the `bot-state` volume (`/app/state/releases`), next to the database, and the
program files inside the image are never changed (on the Synology they are not writable by the bot, which broke
the 1.5.0 and 2.0.0 updates). A later manual rebuild with a newer version simply takes over again.

The token can only read this one repository. It can't change code or touch anything else on GitHub.
When it expires, create a new one and replace it in `.env`.

## Switching to futures (long + short)

1. Binance → API Management → edit the key → tick **Enable Futures**. Withdrawals stay off.
2. Binance app → Assets → Transfer → USDT from **Spot** to **USDⓈ-M Futures**.
3. Dashboard → **Einstellungen** → tab **Futures**: choose coins (e.g. SOL, ADA), set "Kapital für den Bot"
   (e.g. 50 USDT), leverage and shorts, then switch the area on. Spot runs at the same time with its own coins
   (e.g. BTC, ETH) and capital. A coin can only be in one area. BTC futures need at least 100 USDT per position.
4. No `.env` change and no restart needed (since 2.0).
5. Positions in the futures wallet on the bot's coins are managed by the bot. Don't trade those coins by hand in the same account.

## Everyday use

| Task | How |
|---|---|
| See logs | Container Manager → **Container** → `binance-trading-bot` → **Log** |
| Pause new trades | Dashboard → **Turn bot off** (stop-losses on Binance stay active) |
| Close everything | Dashboard → **Kill switch** |
| Stop the container | Container Manager → **Project** → select → **Stop** |
| Update to new code | Dashboard → **Software-Update → Update installieren** (after the one-time setup above). Manual way: upload the new files (keep `.env`), stop the project, delete the container and the image, then **Action → Build** and **Start**. Trade history is kept in the `bot-state` volume. |
| Change settings | Edit `.env` (DSM **Text Editor** package or re-upload), then stop and start the project |

## Troubleshooting

- *"bot not running"* on the dashboard: look at the container log. A typo in the key shows as `Exchange error ... -2014/-2015`.
- *Cannot reach Binance yet* in the events: the NAS has no internet yet, the bot retries every minute.
- Dashboard doesn't load: check the container is running and that nothing else on the NAS uses port 8080
  (then change the left number in `docker-compose.yml`, e.g. `"8090:8080"`).
