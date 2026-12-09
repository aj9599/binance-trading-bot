"""Dashboard API + page. Reads the same SQLite file the bot writes."""
import time
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from bot.config import Settings
from bot.store import Store

PAGE = (Path(__file__).parent / "index.html").read_text()


def create_app(cfg: Settings, store: Store, price_fn=None) -> FastAPI:
    app = FastAPI(title="Trading bot dashboard", docs_url=None, redoc_url=None)

    def auth(x_token: str = Header(default="")):
        if cfg.dashboard_token and x_token != cfg.dashboard_token:
            raise HTTPException(401, "bad token")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return PAGE

    @app.get("/api/status", dependencies=[Depends(auth)])
    def status():
        positions = []
        for s, p in store.positions().items():
            try:
                px = price_fn(s) if price_fn else p["entry"]
            except Exception:
                px = p["entry"]
            positions.append(p | {"price": px, "value": p["qty"] * px,
                                  "upnl": p["qty"] * px - p["cost"],
                                  "upnl_pct": (p["qty"] * px / p["cost"] - 1) * 100 if p["cost"] else 0})
        sells = store.q("SELECT pnl FROM trades WHERE side='SELL'")
        wins = [t for t in sells if (t["pnl"] or 0) > 0]
        eq = store.get("last_equity", 0) or 0
        first = store.q("SELECT equity FROM equity ORDER BY ts LIMIT 1")
        start = first[0]["equity"] if first else eq
        day_start = store.get("day_start_equity", eq) or eq
        hb = store.get("heartbeat")
        return {
            "mode": cfg.mode, "symbols": cfg.symbols, "interval": cfg.interval,
            "enabled": bool(store.get("enabled")), "paused_reason": store.get("paused_reason"),
            "heartbeat_age": time.time() - hb if hb else None,
            "equity": eq, "start_equity": start, "total_pnl": eq - start,
            "day_pnl": eq - day_start, "realized_pnl": sum(t["pnl"] or 0 for t in sells),
            "closed_trades": len(sells), "win_rate": len(wins) / len(sells) * 100 if sells else None,
            "peak_equity": store.get("peak_equity", eq),
            "positions": positions,
            "account": store.get("account"), "market": store.get("market") or {},
            "connection": store.get("connection"), "max_capital": cfg.max_capital,
            "quote_asset": cfg.quote_asset,
            "limits": vars(cfg.risk),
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

    class Toggle(BaseModel):
        enabled: bool

    @app.post("/api/bot", dependencies=[Depends(auth)])
    def toggle(body: Toggle):
        store.set("enabled", body.enabled)
        if body.enabled:
            store.set("peak_equity", store.get("last_equity"))  # fresh drawdown baseline
        store.log(f"Bot {'enabled' if body.enabled else 'disabled'} from dashboard.")
        return {"enabled": body.enabled}

    @app.post("/api/kill", dependencies=[Depends(auth)])
    def kill():
        store.set("kill_requested", True)
        store.log("Kill switch pressed on dashboard.", "warn")
        return {"ok": True}

    return app
