from __future__ import annotations

import numpy as np
import pandas as pd

from autotrader.strategies.base import Param, Strategy, check_range


class Breakout(Strategy):
    """Donchian channel breakout: buy a new N-day high, sell a new M-day low."""

    name = "breakout"
    label = "Breakout (Donchian)"
    description = ("Buy when the price closes above its highest high of the last N days; sell when it closes "
                   "below its lowest low of the last M days. Catches big runs, with many small losses.")
    PARAMS = (
        Param("breakout_high", "Buy on a new high of (days)", 55, 5, 200),
        Param("breakout_low", "Sell on a new low of (days)", 20, 2, 100),
    )

    def __init__(self, breakout_high: int = 55, breakout_low: int = 20):
        self.breakout_high = check_range(self.PARAMS[0], breakout_high)
        self.breakout_low = check_range(self.PARAMS[1], breakout_low)
        if self.breakout_low >= self.breakout_high:
            raise ValueError("The sell window must be shorter than the buy window")

    @property
    def warmup(self) -> int:
        return self.breakout_high + 1

    def target(self, bars: pd.DataFrame) -> pd.Series:
        close = bars["Close"].to_numpy()
        # channels use the PREVIOUS N days, so today's bar is compared against them
        hi = bars["High"].rolling(self.breakout_high).max().shift(1).to_numpy()
        lo = bars["Low"].rolling(self.breakout_low).min().shift(1).to_numpy()
        out = np.zeros(len(close))
        holding = False
        for i in range(len(close)):
            if np.isnan(hi[i]) or np.isnan(lo[i]):
                continue
            if not holding and close[i] > hi[i]:
                holding = True
            elif holding and close[i] < lo[i]:
                holding = False
            out[i] = 1.0 if holding else 0.0
        return pd.Series(out, index=bars.index)
