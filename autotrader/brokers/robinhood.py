"""Robinhood broker via the UNOFFICIAL `robin_stocks` library.

Robinhood has no official public API for stock trading, and Robinhood
has no paper-trading mode: every order sent through this adapter is REAL.
Automated access may conflict with Robinhood's terms of service, and the
library can break when Robinhood changes its private API. Use at your own risk.

Install:  pip install robin_stocks pyotp
Env vars: ROBINHOOD_USERNAME, ROBINHOOD_PASSWORD, optional ROBINHOOD_MFA_SECRET
"""
from __future__ import annotations

import os
from pathlib import Path

from autotrader.brokers.base import Broker, OrderResult, Position


class RobinhoodBroker(Broker):
    name = "robinhood"

    def __init__(self, state_dir: str | Path = "state"):
        try:
            import robin_stocks.robinhood as rh
        except ImportError as e:
            raise RuntimeError("Robinhood support needs: pip install robin_stocks pyotp") from e
        self.rh = rh
        user, pw = os.getenv("ROBINHOOD_USERNAME"), os.getenv("ROBINHOOD_PASSWORD")
        if not user or not pw:
            raise RuntimeError("Set ROBINHOOD_USERNAME and ROBINHOOD_PASSWORD in .env")
        mfa_code = None
        secret = os.getenv("ROBINHOOD_MFA_SECRET")
        if secret:
            import pyotp
            mfa_code = pyotp.TOTP(secret).now()
        Path(state_dir).mkdir(parents=True, exist_ok=True)
        # Session is cached in a pickle under state/ (git-ignored) so you don't log in every run.
        rh.login(user, pw, mfa_code=mfa_code, store_session=True,
                 pickle_path=str(Path(state_dir).resolve()), pickle_name="robinhood")

    def get_cash(self) -> float:
        bp = self.rh.load_account_profile(info="buying_power")
        return float(bp or 0)

    def get_positions(self) -> dict[str, Position]:
        out = {}
        for sym, h in (self.rh.build_holdings() or {}).items():
            qty = float(h.get("quantity", 0))
            if qty > 0:
                out[sym] = Position(sym, qty, float(h.get("average_buy_price", 0) or 0))
        return out

    def get_price(self, symbol: str) -> float:
        prices = self.rh.get_latest_price(symbol)
        if not prices or prices[0] is None:
            raise RuntimeError(f"No Robinhood price for {symbol}")
        return float(prices[0])

    def market_order(self, symbol: str, side: str, qty: int) -> OrderResult:
        fn = self.rh.order_buy_market if side.upper() == "BUY" else self.rh.order_sell_market
        res = fn(symbol, qty, timeInForce="gfd") or {}
        if "id" not in res:
            return OrderResult(symbol, side.upper(), qty, "rejected", raw=res)
        return OrderResult(symbol, side.upper(), qty, "submitted", broker_id=res["id"], raw=res)
