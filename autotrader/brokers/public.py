"""Public.com broker via Public's OFFICIAL Python SDK (`publicdotcom-py`).

Public's API places REAL orders; no paper/sandbox mode is documented. Until
live trading is enabled (see README) the bot runs in DRY-RUN mode with this
broker: it reads your real account but sends no orders.

Install:  pip install publicdotcom-py
Setup:    create a secret key at public.com -> Settings -> API, then set
          PUBLIC_API_SECRET in .env (and optionally PUBLIC_ACCOUNT_ID).
"""
from __future__ import annotations

import os
import uuid
from decimal import Decimal

from autotrader.brokers.base import Broker, OrderResult, Position


class PublicBroker(Broker):
    name = "public"

    def __init__(self, client=None, account_id: str | None = None):
        try:
            from public_api_sdk import (ApiKeyAuthConfig, PublicApiClient,
                                        PublicApiClientConfiguration)
        except ImportError as e:
            raise RuntimeError("Public.com support needs: pip install publicdotcom-py") from e

        if client is None:
            secret = os.getenv("PUBLIC_API_SECRET")
            if not secret:
                raise RuntimeError("Set PUBLIC_API_SECRET in .env (create it at public.com -> Settings -> API)")
            client = PublicApiClient(ApiKeyAuthConfig(api_secret_key=secret, validity_minutes=60))
        self.client = client
        self.account_id = account_id or os.getenv("PUBLIC_ACCOUNT_ID") or self._find_brokerage_account()
        self.client.config = PublicApiClientConfiguration(default_account_number=self.account_id)

    def _find_brokerage_account(self) -> str:
        accounts = self.client.get_accounts().accounts
        for a in accounts:
            if str(getattr(a.account_type, "value", a.account_type)) == "BROKERAGE":
                return a.account_id
        raise RuntimeError(f"No BROKERAGE account found on Public.com (found: "
                           f"{[str(a.account_type) for a in accounts]}). Set PUBLIC_ACCOUNT_ID.")

    def _portfolio(self):
        return self.client.get_portfolio(account_id=self.account_id)

    def get_cash(self) -> float:
        bp = self._portfolio().buying_power
        # cash-only buying power so the bot never trades on margin
        return float(bp.cash_only_buying_power)

    def get_positions(self) -> dict[str, Position]:
        out = {}
        for p in self._portfolio().positions:
            if str(getattr(p.instrument.type, "value", p.instrument.type)) != "EQUITY":
                continue
            qty = float(p.quantity)
            if qty <= 0:
                continue
            avg = float(p.cost_basis.unit_cost) if p.cost_basis and p.cost_basis.unit_cost is not None else 0.0
            out[p.instrument.symbol] = Position(p.instrument.symbol, qty, avg)
        return out

    def get_price(self, symbol: str) -> float:
        from public_api_sdk import InstrumentType, OrderInstrument

        quotes = self.client.get_quotes([OrderInstrument(symbol=symbol, type=InstrumentType.EQUITY)],
                                        account_id=self.account_id)
        for q in quotes:
            if q.instrument.symbol == symbol and q.last is not None:
                return float(q.last)
        raise RuntimeError(f"No Public.com quote for {symbol}")

    def market_order(self, symbol: str, side: str, qty: int) -> OrderResult:
        from public_api_sdk import (EquityMarketSession, InstrumentType, OrderExpirationRequest,
                                    OrderInstrument, OrderRequest, OrderSide, OrderType, TimeInForce)

        side = side.upper()
        req = OrderRequest(
            order_id=str(uuid.uuid4()),
            instrument=OrderInstrument(symbol=symbol, type=InstrumentType.EQUITY),
            order_side=OrderSide.BUY if side == "BUY" else OrderSide.SELL,
            order_type=OrderType.MARKET,
            expiration=OrderExpirationRequest(time_in_force=TimeInForce.DAY),
            quantity=Decimal(int(qty)),
            equity_market_session=EquityMarketSession.CORE,
        )
        try:
            order = self.client.place_order(req, account_id=self.account_id)
        except Exception as e:  # APIError etc.
            return OrderResult(symbol, side, qty, "rejected", raw={"error": str(e)})
        return OrderResult(symbol, side, qty, "submitted", broker_id=order.order_id)
