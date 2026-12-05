from __future__ import annotations

import pandas as pd

from autotrader.strategies.base import Strategy


class SmaCrossover(Strategy):
    """Long while the fast simple moving average is above the slow one, flat otherwise."""

    name = "sma_crossover"

    def __init__(self, fast: int = 20, slow: int = 50):
        if fast <= 0 or slow <= 0 or fast >= slow:
            raise ValueError("sma_crossover needs 0 < fast < slow")
        self.fast, self.slow = int(fast), int(slow)

    @property
    def warmup(self) -> int:
        return self.slow

    def target(self, bars: pd.DataFrame) -> pd.Series:
        close = bars["Close"]
        fast = close.rolling(self.fast).mean()
        slow = close.rolling(self.slow).mean()
        sig = (fast > slow).astype(float)
        sig[slow.isna()] = 0.0
        return sig
