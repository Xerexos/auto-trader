from __future__ import annotations

import pandas as pd

from autotrader.strategies.base import Param, Strategy, check_range


class TrendFilter(Strategy):
    """Long while the price is above its long moving average (classically 200 days)."""

    name = "trend_filter"
    label = "200-day trend filter"
    description = ("Hold while the price is above its long-term average; sell when it falls below. "
                   "Few trades. Mainly aims to sit out long declines.")
    PARAMS = (Param("trend_ma", "Average length (days)", 200, 20, 300),)

    def __init__(self, trend_ma: int = 200):
        self.trend_ma = check_range(self.PARAMS[0], trend_ma)

    @property
    def warmup(self) -> int:
        return self.trend_ma

    def target(self, bars: pd.DataFrame) -> pd.Series:
        close = bars["Close"]
        avg = close.rolling(self.trend_ma).mean()
        sig = (close > avg).astype(float)
        sig[avg.isna()] = 0.0
        return sig
