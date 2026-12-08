from __future__ import annotations

import pandas as pd

from autotrader.strategies.base import Param, Strategy, check_range


class SmaCrossover(Strategy):
    """Long while the fast simple moving average is above the slow one, flat otherwise."""

    name = "sma_crossover"
    label = "Moving-average crossover"
    description = "Hold while the fast average price is above the slow average; sell when it drops below."
    PARAMS = (
        Param("fast", "Fast average (days)", 20, 2, 150),
        Param("slow", "Slow average (days)", 50, 5, 300),
    )

    def __init__(self, fast: int = 20, slow: int = 50):
        self.fast = check_range(self.PARAMS[0], fast)
        self.slow = check_range(self.PARAMS[1], slow)
        if self.fast >= self.slow:
            raise ValueError("Fast average must be shorter than slow average")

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
