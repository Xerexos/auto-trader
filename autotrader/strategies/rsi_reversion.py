from __future__ import annotations

import numpy as np
import pandas as pd

from autotrader.strategies.base import Param, Strategy, check_range


def rsi(close: pd.Series, period: int) -> pd.Series:
    """Wilder's Relative Strength Index (0-100)."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(loss != 0, 100.0).where(gain.notna())


class RsiReversion(Strategy):
    """Buy short-term dips (low RSI) in stocks that are in a long-term uptrend; sell on the bounce."""

    name = "rsi_reversion"
    label = "RSI dip-buying"
    description = ("Buy when RSI shows the stock is oversold, but only while it is above its long-term "
                   "average; sell when RSI recovers. Frequent, short trades.")
    PARAMS = (
        Param("rsi_period", "RSI length (days)", 2, 2, 20),
        Param("rsi_buy", "Buy when RSI is below", 10, 1, 45, integer=False),
        Param("rsi_sell", "Sell when RSI is above", 70, 50, 95, integer=False),
        Param("rsi_trend", "Trend filter average (days, 0 = off)", 200, 0, 300),
    )

    def __init__(self, rsi_period: int = 2, rsi_buy: float = 10, rsi_sell: float = 70, rsi_trend: int = 200):
        self.rsi_period = check_range(self.PARAMS[0], rsi_period)
        self.rsi_buy = check_range(self.PARAMS[1], rsi_buy)
        self.rsi_sell = check_range(self.PARAMS[2], rsi_sell)
        self.rsi_trend = check_range(self.PARAMS[3], rsi_trend)
        if self.rsi_buy >= self.rsi_sell:
            raise ValueError("The buy level must be below the sell level")

    @property
    def warmup(self) -> int:
        return max(self.rsi_period + 1, self.rsi_trend)

    def target(self, bars: pd.DataFrame) -> pd.Series:
        close = bars["Close"]
        r = rsi(close, self.rsi_period).to_numpy()
        if self.rsi_trend:
            avg = close.rolling(self.rsi_trend).mean().to_numpy()
            uptrend = close.to_numpy() > avg
        else:
            uptrend = np.ones(len(close), bool)
        out = np.zeros(len(close))
        holding = False
        for i in range(len(close)):
            if np.isnan(r[i]):
                continue
            if not holding and r[i] < self.rsi_buy and uptrend[i]:
                holding = True
            elif holding and r[i] > self.rsi_sell:
                holding = False
            out[i] = 1.0 if holding else 0.0
        return pd.Series(out, index=bars.index)
