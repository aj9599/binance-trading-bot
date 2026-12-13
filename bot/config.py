"""Settings come from environment variables (or a local .env file that is never committed)."""
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

from .risk import RiskParams
from .strategy import StrategyParams

load_dotenv()

BASE_URLS = {
    "demo": "https://demo-api.binance.com",   # Binance Spot Demo Mode (fake money)
    "testnet": "https://testnet.binance.vision",
    "live": "https://api.binance.com",
}
FUTURES_URLS = {   # USDⓈ-M futures
    "demo": "https://demo-fapi.binance.com",  # futures demo/testnet (fake money)
    "testnet": "https://demo-fapi.binance.com",
    "live": "https://fapi.binance.com",
}
MAX_LEVERAGE = 5


def _f(name, default):
    return float(os.getenv(name, default))


@dataclass
class Settings:
    mode: str = os.getenv("BINANCE_MODE", "demo").lower()
    # spot = buy/sell coins, long only. futures = USDⓈ-M perpetuals, long and short.
    market: str = os.getenv("MARKET", "spot").lower()
    leverage: int = int(os.getenv("LEVERAGE", "1"))
    allow_short: bool = os.getenv("ALLOW_SHORT", "true").lower() in ("1", "true", "yes", "ja")
    api_key: str = os.getenv("BINANCE_API_KEY", "")
    api_secret: str = os.getenv("BINANCE_API_SECRET", "")
    live_confirmed: bool = os.getenv("LIVE_TRADING_CONFIRMED", "") == "I_ACCEPT_THE_RISK"
    symbols: list = field(default_factory=lambda: os.getenv("SYMBOLS", "BTCUSDT,ETHUSDT").split(","))
    quote_asset: str = os.getenv("QUOTE_ASSET", "USDT")
    interval: str = os.getenv("INTERVAL", "4h")
    loop_seconds: int = int(os.getenv("LOOP_SECONDS", "30"))
    # Cap on how much of the account the bot may use at all (in quote asset). 0 = no cap.
    max_capital: float = _f("MAX_CAPITAL", "0")
    # Share of each winning trade's profit that is set aside and no longer traded (0.6 = 60 %). 0 = all stays in.
    profit_out_pct: float = _f("PROFIT_OUT_PCT", "0")
    db_path: str = os.getenv("DB_PATH", "bot.db")
    dashboard_host: str = os.getenv("DASHBOARD_HOST", "127.0.0.1")
    dashboard_port: int = int(os.getenv("DASHBOARD_PORT", "8080"))
    dashboard_token: str = os.getenv("DASHBOARD_TOKEN", "")
    github_repo: str = os.getenv("GITHUB_REPO", "aj9599/binance-trading-bot")
    github_token: str = os.getenv("GITHUB_TOKEN", "")
    github_branch: str = os.getenv("GITHUB_BRANCH", "main")
    strategy: StrategyParams = field(default_factory=StrategyParams)
    risk: RiskParams = field(default_factory=lambda: RiskParams(
        risk_per_trade=_f("RISK_PER_TRADE", "0.01"),
        max_position_pct=_f("MAX_POSITION_PCT", "0.30"),
        max_open_positions=int(os.getenv("MAX_OPEN_POSITIONS", "2")),
        max_daily_loss_pct=_f("MAX_DAILY_LOSS_PCT", "0.03"),
        max_drawdown_pct=_f("MAX_DRAWDOWN_PCT", "0.15"),
    ))

    @property
    def futures(self) -> bool:
        return self.market == "futures"

    @property
    def shorts(self) -> bool:
        return self.futures and self.allow_short

    @property
    def base_url(self) -> str:
        return (FUTURES_URLS if self.futures else BASE_URLS)[self.mode]

    def validate(self):
        if self.mode not in BASE_URLS:
            raise SystemExit(f"BINANCE_MODE must be one of {list(BASE_URLS)}")
        if self.market not in ("spot", "futures"):
            raise SystemExit("MARKET must be spot or futures")
        if not 1 <= self.leverage <= MAX_LEVERAGE:
            raise SystemExit(f"LEVERAGE must be between 1 and {MAX_LEVERAGE}")
        if not self.api_key or not self.api_secret:
            raise SystemExit("Set BINANCE_API_KEY and BINANCE_API_SECRET (see README).")
        if self.mode == "live" and not self.live_confirmed:
            raise SystemExit("Live mode is locked. Set LIVE_TRADING_CONFIRMED=I_ACCEPT_THE_RISK "
                             "only after backtest + demo results are reviewed.")
        self.validate_dashboard()

    def validate_dashboard(self):
        """Also checked with --dashboard-only: never serve the dashboard to the network without a password."""
        if self.dashboard_host not in ("127.0.0.1", "localhost") and not self.dashboard_token:
            raise SystemExit("Dashboard is exposed beyond localhost: set DASHBOARD_TOKEN.")
