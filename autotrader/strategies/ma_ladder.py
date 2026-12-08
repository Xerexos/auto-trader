from __future__ import annotations

import pandas as pd

from autotrader.strategies.base import Param, Strategy, check_range


class MaLadder(Strategy):
    """Split the allocation into three parts, each held while the price is above its
    own moving average (50, 150 and 200 days by default). Exits and re-entries happen
    a third at a time, so it steps out of declines gradually."""

    name = "ma_ladder"
    label = "Moving-average ladder (3 parts)"
    description = ("Splits each stock's allocation into thirds. Each third is held while the price is above "
                   "its own average (50, 150 and 200 days) and moved to cash when it closes below. "
                   "Few trades; aims for near buy-and-hold returns with smaller drops.")
    PARAMS = (
        Param("ladder_fast", "First third: average (days)", 50, 5, 120),
        Param("ladder_mid", "Second third: average (days)", 150, 10, 250),
        Param("ladder_slow", "Last third: average (days)", 200, 20, 300),
    )

    def __init__(self, ladder_fast: int = 50, ladder_mid: int = 150, ladder_slow: int = 200):
        f, m, s = self.PARAMS
        self.ladder_fast = check_range(f, ladder_fast)
        self.ladder_mid = check_range(m, ladder_mid)
        self.ladder_slow = check_range(s, ladder_slow)
        if not self.ladder_fast < self.ladder_mid < self.ladder_slow:
            raise ValueError("The three averages must increase: first < second < last")

    @property
    def warmup(self) -> int:
        return self.ladder_slow

    def target(self, bars: pd.DataFrame) -> pd.Series:
        close = bars["Close"]
        parts = []
        for n in (self.ladder_fast, self.ladder_mid, self.ladder_slow):
            avg = close.rolling(n).mean()
            parts.append(((close > avg) & avg.notna()).astype(float))
        return sum(parts) / 3.0
