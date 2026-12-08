"""Decay guard: stop trading a strategy on a symbol once it has stopped working.

For every symbol the guard keeps a "shadow" record of what the strategy would have
made, including on days the guard kept it out. If the shadow result over the last
`days` trading days (504 = about 2 years) adds up to a loss, the guard holds the
symbol flat; it lets the strategy trade again once that shadow result is positive.
Only past data is used for each decision, so backtests stay honest.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from autotrader.strategies.base import Strategy

GUARD_MIN, GUARD_MAX = 60, 1260


def shadow_returns(bars: pd.DataFrame, raw: pd.Series, fill: str, cost: float = 0.0005) -> pd.Series:
    """Daily return of always following `raw` (fractions 0..1), before any guard."""
    c, o = bars["Close"], bars["Open"]
    prev_c = c.shift(1)
    if fill == "close":
        r = raw.shift(1) * (c / prev_c - 1)
    else:  # signal on t-1, traded at t's open
        r = raw.shift(2) * (o / prev_c - 1) + raw.shift(1) * (c / o - 1)
    traded = raw.diff().abs().shift(0 if fill == "close" else 1)
    return (r - traded * cost).fillna(0.0)


class DecayGuard(Strategy):
    def __init__(self, inner: Strategy, days: int = 504):
        days = int(days)
        if not GUARD_MIN <= days <= GUARD_MAX:
            raise ValueError(f"The decay guard look-back must be between {GUARD_MIN} and {GUARD_MAX} days (0 = off)")
        self.inner, self.days = inner, days
        self.name, self.label, self.description = inner.name, inner.label, inner.description
        self.PARAMS, self.fill = inner.PARAMS, getattr(inner, "fill", "next_open")

    def __getattr__(self, item):  # strategy parameters (fast, rsi_buy, …) come from the inner strategy
        return getattr(self.__dict__["inner"], item)

    @property
    def warmup(self) -> int:
        return self.inner.warmup

    def params(self) -> dict:
        return {**self.inner.params(), "decay_guard_days": self.days}

    def shadow(self, bars: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        raw = self.inner.target(bars).clip(0, 1).fillna(0.0)
        logr = np.log1p(shadow_returns(bars, raw, self.fill).clip(lower=-0.99))
        trailing = logr.rolling(self.days, min_periods=self.days).sum()
        return raw, trailing

    def target(self, bars: pd.DataFrame) -> pd.Series:
        raw, trailing = self.shadow(bars)
        allowed = trailing.isna() | (trailing >= 0)  # not enough history yet: let it trade
        return raw.where(allowed, 0.0)

    def status(self, bars: pd.DataFrame) -> dict:
        _, trailing = self.shadow(bars)
        last = trailing.iloc[-1] if len(trailing) else np.nan
        if pd.isna(last):
            return {"paused": False, "shadow_return_pct": None}
        return {"paused": bool(last < 0), "shadow_return_pct": round(float(np.expm1(last)) * 100, 2)}
