"""Start the bot and the dashboard:  python run.py
Dashboard only (no trading):          python run.py --dashboard-only
"""
import argparse
import threading
from pathlib import Path

import uvicorn

from bot.config import Settings
from bot.engine import Engine
from bot.exchange import Binance
from bot.futures import BinanceFutures
from bot.store import Store
from bot.updater import Updater
from bot.version import __version__
from dashboard.app import create_app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard-only", action="store_true")
    a = ap.parse_args()
    cfg = Settings()
    store = Store(cfg.db_path)
    rolled = Path(__file__).with_name(".rolled_back")
    if rolled.exists():
        store.log("Das letzte Update ist nicht sauber gestartet und wurde automatisch rückgängig gemacht.", "error")
        store.set("update_status", {"state": "error", "text": "Update rückgängig gemacht: die neue Version startete nicht."})
        rolled.unlink()
    elif (store.get("update_status") or {}).get("state") == "restarting":
        store.set("update_status", {"state": "done", "text": f"Version {__version__} erfolgreich installiert."})
    ex, engine = None, None
    if not a.dashboard_only:
        cfg.validate()
        ex = (BinanceFutures if cfg.futures else Binance)(cfg.base_url, cfg.api_key, cfg.api_secret)
        engine = Engine(cfg, store, ex)
        threading.Thread(target=engine.run_forever, daemon=True).start()
    updater = Updater(store, cfg.github_repo, cfg.github_token, cfg.github_branch,
                      trading_lock=engine.busy if engine else None)
    app = create_app(cfg, store, price_fn=ex.price if ex else None, ex=ex, updater=updater)
    print(f"Dashboard: http://{cfg.dashboard_host}:{cfg.dashboard_port}")
    uvicorn.run(app, host=cfg.dashboard_host, port=cfg.dashboard_port, log_level="warning")


if __name__ == "__main__":
    main()
