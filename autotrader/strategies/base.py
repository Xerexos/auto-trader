from __future__ import annotations

from abc import ABC, abstractmethod

import pandas as pd


class Strategy(ABC):
    """A strategy turns price bars into a target position for each bar.

    `target(bars)` returns a Series aligned with `bars.index` whose values are
    1.0 (want to be long) or 0.0 (want to be flat). The signal on bar t uses
    only data up to and including bar t; execution happens on the next bar.
    """

    name: str = "base"

    @property
    def warmup(self) -> int:
        """Bars needed before the first valid signal."""
        return 0

    @abstractmethod
    def target(self, bars: pd.DataFrame) -> pd.Series: ...
