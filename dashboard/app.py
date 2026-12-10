"""Dashboard API + page. Reads the same SQLite file the bot writes."""
import hmac
import time
from pathlib import Path

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from bot import settings as bot_settings
from bot.config import Settings
from bot.store import Store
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
}
COOKIE = "bot_session"


MAX_COINS = 10


def _show(key, v):
    if key == "market":
        return "Futures" if v == "futures" else "Spot"
    if key == "allow_short":
        return "ja" if v else "nein"
    if key == "leverage":
        return f"{v}x"
    if isinstance(v, float):
        return f"{v * 100:g} %"
    return str(v)


def create_app(cfg: Settings, store: Store, price_fn=None, ex=None, updater=None, engine=None) -> FastAPI:
    app = FastAPI(title="Trading bot dashboard", docs_url=None, redoc_url=None)
    bot_settings.remember_env(cfg)

    def client():
        """The bot's current Binance client (it changes when the market is switched)."""
        return engine.ex if engine is not None else ex

    def price(symbol):
        if price_fn and engine is None:
            return price_fn(symbol)
        return client().price(symbol)

    def ok(token: str) -> bool:
        return hmac.compare_digest(token or "", cfg.dashboard_token)

    def auth(x_token: str = Header(default=""), bot_session: str = Cookie(default="")):
        if cfg.dashboard_token and not (ok(x_token) or ok(bot_session)):
            raise HTTPException(401, "bad token")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return PAGE

    for route, (file, media) in STATIC.items():
        app.add_api_route(f"/{route}", (lambda f=file, m=media: FileResponse(HERE / f, media_type=m,
                          headers={"Cache-Control": "public, max-age=86400"})), methods=["GET"])

    class Login(BaseModel):
        token: str

    @app.post("/api/login")
    def login(body: Login, response: Response):
        """Remember this device for a year (httpOnly cookie, survives browser restarts)."""
        if cfg.dashboard_token and not ok(body.token):
            time.sleep(1)  # slow down guessing
            raise HTTPException(401, "bad token")
        response.set_cookie(COOKIE, body.token, max_age=365 * 86400, httponly=True, samesite="strict")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/status", dependencies=[Depends(auth)])
    def status():
        positions = []
        for s, p in store.positions().items():
            try:
                px = price(s) if client() is not None or price_fn else p["entry"]
            except Exception:
                px = p["entry"]
            side = p.get("side") or "long"
            if side == "short":   # futures short: profit when the price falls
                upnl = (p["entry"] - px) * p["qty"] - max(0.0, p["cost"] - p["qty"] * p["entry"])
            else:
                upnl = p["qty"] * px - p["cost"]
            positions.append(p | {"side": side, "price": px, "value": p["qty"] * px, "upnl": upnl,
                                  "upnl_pct": upnl / p["cost"] * 100 if p["cost"] else 0})
        sells = store.q("SELECT pnl FROM trades WHERE pnl IS NOT NULL")   # closed trades, long or short
        wins = [t for t in sells if (t["pnl"] or 0) > 0]
        eq = store.get("last_equity", 0) or 0
        first = store.q("SELECT equity FROM equity ORDER BY ts LIMIT 1")
        start = first[0]["equity"] if first else eq
        day_start = store.get("day_start_equity") or eq
        hb = store.get("heartbeat")
        return {
            "version": __version__, "mode": cfg.mode, "symbols": store.get("symbols") or cfg.symbols, "interval": cfg.interval,
            "enabled": bool(store.get("enabled")), "paused_reason": store.get("paused_reason"),
            "heartbeat_age": time.time() - hb if hb else None,
            "equity": eq, "start_equity": start, "total_pnl": eq - start,
            "day_pnl": eq - day_start, "realized_pnl": sum(t["pnl"] or 0 for t in sells),
            "closed_trades": len(sells), "win_rate": len(wins) / len(sells) * 100 if sells else None,
            "peak_equity": store.get("peak_equity") or eq,
            "positions": positions,
            "account": store.get("account"), "market": store.get("market") or {},
            "connection": store.get("connection"), "max_capital": cfg.max_capital,
            "quote_asset": cfg.quote_asset,
            "market_type": cfg.market, "leverage": cfg.leverage if cfg.futures else 1, "shorts": cfg.shorts,
            "limits": vars(cfg.risk),
            "settings": bot_settings.effective(cfg, store), "active": bot_settings.current(cfg),
            "env_settings": cfg.env_defaults,
            "settings_saved": store.get("settings") or {},
        }

    @app.get("/api/equity", dependencies=[Depends(auth)])
    def equity(limit: int = 5000):
        rows = store.q("SELECT ts, equity FROM equity ORDER BY ts DESC LIMIT ?", (limit,))
        return rows[::-1]

    @app.get("/api/trades", dependencies=[Depends(auth)])
    def trades(limit: int = 200):
        return store.q("SELECT * FROM trades ORDER BY ts DESC LIMIT ?", (limit,))

    @app.get("/api/events", dependencies=[Depends(auth)])
    def events(limit: int = 100):
        return store.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    @app.get("/api/pairs", dependencies=[Depends(auth)])
    def pairs():
        """Tradable spot pairs against the quote asset, for the coin picker."""
        if client() is None:
            return []
        try:
            return sorted(client().spot_pairs(cfg.quote_asset))
        except Exception as e:
            raise HTTPException(502, f"Binance nicht erreichbar: {e}")

    class Symbols(BaseModel):
        symbols: list[str]

    @app.post("/api/symbols", dependencies=[Depends(auth)])
    def set_symbols(body: Symbols):
        wanted = list(dict.fromkeys(s.strip().upper() for s in body.symbols if s.strip()))
        if not wanted:
            raise HTTPException(400, "Mindestens ein Coin nötig.")
        if len(wanted) > MAX_COINS:
            raise HTTPException(400, f"Höchstens {MAX_COINS} Coins.")
        if client() is not None:
            valid = client().spot_pairs(cfg.quote_asset)
            bad = [s for s in wanted if s not in valid]
            if bad:
                raise HTTPException(400, f"Bei Binance nicht handelbar gegen {cfg.quote_asset}: {', '.join(bad)}")
        elif any(not s.endswith(cfg.quote_asset) for s in wanted):
            raise HTTPException(400, f"Nur Paare gegen {cfg.quote_asset}.")
        old = store.get("symbols") or cfg.symbols
        store.set("symbols", wanted)
        store.log(f"Coins im Dashboard geändert: {', '.join(old)} → {', '.join(wanted)}")
        return {"symbols": wanted}

    @app.post("/api/settings", dependencies=[Depends(auth)])
    def save_settings(body: dict):
        try:
            new = bot_settings.validate(body)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if "market" in new and new["market"] != bot_settings.effective(cfg, store)["market"] and store.positions():
            raise HTTPException(409, "Umschalten geht erst, wenn keine Position mehr offen ist "
                                     "(warten, bis der Bot verkauft hat, oder Notstopp).")
        old = bot_settings.effective(cfg, store)
        store.set("settings", (store.get("settings") or {}) | new)
        if engine is None:             # dashboard-only: nothing else will apply it
            bot_settings.apply(cfg, store)
        changes = [f"{bot_settings.LABELS[k]} {_show(k, old[k])} → {_show(k, v)}" for k, v in new.items() if old[k] != v]
        if changes:
            store.log("Einstellungen im Dashboard geändert: " + ", ".join(changes))
        return {"settings": bot_settings.effective(cfg, store)}

    @app.delete("/api/settings", dependencies=[Depends(auth)])
    def reset_settings():
        if cfg.env_defaults["market"] != bot_settings.effective(cfg, store)["market"] and store.positions():
            raise HTTPException(409, "Umschalten geht erst, wenn keine Position mehr offen ist.")
        store.set("settings", {})
        if engine is None:
            bot_settings.apply(cfg, store)
        store.log("Einstellungen auf die Werte aus der .env zurückgesetzt.")
        return {"settings": bot_settings.effective(cfg, store)}

    @app.get("/api/update", dependencies=[Depends(auth)])
    def update_check(force: bool = False):
        if updater is None:
            return {"configured": False, "installed": {"sha": None}, "status": store.get("update_status")}
        try:
            info = updater.check(force=force)
        except Exception as e:
            info = {"configured": True, "error": str(e), "installed": updater.installed()}
        return info | {"status": store.get("update_status")}

    @app.post("/api/update", dependencies=[Depends(auth)])
    def update_install():
        if updater is None or not updater.configured:
            raise HTTPException(400, "GITHUB_TOKEN fehlt in der .env.")
        try:
            updater.install_async()
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        store.log("Update im Dashboard gestartet.")
        return {"ok": True}

    class Toggle(BaseModel):
        enabled: bool

    @app.post("/api/bot", dependencies=[Depends(auth)])
    def toggle(body: Toggle):
        store.set("enabled", body.enabled)
        if body.enabled:
            store.set("peak_equity", store.get("last_equity"))  # fresh drawdown baseline
        store.log(f"Bot im Dashboard {'gestartet' if body.enabled else 'pausiert'}.")
        return {"enabled": body.enabled}

    @app.post("/api/kill", dependencies=[Depends(auth)])
    def kill():
        store.set("kill_requested", True)
        store.log("Notstopp im Dashboard gedrückt.", "warn")
        return {"ok": True}

    return app
