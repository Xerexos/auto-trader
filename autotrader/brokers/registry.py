"""Broker catalogue + readiness checks, used by the web dashboard's Brokers page.

Readiness checks are read-only and never print or return secret values; they only
report whether a library is installed, whether credentials are set, and whether a
saved login exists.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import subprocess
import sys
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


# What each broker needs from PyPI, and the module that shows it is installed.
# This fixed list is the only thing the installer will ever pass to pip.
PACKAGES: dict[str, list[str]] = {
    "alpaca": ["alpaca-py>=0.30"],
    "public": ["publicdotcom-py>=0.2"],
    "schwab": ["schwab-py>=1.5,<2.0"],
    "robinhood": ["robin_stocks>=3.0", "pyotp>=2.8"],
    "webull": ["webull>=0.6"],
}
MODULES: dict[str, list[str]] = {
    "alpaca": ["alpaca"],
    "public": ["public_api_sdk"],
    "schwab": ["schwab"],
    "robinhood": ["robin_stocks", "pyotp"],
    "webull": ["webull"],
}


def _has_module(name: str) -> bool:
    if name in sys.modules:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def library_installed(broker: str) -> bool:
    return all(_has_module(m) for m in MODULES.get(broker, []))


def pip_command(brokers: list[str], upgrade: bool = False) -> list[str]:
    unknown = [b for b in brokers if b not in PACKAGES]
    if unknown:
        raise ValueError(f"Nothing to install for: {', '.join(unknown)}. Choose from {', '.join(PACKAGES)}.")
    pkgs = [p for b in brokers for p in PACKAGES[b]]
    return [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            *(["--upgrade"] if upgrade else []), *pkgs]


def install_libraries(brokers: list[str], upgrade: bool = False, runner=subprocess.run,
                      timeout: int = 900, stream: bool = False) -> tuple[bool, str]:
    """Install the broker libraries with pip into the Python that runs the bot.

    Returns (ok, output). With stream=True, pip prints straight to the terminal.
    """
    cmd = pip_command(brokers, upgrade)
    try:
        if stream:
            r = runner(cmd, timeout=timeout)
            out = ""
        else:
            r = runner(cmd, capture_output=True, text=True, timeout=timeout)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return False, f"pip took longer than {timeout // 60} minutes and was stopped."
    except OSError as e:
        return False, f"Couldn't run pip: {e}"
    importlib.invalidate_caches()
    if r.returncode != 0 and "externally-managed-environment" in out:
        out += ("\n\nThis Python is managed by your operating system, so pip won't install into it. "
                "Create a virtual environment (python -m venv .venv), install requirements.txt into it, "
                "and run the bot from there.")
    return r.returncode == 0, out


def _check(label: str, ok: bool, hint: str = "") -> dict:
    return {"label": label, "ok": bool(ok), "hint": "" if ok else hint}


def _lib(broker: str) -> dict:
    return _check("Library installed", library_installed(broker),
                  f"Tap Install below, or run `python -m autotrader install-broker {broker}` on the server")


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
        return [_lib("public"), _env("PUBLIC_API_SECRET")]
    if broker == "alpaca":
        paper = cfg.get("alpaca", {}).get("paper", True)
        return [_lib("alpaca"), _env("ALPACA_API_KEY", "ALPACA_SECRET_KEY"),
                _check(f"Account: {'paper (simulated money)' if paper else 'LIVE (real money)'}", True)]
    if broker == "schwab":
        checks = [_lib("schwab"), _env("SCHWAB_APP_KEY", "SCHWAB_APP_SECRET")]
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
        return [_lib("robinhood"), _env("ROBINHOOD_USERNAME", "ROBINHOOD_PASSWORD"),
                _check("Logged in", robinhood_session_file(state).exists(),
                       "Run `python -m autotrader robinhood-login` on the server")]
    if broker == "webull":
        return [_lib("webull"),
                _check("Logged in", (state / "webull_token.json").exists(),
                       "Run `python -m autotrader webull-login` on the server")]
    raise ValueError(f"Unknown broker {broker}")


def is_ready(broker: str, cfg: dict) -> bool:
    return all(c["ok"] for c in readiness(broker, cfg))
