"""Dashboard API + page. Reads the same SQLite file the bot writes."""
import hashlib
import hmac
import secrets
import time
from pathlib import Path

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from bot import areas, settings as bot_settings
from bot.config import Settings
from bot.store import Store
from bot.strategy import add_indicators
from bot.version import __version__

HERE = Path(__file__).parent
PAGE = (HERE / "index.html").read_text()
STATIC = {  # path -> (file, media type)
    "favicon.svg": ("static/icon.svg", "image/svg+xml"),
    "favicon.ico": ("static/icon-32.png", "image/png"),
    "apple-touch-icon.png": ("static/icon-180.png", "image/png"),
    "icon-192.png": ("static/icon-192.png", "image/png"),
    "icon-512.png": ("static/icon-512.png", "image/png"),
    "manifest.webmanifest": ("static/manifest.webmanifest", "application/manifest+json"),
    "icon-maskable-512.png": ("static/icon-maskable-512.png", "image/png"),
}
COOKIE = "bot_session"
SESSION_DAYS = 365
LOGIN_TRIES, LOGIN_WINDOW = 5, 15 * 60   # wrong logins per IP within 15 minutes before it is blocked


MAX_COINS = 10
WITHDRAW_MINUTES = 30   # after releasing set-aside profit: no new trades, loss limits follow the balance


def _show(key, v):
    if key == "allow_short":
        return "ja" if v else "nein"
    if key == "leverage":
        return f"{v}x"
    if key == "max_capital":
        return "alles" if not v else f"{v:g} USDT"
    if isinstance(v, float):
        return f"{v * 100:g} %"
    return str(v)


def _upnl(p, px):
    if (p.get("side") or "long") == "short":   # futures short: profit when the price falls
        return (p["entry"] - px) * p["qty"] - max(0.0, p["cost"] - p["qty"] * p["entry"])
    return p["qty"] * px - p["cost"]


def create_app(cfg: Settings, stores, price_fn=None, ex=None, updater=None, engines=None, cfgs=None,
               scanner=None) -> FastAPI:
    """stores/engines/cfgs: one per area ("spot", "futures"). A single Store is treated as
    the area named by cfg.market (used by small tests and dashboard-only runs)."""
    app = FastAPI(title="Trading bot dashboard", docs_url=None, redoc_url=None)
    if isinstance(stores, Store):
        stores = {cfg.market: stores}
    engines = engines or {}
    cfgs = dict(cfgs or {})
    for m in stores:
        if m not in cfgs:
            cfgs[m] = engines[m].cfg if m in engines else areas.area_cfg(cfg, m)
            if m not in engines:
                bot_settings.apply(cfgs[m], stores[m])
        bot_settings.remember_env(cfgs[m])
    main = stores.get("spot") or next(iter(stores.values()))   # update status lives here
    MKTS = [m for m in areas.MARKETS if m in stores]

    def market_of(m: str | None) -> str:
        m = (m or MKTS[0]).lower()
        if m not in stores:
            raise HTTPException(400, "Unbekannter Bereich (spot oder futures).")
        return m

    def client(m):
        if m in engines:
            return engines[m].ex
        return ex if m == cfg.market else None

    price_cache: dict = {}

    def price(m, symbol, max_age=10):
        """Live price, shared for 10 s: several open dashboards don't multiply Binance requests."""
        hit = price_cache.get((m, symbol))
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        px = price_fn(symbol) if price_fn and m not in engines else client(m).price(symbol)
        price_cache[(m, symbol)] = (time.time(), px)
        return px

    def symbols(m):
        s = stores[m].get("symbols")
        return cfgs[m].symbols if s is None else s

    def active(m):
        a = stores[m].get("active")
        return (m == cfg.market) if a is None else bool(a)

    def in_use(m):
        """Area that counts for totals: switched on, or still holding a position."""
        return active(m) or bool(stores[m].positions())

    def ok(token: str) -> bool:
        return hmac.compare_digest(token or "", cfg.dashboard_token)

    # --- login sessions: the cookie holds a random session id, never the token itself ----------
    main_store = stores.get("spot") or next(iter(stores.values()))
    token_fp = hashlib.sha256(("fp:" + (cfg.dashboard_token or "")).encode()).hexdigest()[:16]
    failed: dict[str, list] = {}

    def _h(sid):
        return hashlib.sha256(sid.encode()).hexdigest()

    def sessions() -> dict:
        s = main_store.get("sessions") or {}
        return {k: v for k, v in s.items() if v.get("exp", 0) > time.time() and v.get("fp") == token_fp}

    def new_session(response: Response):
        sid = secrets.token_urlsafe(32)
        s = sessions()
        s[_h(sid)] = {"exp": time.time() + SESSION_DAYS * 86400, "fp": token_fp, "created": time.time()}
        main_store.set("sessions", s)
        response.set_cookie(COOKIE, sid, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict")

    def valid_session(sid: str) -> bool:
        return bool(sid) and _h(sid) in sessions()

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    def locked(ip) -> bool:
        failed[ip] = [t for t in failed.get(ip, []) if time.time() - t < LOGIN_WINDOW]
        return len(failed[ip]) >= LOGIN_TRIES

    def auth(request: Request, response: Response, x_token: str = Header(default=""),
             bot_session: str = Cookie(default="")):
        if not cfg.dashboard_token or valid_session(bot_session):
            return
        ip = client_ip(request)
        guessing = x_token or (bot_session and not valid_session(bot_session))
        if guessing and locked(ip):      # the same lock as the login form: no guessing via header or cookie
            raise HTTPException(429, "Zu viele falsche Versuche. Bitte 15 Minuten warten.")
        if ok(x_token):
            return
        if ok(bot_session):        # cookie from before 2.6.0 held the token: swap it for a session
            new_session(response)
            return
        if x_token or (bot_session and len(bot_session) < 40):   # wrong token (sessions are 43 chars)
            failed.setdefault(ip, []).append(time.time())
        raise HTTPException(401, "bad token")

    @app.get("/sw.js")
    def service_worker():
        # served from the root so it may handle the whole page; never cached, so updates reach the phone
        return FileResponse(HERE / "static/sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @app.get("/healthz")
    def healthz():
        """For Docker's HEALTHCHECK (no login, no details beyond ages in seconds)."""
        from bot import watchdog
        s = watchdog.status(engines, stores)
        return JSONResponse(s, status_code=200 if s["ok"] else 503)

    @app.get("/", response_class=HTMLResponse)
    def index():
        # no-cache: the iPhone home-screen app must not keep an old page after an update
        return HTMLResponse(PAGE, headers={"Cache-Control": "no-cache"})

    for route, (file, media) in STATIC.items():
        app.add_api_route(f"/{route}", (lambda f=file, m=media: FileResponse(HERE / f, media_type=m,
                          headers={"Cache-Control": "public, max-age=86400"})), methods=["GET"])

    class Login(BaseModel):
        token: str

    @app.post("/api/login")
    def login(body: Login, request: Request, response: Response):
        """Remember this device for a year (httpOnly cookie with a random session id)."""
        ip = client_ip(request)
        if locked(ip):
            raise HTTPException(429, "Zu viele falsche Versuche. Bitte 15 Minuten warten.")
        if cfg.dashboard_token and not ok(body.token):
            failed.setdefault(ip, []).append(time.time())
            time.sleep(1)  # slow down guessing
            raise HTTPException(401, "bad token")
        failed.pop(ip, None)
        new_session(response)
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response, bot_session: str = Cookie(default="")):
        s = sessions()
        if bot_session and s.pop(_h(bot_session), None):
            main_store.set("sessions", s)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    def area_status(m):
        c, st = cfgs[m], stores[m]
        positions = []
        for s, p in st.positions().items():
            try:
                px = price(m, s) if client(m) is not None or price_fn else p["entry"]
            except Exception:
                px = p["entry"]
            upnl = _upnl(p, px)
            positions.append(p | {"side": p.get("side") or "long", "market": m, "price": px,
                                  "value": p["qty"] * px, "upnl": upnl,
                                  "upnl_pct": upnl / p["cost"] * 100 if p["cost"] else 0})
        sells = st.q("SELECT pnl FROM trades WHERE pnl IS NOT NULL")   # closed trades, long or short
        wins = [t for t in sells if (t["pnl"] or 0) > 0]
        eq = st.get("last_equity", 0) or 0
        day_start = st.get("day_start_equity") or eq
        realized = sum(t["pnl"] or 0 for t in sells)
        open_pnl = sum(p["upnl"] for p in positions)
        total = realized + open_pnl
        hb = st.get("heartbeat")
        return {
            "market_type": m, "name": areas.NAMES[m], "active": active(m), "in_use": in_use(m),
            "symbols": symbols(m),
            "enabled": bool(st.get("enabled")), "paused_reason": st.get("paused_reason"),
            "heartbeat_age": time.time() - hb if hb else None,
            # total = what the bot's trades made (closed + open), so changing the budget or moving
            # money between wallets is not shown as a gain or a loss
            "equity": eq, "start_equity": eq - total, "total_pnl": total, "open_pnl": open_pnl,
            "day_pnl": eq - day_start, "realized_pnl": realized,
            "closed_trades": len(sells), "wins": len(wins),
            "win_rate": len(wins) / len(sells) * 100 if sells else None,
            "peak_equity": st.get("peak_equity") or eq,
            "positions": positions,
            "account": st.get("account"), "market": st.get("market") or {},
            "connection": st.get("connection"), "max_capital": c.max_capital,
            # Gewinn beiseitelegen: set-aside profit (not traded) and the pot it leaves (fixed capital only)
            "reserved": max(0.0, st.get("reserved") or 0.0), "profit_out_pct": c.profit_out_pct,
            "pot": max(0.0, c.max_capital + ((st.get("pot_extra") or 0.0) if st.get("pot_base") == c.max_capital else 0.0))
            if c.max_capital > 0 else None,
            "withdraw_until": st.get("withdraw_until"),
            "leverage": c.leverage if c.futures else 1, "shorts": c.shorts,
            "limits": vars(c.risk),
            "settings": bot_settings.effective(c, st), "applied": bot_settings.current(c),
            "env_settings": c.env_defaults, "settings_saved": st.get("settings") or {},
        }

    @app.get("/api/status", dependencies=[Depends(auth)])
    def status():
        mk = {m: area_status(m) for m in MKTS}
        used = [a for a in mk.values() if a["in_use"]]
        closed = sum(a["closed_trades"] for a in mk.values())
        wins = sum(a["wins"] for a in mk.values())
        conns = [a["connection"] for a in used if a["connection"]]
        ages = [a["heartbeat_age"] for a in mk.values() if a["heartbeat_age"] is not None]
        tot = lambda k: sum(a[k] for a in used)
        return {
            "version": __version__, "mode": cfg.mode, "interval": cfg.interval, "quote_asset": cfg.quote_asset,
            "enabled": all(a["enabled"] for a in used) if used else bool(main.get("enabled")),
            "paused_reason": next((a["paused_reason"] for a in used if a["paused_reason"]), None),
            "heartbeat_age": min(ages) if ages else None,
            "connection": next((c for c in conns if not c.get("ok")), conns[0] if conns else None),
            "equity": tot("equity"), "start_equity": tot("start_equity"), "total_pnl": tot("total_pnl"),
            "open_pnl": tot("open_pnl"), "day_pnl": tot("day_pnl"),
            "realized_pnl": sum(a["realized_pnl"] for a in mk.values()),
            "closed_trades": closed, "win_rate": wins / closed * 100 if closed else None,
            "positions": [p for a in mk.values() for p in a["positions"]],
            "markets": mk,
            # change markers: the page fetches trades/events only when these move
            "latest": {t: ",".join(f"{m}:{stores[m].q(f'SELECT MAX(id) AS i FROM {t}')[0]['i'] or 0}" for m in stores)
                       for t in ("trades", "events")},
        }

    @app.get("/api/equity", dependencies=[Depends(auth)])
    def equity(market: str = "all", hours: float = 0, points: int = 600):
        """Equity over the last `hours` (0 = everything) for one area, or the sum of the areas in use.

        The bot stores a value every ~30 s, so the rows are thinned to about `points` buckets
        (last value per bucket). `first_ts` is the oldest value stored, so the chart can say
        when there is less history than the chosen range.
        """
        now = time.time()
        mkts = [market_of(market)] if market != "all" else [m for m in MKTS if in_use(m)]
        firsts = [r["t"] for m in mkts for r in stores[m].q("SELECT MIN(ts) AS t FROM equity") if r["t"]]
        first = min(firsts) if firsts else None
        since = now - hours * 3600 if hours > 0 else (first or now)
        start = max(since, first or since)
        bucket = max(1.0, (now - start) / max(10, min(points, 5000)))
        series, seed = [], {}
        for m in mkts:
            before = stores[m].q("SELECT equity FROM equity WHERE ts < ? ORDER BY ts DESC LIMIT 1", (since,))
            if before:
                seed[m] = before[0]["equity"]   # carried forward so the "all" sum doesn't dip at the start
            # SQLite returns the row of MAX(ts) for the bare column: the last value in each bucket
            series += [(r["ts"], m, r["equity"]) for r in stores[m].q(
                "SELECT MAX(ts) AS ts, equity FROM equity WHERE ts >= ? GROUP BY CAST(ts / ? AS INTEGER) ORDER BY ts",
                (since, bucket))]
        last, rows = dict(seed), []
        for ts, m, e in sorted(series):
            last[m] = e
            rows.append({"ts": ts, "equity": sum(last.values())})
        return {"rows": rows, "first_ts": first, "since": since if hours > 0 else None, "now": now}

    def merged(sql_tail, limit):
        rows = [r | {"market": m} for m in MKTS for r in stores[m].q(sql_tail, (limit,))]
        return sorted(rows, key=lambda r: -r["ts"])[:limit]

    @app.get("/api/trades", dependencies=[Depends(auth)])
    def trades(limit: int = 200):
        return merged("SELECT * FROM trades ORDER BY ts DESC LIMIT ?", limit)

    @app.get("/api/events", dependencies=[Depends(auth)])
    def events(limit: int = 100):
        return merged("SELECT * FROM events ORDER BY id DESC LIMIT ?", limit)

    candle_cache = {}

    @app.get("/api/candles", dependencies=[Depends(auth)])
    def candles(symbol: str, market: str = None, limit: int = 150):
        """Candles with the bot's EMA lines, its signals and its own trades, for the chart per coin."""
        m = market_of(market)
        symbol, limit = symbol.upper(), max(30, min(limit, 400))
        key = (m, symbol)
        hit = candle_cache.get(key)
        if hit and time.time() - hit[0] < 60:
            df = hit[1]
        else:
            if client(m) is None:
                raise HTTPException(503, "Keine Verbindung zu Binance.")
            try:
                df = add_indicators(client(m).klines(symbol, cfg.interval, 500), cfgs[m].strategy)
            except Exception as e:
                raise HTTPException(502, f"Kerzen nicht lesbar: {e}")
            candle_cache[key] = (time.time(), df)
        d = df.tail(limit)
        shorts = cfgs[m].shorts
        rows = [{"t": r.time.timestamp(), "o": r.open, "h": r.high, "l": r.low, "c": r.close,
                 "f": r.ema_fast, "s": r.ema_slow, "tr": r.ema_trend,
                 "sig": "long" if r.entry_signal else "short" if shorts and r.short_signal else None}
                for r in d.itertuples()]
        t0 = rows[0]["t"] if rows else 0
        trades = stores[m].q("SELECT side, price, pnl, reason, ts FROM trades WHERE symbol=? AND ts>=? ORDER BY ts",
                             (symbol, t0))
        p = stores[m].positions().get(symbol)
        sp = cfgs[m].strategy
        return {"symbol": symbol, "market": m, "interval": cfg.interval, "candles": rows, "trades": trades,
                "position": {"side": p.get("side") or "long", "entry": p["entry"], "stop": p["stop"]} if p else None,
                "labels": {"fast": f"EMA{sp.fast}", "slow": f"EMA{sp.slow}", "trend": f"EMA{sp.trend}"}}

    @app.get("/api/pairs", dependencies=[Depends(auth)])
    def pairs(market: str = None):
        """Tradable pairs against the quote asset in this area, for the coin picker."""
        m = market_of(market)
        if client(m) is None:
            return []
        try:
            return sorted(client(m).spot_pairs(cfg.quote_asset))
        except Exception as e:
            raise HTTPException(502, f"Binance nicht erreichbar: {e}")

    class Symbols(BaseModel):
        symbols: list[str]
        market: str | None = None

    @app.post("/api/symbols", dependencies=[Depends(auth)])
    def set_symbols(body: Symbols):
        m = market_of(body.market)
        wanted = list(dict.fromkeys(s.strip().upper() for s in body.symbols if s.strip()))
        if not wanted and active(m):
            raise HTTPException(400, "Mindestens ein Coin nötig, solange der Bereich eingeschaltet ist.")
        if len(wanted) > MAX_COINS:
            raise HTTPException(400, f"Höchstens {MAX_COINS} Coins.")
        for o in MKTS:
            if o == m:
                continue
            taken = [s for s in wanted if s in symbols(o) or s in stores[o].positions()]
            if taken:
                raise HTTPException(400, f"{', '.join(taken)} ist schon im Bereich {areas.NAMES[o]}. "
                                         f"Ein Coin kann nur in einem Bereich sein, sonst wettet der Bot doppelt "
                                         f"(oder gegen sich selbst).")
        if client(m) is not None:
            try:
                valid = client(m).spot_pairs(cfg.quote_asset)
            except Exception as e:
                raise HTTPException(502, f"Binance nicht erreichbar: {e}")
            bad = [s for s in wanted if s not in valid]
            if bad:
                raise HTTPException(400, f"Bei Binance {areas.NAMES[m]} nicht handelbar gegen "
                                         f"{cfg.quote_asset}: {', '.join(bad)}")
        elif any(not s.endswith(cfg.quote_asset) for s in wanted):
            raise HTTPException(400, f"Nur Paare gegen {cfg.quote_asset}.")
        old = symbols(m)
        stores[m].set("symbols", wanted)
        stores[m].log(f"Coins im Dashboard geändert: {', '.join(old) or 'keine'} → {', '.join(wanted) or 'keine'}")
        return {"symbols": wanted, "market": m}

    class AreaToggle(BaseModel):
        market: str
        active: bool

    @app.post("/api/markets", dependencies=[Depends(auth)])
    def toggle_area(body: AreaToggle):
        m = market_of(body.market)
        st = stores[m]
        if body.active and not symbols(m):
            raise HTTPException(400, f"Zuerst Coins für {areas.NAMES[m]} auswählen.")
        if body.active == active(m):
            return {"market": m, "active": body.active}
        st.set("active", body.active)
        if body.active:
            for key in ("peak_equity", "day", "day_start_equity"):   # fresh risk baselines
                st.set(key, None)
            st.log(f"Bereich {areas.NAMES[m]} im Dashboard eingeschaltet.")
        else:
            extra = " Offene Positionen werden weiter mit Stop-Loss verwaltet, bis sie geschlossen sind." \
                if st.positions() else ""
            st.log(f"Bereich {areas.NAMES[m]} im Dashboard ausgeschaltet: keine neuen Trades.{extra}")
        return {"market": m, "active": body.active}

    @app.post("/api/settings", dependencies=[Depends(auth)])
    def save_settings(body: dict, market: str = None):
        m = market_of(market or body.pop("market", None))
        c, st = cfgs[m], stores[m]
        try:
            new = bot_settings.validate(body)
        except ValueError as e:
            raise HTTPException(400, str(e))
        old = bot_settings.effective(c, st)
        st.set("settings", (st.get("settings") or {}) | new)
        if m not in engines:             # dashboard-only: nothing else will apply it
            bot_settings.apply(c, st)
        changes = [f"{bot_settings.LABELS[k]} {_show(k, old[k])} → {_show(k, v)}" for k, v in new.items() if old[k] != v]
        if changes:
            st.log("Einstellungen im Dashboard geändert: " + ", ".join(changes))
        return {"settings": bot_settings.effective(c, st), "market": m}

    @app.delete("/api/reserved", dependencies=[Depends(auth)])
    def reset_reserved(market: str = None):
        """Release the profit set aside (to move it out of the wallet, or to trade it again).

        For the next WITHDRAW_MINUTES the area opens no new trades and the loss limits follow the
        balance, so moving the money out is not mistaken for a loss."""
        m = market_of(market)
        st = stores[m]
        lock = engines[m].busy if m in engines else None
        if lock:
            lock.acquire()
        try:
            old = max(0.0, st.get("reserved") or 0.0)
            st.set("reserved", 0.0)
            until = time.time() + WITHDRAW_MINUTES * 60
            st.set("withdraw_until", until)
            for key in ("peak_equity", "day", "day_start_equity"):
                st.set(key, None)
        finally:
            if lock:
                lock.release()
        st.log(f"Beiseitegelegter Gewinn ({old:.2f} {cfg.quote_asset}) freigegeben. "
               f"{WITHDRAW_MINUTES} Minuten keine neuen Trades, damit du ihn in Binance abziehen kannst.")
        return {"market": m, "reserved": 0.0, "withdraw_until": until}

    @app.delete("/api/settings", dependencies=[Depends(auth)])
    def reset_settings(market: str = None):
        m = market_of(market)
        c, st = cfgs[m], stores[m]
        st.set("settings", {})
        if m not in engines:
            bot_settings.apply(c, st)
        st.log("Einstellungen auf die Werte aus der .env zurückgesetzt.")
        return {"settings": bot_settings.effective(c, st), "market": m}

    @app.get("/api/scanner", dependencies=[Depends(auth)])
    def scanner_result():
        """All USDT coins with trend, distance to the next EMA cross and futures availability."""
        if scanner is None:
            return {"configured": False}
        return {"configured": True, **(scanner.result() or {}), **scanner.status()}

    @app.post("/api/scanner", dependencies=[Depends(auth)])
    def scanner_start():
        if scanner is None:
            raise HTTPException(400, "Scanner läuft nur zusammen mit dem Bot.")
        if scanner.status()["running"]:
            return {"started": False, "running": True}
        if not scanner.start(force=True):
            raise HTTPException(429, "Der letzte Scan ist erst ein paar Minuten alt. Bitte kurz warten.")
        return {"started": True, "running": True}

    @app.get("/api/update", dependencies=[Depends(auth)])
    def update_check(force: bool = False):
        if updater is None:
            return {"configured": False, "installed": {"sha": None}, "status": main.get("update_status")}
        try:
            info = updater.check(force=force)
        except Exception as e:
            info = {"configured": True, "error": str(e), "installed": updater.installed()}
        return info | {"status": main.get("update_status")}

    @app.delete("/api/update/status", dependencies=[Depends(auth)])
    def update_status_clear():
        """Hide the last update message (the ✕ next to it)."""
        if (main.get("update_status") or {}).get("state") in ("running", "restarting"):
            raise HTTPException(409, "Update läuft gerade.")
        main.set("update_status", None)
        return {"ok": True}

    @app.post("/api/update", dependencies=[Depends(auth)])
    def update_install():
        if updater is None or not updater.configured:
            raise HTTPException(400, "GITHUB_TOKEN fehlt in der .env.")
        try:
            updater.install_async()
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        main.log("Update im Dashboard gestartet.")
        return {"ok": True}

    class Toggle(BaseModel):
        enabled: bool
        market: str | None = None

    @app.post("/api/bot", dependencies=[Depends(auth)])
    def toggle(body: Toggle):
        """Pause/start trading. Without a market: both areas."""
        for m in ([market_of(body.market)] if body.market else MKTS):
            st = stores[m]
            st.set("enabled", body.enabled)
            if body.enabled:
                st.set("peak_equity", st.get("last_equity"))  # fresh drawdown baseline
            st.log(f"Bot im Dashboard {'gestartet' if body.enabled else 'pausiert'}.")
        return {"enabled": body.enabled}

    @app.post("/api/kill", dependencies=[Depends(auth)])
    def kill():
        for m in MKTS:
            if in_use(m):
                stores[m].set("kill_requested", True)
                stores[m].log("Notstopp im Dashboard gedrückt.", "warn")
            else:
                stores[m].set("enabled", False)
        return {"ok": True}

    return app
