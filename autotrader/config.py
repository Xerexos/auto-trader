"""Configuration loading."""
from __future__ import annotations

import json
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
    "alpaca": {"paper": True},
    "loop": {"interval_minutes": 15, "market_hours_only": True, "close_window_minutes": 20},
    "backtest": {"start": "2018-01-01", "end": None, "commission": 0.0, "slippage_pct": 0.0005},
    "scanner": {"universe": "etfs", "custom": [], "top_n": 5, "lookback_days": 252, "skip_days": 0,
                "auto_rotate": False},
    "smart_money": {"sec_user_agent": None, "top_institutions": 200, "insider_days": 90, "cusips": {}},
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
    # settings changed from the web/Android app are stored separately so config.yaml keeps its comments
    overrides = Path(cfg["state_dir"]) / "settings.json"
    if overrides.exists():
        saved = json.loads(overrides.read_text())
        cfg = _merge(cfg, filter_editable(saved))
        if saved.get("broker") in BROKER_NAMES:
            cfg["broker"] = saved["broker"]
    cfg["symbols"] = [s.upper() for s in cfg["symbols"]]
    return cfg


BROKER_NAMES = ("paper", "alpaca", "public", "schwab", "robinhood", "webull")

# Settings the web/Android app may change on the Settings page. The broker is
# switched through its own guarded endpoint (Brokers page), and the live-trading
# switch (live_trading + AUTOTRADER_LIVE) can only be changed on the server.
EDITABLE = {
    "symbols": None,
    "strategy": "STRATEGY",   # strategy name + any known strategy parameter (see filter_editable)
    "risk": {"max_position_pct", "max_total_exposure_pct", "stop_loss_pct",
             "max_daily_loss_pct", "max_trades_per_day", "min_cash_reserve"},
    "loop": {"interval_minutes", "market_hours_only", "close_window_minutes"},
    "paper": {"starting_cash"},
    "scanner": {"universe", "custom", "top_n", "lookback_days", "skip_days", "auto_rotate"},   # set only by "Reset paper account" (it restarts the account)
}


def filter_editable(d: dict) -> dict:
    out: dict = {}
    for k, allowed in EDITABLE.items():
        if k not in d:
            continue
        if allowed is None:
            out[k] = d[k]
        elif allowed == "STRATEGY":
            if isinstance(d[k], dict):
                from autotrader.strategies import REGISTRY, all_param_keys
                keys = all_param_keys()
                sub = {kk: vv for kk, vv in d[k].items()
                       if kk in keys or (kk == "name" and vv in REGISTRY)}
                if sub:
                    out[k] = sub
        elif isinstance(d[k], dict):
            sub = {kk: vv for kk, vv in d[k].items() if kk in allowed}
            if sub:
                out[k] = sub
    return out


def live_orders_enabled(cfg: dict) -> bool:
    """True only when every safety gate allows real-money orders."""
    broker = cfg["broker"]
    if broker == "paper":
        return False
    if broker == "webull" and cfg["webull"].get("paper", True):
        return False  # Webull paper account: orders are simulated by Webull, safe to send
    if broker == "alpaca" and cfg.get("alpaca", {}).get("paper", True):
        return False  # Alpaca paper account: simulated by Alpaca
    return bool(cfg["live_trading"]) and os.getenv("AUTOTRADER_LIVE", "").lower() == "yes"


def orders_allowed(cfg: dict) -> bool:
    """Whether orders may be sent to the broker at all (paper accounts always may)."""
    broker = cfg["broker"]
    if broker == "paper":
        return True
    if broker == "webull" and cfg["webull"].get("paper", True):
        return True
    if broker == "alpaca" and cfg.get("alpaca", {}).get("paper", True):
        return True
    return live_orders_enabled(cfg)
