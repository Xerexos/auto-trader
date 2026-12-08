from __future__ import annotations

import numpy as np
import pandas as pd

from autotrader.strategies.base import Param, Strategy, check_range


def ibs(bars: pd.DataFrame) -> pd.Series:
    """Internal bar strength: where the close sits in the day's range (0 = low, 1 = high)."""
    rng = (bars["High"] - bars["Low"]).replace(0, np.nan)
    return ((bars["Close"] - bars["Low"]) / rng).fillna(0.5)


class IbsDip(Strategy):
    """Buy at the close of a day that closes near its low; sell at the close of the
    first day that closes in the upper part of its range, or after a few days."""

    name = "ibs_dip"
    label = "Close-near-low dip (IBS)"
    description = ("Buys at the close when a day closes in the bottom of its range (a weak close), and sells at "
                   "a later close as soon as a day closes in the top half, or after 2 days at most. Trades at "
                   "the close: live, the bot acts in the last minutes before 4 pm. Best on broad index ETFs.")
    fill = "close"
    PARAMS = (
        Param("ibs_buy", "Buy when the close is in the bottom … of the range", 0.2, 0.05, 0.5, integer=False,
              help="0.2 = bottom 20%"),
        Param("ibs_exit", "Sell when a close is above … of the range", 0.5, 0.3, 0.95, integer=False),
        Param("ibs_hold", "Sell after at most (days)", 2, 1, 10),
    )

    def __init__(self, ibs_buy: float = 0.2, ibs_exit: float = 0.5, ibs_hold: int = 2):
        b, e, h = self.PARAMS
        self.ibs_buy = check_range(b, ibs_buy)
        self.ibs_exit = check_range(e, ibs_exit)
        self.ibs_hold = check_range(h, ibs_hold)
        if self.ibs_buy >= self.ibs_exit:
            raise ValueError("The buy level must be below the sell level")

    @property
    def warmup(self) -> int:
        return 1

    def target(self, bars: pd.DataFrame) -> pd.Series:
        x = ibs(bars).to_numpy()
        out = np.zeros(len(x))
        pos, held = 0, 0
        for t in range(len(x)):
            if pos:
                held += 1
                if x[t] >= self.ibs_exit or held >= self.ibs_hold:
                    pos = 0
            if not pos and x[t] <= self.ibs_buy:
                pos, held = 1, 0  # also covers "time's up but today is another weak close": stay in
            out[t] = pos
        return pd.Series(out, index=bars.index)
