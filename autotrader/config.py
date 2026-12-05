"""Configuration loading."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None


DEFAULTS: dict[str, Any] = {
    "broker": "paper",
    "live_trading": False,
    "symbols": ["SPY"],
    "strategy": {"name": "sma_crossover", "fast": 20, "slow": 50},
    "data": {"source": "yahoo", "csv_dir": "data", "interval": "1d", "lookback_days": 400},
    "risk": {
        "max_position_pct": 0.15,
        "max_total_exposure_pct": 0.90,
        "stop_loss_pct": 0.07,
        "max_daily_loss_pct": 0.03,
        "max_trades_per_day": 10,
        "min_cash_reserve": 100,
    },
    "paper": {"starting_cash": 100000, "commission": 0.0, "slippage_pct": 0.0005},
    "webull": {"paper": True},
    "loop": {"interval_minutes": 15, "market_hours_only": True},
    "backtest": {"start": "2018-01-01", "end": None, "commission": 0.0, "slippage_pct": 0.0005},
    "kill_switch_file": "KILL",
    "state_dir": "state",
    "log_dir": "logs",
}


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | os.PathLike = "config.yaml") -> dict:
    if load_dotenv:
        load_dotenv()
    p = Path(path)
    user = yaml.safe_load(p.read_text()) if p.exists() else {}
    cfg = _merge(DEFAULTS, user or {})
    cfg["symbols"] = [s.upper() for s in cfg["symbols"]]
    return cfg


def live_orders_enabled(cfg: dict) -> bool:
    """True only when every safety gate allows real-money orders."""
    broker = cfg["broker"]
    if broker == "paper":
        return False
    if broker == "webull" and cfg["webull"].get("paper", True):
        return False  # Webull paper account: orders are simulated by Webull, safe to send
    return bool(cfg["live_trading"]) and os.getenv("AUTOTRADER_LIVE", "").lower() == "yes"


def orders_allowed(cfg: dict) -> bool:
    """Whether orders may be sent to the broker at all (paper accounts always may)."""
    broker = cfg["broker"]
    if broker == "paper":
        return True
    if broker == "webull" and cfg["webull"].get("paper", True):
        return True
    return live_orders_enabled(cfg)
