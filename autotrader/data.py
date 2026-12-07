"""Market data: Yahoo Finance (default) or local CSV files."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

COLUMNS = ["Open", "High", "Low", "Close", "Volume"]


def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[[c for c in COLUMNS if c in df.columns]].dropna(subset=["Close"])
    df.index = pd.to_datetime(df.index).tz_localize(None)
    return df.sort_index()


def get_history(symbol: str, data_cfg: dict, start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """Daily (or configured interval) OHLCV bars for one symbol."""
    if start is None:
        start = (date.today() - timedelta(days=int(data_cfg.get("lookback_days", 400)))).isoformat()
    source = data_cfg.get("source", "yahoo")
    if source == "csv":
        path = Path(data_cfg.get("csv_dir", "data")) / f"{symbol}.csv"
        df = pd.read_csv(path, index_col=0, parse_dates=True)
        df = _normalize(df)
        df = df[df.index >= pd.Timestamp(start)]
        if end:
            df = df[df.index <= pd.Timestamp(end)]
        return df
    if source == "yahoo":
        import yfinance as yf

        df = yf.download(symbol, start=start, end=end, interval=data_cfg.get("interval", "1d"),
                         auto_adjust=True, progress=False)
        if df is None or df.empty:
            raise RuntimeError(f"No data returned for {symbol} from Yahoo Finance")
        return _normalize(df)
    raise ValueError(f"Unknown data source: {source}")


def get_latest_price(symbol: str, data_cfg: dict) -> float:
    # CSV files may be old/offline data: use their last row rather than "the last 10 days"
    start = "1900-01-01" if data_cfg.get("source") == "csv" else (date.today() - timedelta(days=10)).isoformat()
    df = get_history(symbol, data_cfg, start=start)
    return float(df["Close"].iloc[-1])
