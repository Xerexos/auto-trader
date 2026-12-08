"""Broker catalogue + readiness checks, used by the web dashboard's Brokers page.

Readiness checks are read-only and never print or return secret values; they only
report whether a library is installed, whether credentials are set, and whether a
saved login exists.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

BROKERS: dict[str, dict] = {
    "paper": {
        "name": "Paper simulator",
        "summary": "Built-in simulator with pretend money. No account needed.",
        "official_api": True, "paper_trading": True,
    },
    "alpaca": {
        "name": "Alpaca",
        "summary": "Alpaca's official API. Free paper-trading account; set alpaca: paper: false for a live account.",
        "official_api": True, "paper_trading": True,
    },
    "public": {
        "name": "Public.com",
        "summary": "Public's official API. Every order is real, so the bot starts in dry-run.",
        "official_api": True, "paper_trading": False,
    },
    "schwab": {
        "name": "Charles Schwab",
        "summary": "Schwab's official Trader API. Requires a new login every 7 days. No paper trading.",
        "official_api": True, "paper_trading": False,
    },
    "robinhood": {
        "name": "Robinhood",
        "summary": "Unofficial library. No paper trading, and it may break when Robinhood changes its app.",
        "official_api": False, "paper_trading": False,
    },
    "webull": {
        "name": "Webull",
        "summary": "Unofficial library. Supports Webull's own paper-trading account.",
        "official_api": False, "paper_trading": True,
    },
}


def _check(label: str, ok: bool, hint: str = "") -> dict:
    return {"label": label, "ok": bool(ok), "hint": "" if ok else hint}


def _lib(module: str, pip: str) -> dict:
    return _check("Library installed", importlib.util.find_spec(module) is not None, f"pip install {pip}")


def _env(*names: str) -> dict:
    missing = [n for n in names if not os.getenv(n)]
    return _check("Credentials in .env", not missing, "Set " + ", ".join(missing) + " in .env on the server")


def robinhood_session_file(state_dir: str | Path) -> Path:
    # robin_stocks stores the session as "robinhood" + pickle_name + ".pickle"
    return Path(state_dir).resolve() / "robinhoodrobinhood.pickle"


def readiness(broker: str, cfg: dict) -> list[dict]:
    state = Path(cfg["state_dir"])
    if broker == "paper":
        return [_check("Ready", True)]
    if broker == "public":
        return [_lib("public_api_sdk", "publicdotcom-py"), _env("PUBLIC_API_SECRET")]
    if broker == "alpaca":
        paper = cfg.get("alpaca", {}).get("paper", True)
        return [_lib("alpaca", "alpaca-py"), _env("ALPACA_API_KEY", "ALPACA_SECRET_KEY"),
                _check(f"Account: {'paper (simulated money)' if paper else 'LIVE (real money)'}", True)]
    if broker == "schwab":
        checks = [_lib("schwab", '"schwab-py>=1.5,<2.0"'), _env("SCHWAB_APP_KEY", "SCHWAB_APP_SECRET")]
        from autotrader.brokers.schwab import REFRESH_TOKEN_DAYS, login_age_days
        age = login_age_days(state)
        if age is None:
            checks.append(_check("Logged in", False, "Run `python -m autotrader schwab-login` on the server"))
        else:
            checks.append(_check(f"Logged in ({max(0.0, REFRESH_TOKEN_DAYS - age):.1f} days left)",
                                 age < REFRESH_TOKEN_DAYS,
                                 "Login expired: run `python -m autotrader schwab-login` on the server"))
        return checks
    if broker == "robinhood":
        return [_lib("robin_stocks", "robin_stocks pyotp"), _env("ROBINHOOD_USERNAME", "ROBINHOOD_PASSWORD"),
                _check("Logged in", robinhood_session_file(state).exists(),
                       "Run `python -m autotrader robinhood-login` on the server")]
    if broker == "webull":
        return [_lib("webull", "webull"),
                _check("Logged in", (state / "webull_token.json").exists(),
                       "Run `python -m autotrader webull-login` on the server")]
    raise ValueError(f"Unknown broker {broker}")


def is_ready(broker: str, cfg: dict) -> bool:
    return all(c["ok"] for c in readiness(broker, cfg))
