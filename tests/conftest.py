import numpy as np
import pandas as pd
import pytest


def make_bars(closes, start="2020-01-01"):
    closes = np.asarray(closes, dtype=float)
    idx = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame({"Open": closes, "High": closes * 1.01, "Low": closes * 0.99,
                         "Close": closes, "Volume": 1_000_000}, index=idx)


@pytest.fixture
def trend_bars():
    # down 60 bars, up 120 bars, down 80 bars
    path = np.concatenate([np.linspace(100, 80, 60), np.linspace(80, 140, 120), np.linspace(140, 90, 80)])
    return make_bars(path)


@pytest.fixture
def cfg(tmp_path):
    from autotrader.config import DEFAULTS, _merge
    return _merge(DEFAULTS, {"symbols": ["AAA"], "state_dir": str(tmp_path / "state"),
                             "log_dir": str(tmp_path / "logs"),
                             "kill_switch_file": str(tmp_path / "KILL"),
                             "strategy": {"name": "sma_crossover", "fast": 5, "slow": 20}})
