"""Start the bot and the dashboard:  python run.py
Dashboard only (no trading):          python run.py --dashboard-only
"""
import argparse
import threading

import uvicorn

from bot.config import Settings
from bot.engine import Engine
from bot.exchange import Binance
from bot.store import Store
from dashboard.app import create_app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard-only", action="store_true")
    a = ap.parse_args()
    cfg = Settings()
    store = Store(cfg.db_path)
    ex = None
    if not a.dashboard_only:
        cfg.validate()
        ex = Binance(cfg.base_url, cfg.api_key, cfg.api_secret)
        threading.Thread(target=Engine(cfg, store, ex).run_forever, daemon=True).start()
    app = create_app(cfg, store, price_fn=ex.price if ex else None, ex=ex)
    print(f"Dashboard: http://{cfg.dashboard_host}:{cfg.dashboard_port}")
    uvicorn.run(app, host=cfg.dashboard_host, port=cfg.dashboard_port, log_level="warning")


if __name__ == "__main__":
    main()
