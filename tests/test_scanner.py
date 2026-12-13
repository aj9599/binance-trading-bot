import time

from fastapi.testclient import TestClient

from bot.config import Settings
from bot.scanner import Scanner, base_of_contract, coin_row
from bot.store import Store
from bot.strategy import StrategyParams
from dashboard.app import create_app
from tests.fake_exchange import FakeBinance, synthetic_candles


class Spot:
    def __init__(self):
        self.calls = []
    def spot_pairs(self, quote="USDT"):
        return {"BTCUSDT": "BTC", "SHIBUSDT": "SHIB", "XLMUSDT": "XLM", "USDCUSDT": "USDC", "NEWUSDT": "NEW"}
    def klines(self, symbol, interval, limit=500, end_time=None):
        self.calls.append(symbol)
        n = 100 if symbol == "NEWUSDT" else 499
        return synthetic_candles(900, seed=len(symbol)).tail(n).reset_index(drop=True)
    def _req(self, method, path, params=None):
        return [{"symbol": "BTCUSDT", "quoteVolume": "900000", "priceChangePercent": "-1.5"},
                {"symbol": "SHIBUSDT", "quoteVolume": "5000", "priceChangePercent": "2"}]


class Fut(Spot):
    def _info(self):
        f = lambda n: [{"filterType": "MIN_NOTIONAL", "notional": n}]
        return {"symbols": [
            {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING", "filters": f("100")},
            {"symbol": "1000SHIBUSDT", "baseAsset": "1000SHIB", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING", "filters": f("5")},
            {"symbol": "HYPEUSDT", "baseAsset": "HYPE", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "TRADING", "filters": f("5")},
            {"symbol": "OLDUSDT", "baseAsset": "OLD", "quoteAsset": "USDT", "contractType": "PERPETUAL", "status": "SETTLING", "filters": f("5")},
        ]}
    def _req(self, method, path, params=None):
        return [{"symbol": "HYPEUSDT", "quoteVolume": "70000", "priceChangePercent": "4"},
                {"symbol": "1000SHIBUSDT", "quoteVolume": "123", "priceChangePercent": "2"}]


def scanner(tmp_path):
    return Scanner(Store(str(tmp_path / "s.db")), StrategyParams(), spot=Spot(), futures=Fut(), pause=0)


def test_contract_names():
    assert base_of_contract("1000SHIB") == "SHIB" and base_of_contract("1MBABYDOGE") == "BABYDOGE"
    assert base_of_contract("1INCH") == "1INCH" and base_of_contract("BTC") == "BTC"


def test_scan_covers_spot_and_futures_only_coins(tmp_path):
    sc = scanner(tmp_path)
    sc.scan()
    r = sc.result()
    by = {c["base"]: c for c in r["coins"]}
    assert set(by) == {"BTC", "SHIB", "XLM", "NEW", "HYPE"}          # stablecoin and non-trading contract left out
    assert by["SHIB"]["futures"] == {"symbol": "1000SHIBUSDT", "min_notional": 5.0, "scaled": True}
    assert by["BTC"]["futures"]["min_notional"] == 100 and by["XLM"]["futures"] is None
    assert by["HYPE"]["source"] == "futures" and by["HYPE"]["vol"] == 70000
    assert by["NEW"]["new"] is True and "gap" not in by["NEW"]
    assert [c["base"] for c in r["coins"]][:2] == ["BTC", "HYPE"]     # sorted by 24h volume
    b = by["BTC"]
    assert b["direction"] == ("up" if b["gap"] < 0 else "down") and b["ch24"] == -1.5
    assert r["count"] == 5 and r["failed"] == 0
    assert not sc.due(now=r["updated"] + 60)
    assert sc.due(now=r["updated"] + 5 * 3600)


def test_fresh_signal_detected():
    p = StrategyParams()
    df = synthetic_candles(900)
    from bot.strategy import add_indicators
    d = add_indicators(df, p)
    i = int(d.index[d["entry_signal"]][-1])
    row = coin_row(df.iloc[: i + 1].reset_index(drop=True), p)
    assert row["fresh"] == "long" and row["fresh_time"] == d["time"].iloc[i].timestamp()
    assert row["above_trend"] is True


def test_api(tmp_path):
    cfg = Settings(mode="demo", api_key="x", api_secret="y", symbols=["BTCUSDT"],
                   db_path=str(tmp_path / "d.db"), dashboard_token="")
    st = Store(cfg.db_path)
    ex = FakeBinance(synthetic_candles(900))
    sc = Scanner(st, StrategyParams(), spot=Spot(), futures=Fut(), pause=0)
    c = TestClient(create_app(cfg, st, price_fn=ex.price, ex=ex, scanner=sc))
    assert c.get("/api/scanner").json()["updated"] is None
    assert c.post("/api/scanner").json()["started"] is True
    for _ in range(100):
        if not sc.status()["running"]:
            break
        time.sleep(0.05)
    j = c.get("/api/scanner").json()
    assert j["count"] == 5 and not j["running"]
    assert c.post("/api/scanner").status_code == 429                  # just scanned
    assert TestClient(create_app(cfg, st, price_fn=ex.price, ex=ex)).get("/api/scanner").json() == {"configured": False}


def test_flat_coin_gives_no_nan():
    import json
    df = synthetic_candles(499)
    df[["open", "high", "low", "close"]] = 1.0
    json.dumps(coin_row(df, StrategyParams()), allow_nan=False)
