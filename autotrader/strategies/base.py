from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Param:
    """A tunable strategy setting. `low`/`high` bound both the UI and the optimizer."""
    key: str
    label: str
    default: float
    low: float
    high: float
    integer: bool = True
    help: str = ""

    def to_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "default": self.default, "min": self.low,
                "max": self.high, "integer": self.integer, "help": self.help}


class Strategy(ABC):
    """A strategy turns price bars into a target position for each bar.

    `target(bars)` returns a Series aligned with `bars.index` giving the share of
    the symbol's allocation to hold: 1.0 = fully long, 0.0 = flat, 0.5 = half.
    The signal on bar t uses only data up to and including bar t.

    `fill` says when a signal is traded: "next_open" (the next bar's open, the
    default) or "close" (bar t's own close; live, the bot trades in the last
    minutes of the session using the current price as the close).
    """

    name: str = "base"
    label: str = "Base"
    description: str = ""
    PARAMS: tuple[Param, ...] = ()
    fill: str = "next_open"

    @property
    def warmup(self) -> int:
        """Bars needed before the first valid signal."""
        return 0

    def params(self) -> dict:
        return {p.key: getattr(self, p.key) for p in self.PARAMS}

    @classmethod
    def catalog(cls) -> dict:
        return {"name": cls.name, "label": cls.label, "description": cls.description,
                "params": [p.to_dict() for p in cls.PARAMS]}

    @abstractmethod
    def target(self, bars: pd.DataFrame) -> pd.Series: ...


def check_range(p: Param, value) -> float:
    v = float(value)
    if p.integer:
        if v != int(v):
            raise ValueError(f"{p.label} must be a whole number")
        v = int(v)
    if not (p.low <= v <= p.high):
        raise ValueError(f"{p.label} must be between {p.low:g} and {p.high:g}")
    return v
