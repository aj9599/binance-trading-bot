"""Download and load historical candles from data.binance.vision (public, no key)."""
import io
import zipfile
from pathlib import Path

import pandas as pd
import requests

BASE = "https://data.binance.vision/data/spot/monthly/klines"
COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time",
        "quote_volume", "trades", "taker_base", "taker_quote", "ignore"]


def _read_zip(blob: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        with z.open(z.namelist()[0]) as f:
            df = pd.read_csv(f, header=None, names=COLS)
    # Binance switched some files to microsecond timestamps in 2025
    unit = "us" if df["open_time"].iloc[0] > 1e14 else "ms"
    df["time"] = pd.to_datetime(df["open_time"], unit=unit, utc=True)
    return df[["time", "open", "high", "low", "close", "volume"]]


def load(symbol: str, interval: str, start: str, end: str, cache_dir: str = "data") -> pd.DataFrame:
    cache = Path(cache_dir)
    cache.mkdir(exist_ok=True)
    frames = []
    for month in pd.period_range(start, end, freq="M"):
        name = f"{symbol}-{interval}-{month.strftime('%Y-%m')}.zip"
        path = cache / name
        if not path.exists():
            r = requests.get(f"{BASE}/{symbol}/{interval}/{name}", timeout=30)
            if r.status_code != 200:
                continue
            path.write_bytes(r.content)
        frames.append(_read_zip(path.read_bytes()))
    if not frames:
        raise RuntimeError(f"no data for {symbol} {interval}")
    df = pd.concat(frames).drop_duplicates("time").sort_values("time").reset_index(drop=True)
    return df
