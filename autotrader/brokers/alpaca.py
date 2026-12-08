"""Alpaca broker via Alpaca's OFFICIAL Python SDK (`alpaca-py`).

Alpaca has a free paper-trading account with its own API keys. With `alpaca:
paper: true` (the default) orders go to that simulated account, so the bot can
send them without the live-trading switches. A live account (`paper: false`)
needs the usual three switches before any real order is sent (see README).

Install:  pip install alpaca-py
Setup:    create API keys at https://app.alpaca.markets (paper keys are on the
          paper dashboard; live keys on the live one), then set ALPACA_API_KEY
          and ALPACA_SECRET_KEY in .env.
"""
from __future__ import annotations

import os
import uuid

from autotrader.brokers.base import Broker, OrderResult, Position


class AlpacaBroker(Broker):
    name = "alpaca"

    def __init__(self, paper: bool = True, trading=None, data=None, feed: str | None = None):
        try:
            from alpaca.data.historical import StockHistoricalDataClient
            from alpaca.trading.client import TradingClient
        except ImportError as e:
            raise RuntimeError("Alpaca support needs: pip install alpaca-py") from e
        self.paper = paper
        if trading is None or data is None:
            key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
            if not key or not secret:
                raise RuntimeError("Set ALPACA_API_KEY and ALPACA_SECRET_KEY in .env "
                                   f"(use your {'paper' if paper else 'live'} account's keys)")
            trading = trading or TradingClient(key, secret, paper=paper)
            data = data or StockHistoricalDataClient(key, secret)
        self.trading, self.data = trading, data
        # "iex" works on Alpaca's free plan; "sip" (all exchanges) needs a market-data subscription
        self.feed = (feed or os.getenv("ALPACA_DATA_FEED") or "iex").lower()
        self._prices: dict[str, float] = {}

    def clear_price_cache(self) -> None:
        self._prices.clear()

    def get_cash(self) -> float:
        acct = self.trading.get_account()
        # cash the account can spend without borrowing, so the bot never trades on margin
        for field in ("non_marginable_buying_power", "cash"):
            v = getattr(acct, field, None)
            if v not in (None, ""):
                return max(float(v), 0.0)
        return 0.0

    def get_positions(self) -> dict[str, Position]:
        out = {}
        for p in self.trading.get_all_positions():
            side = str(getattr(p.side, "value", p.side)).lower()
            cls = str(getattr(p.asset_class, "value", p.asset_class)).lower()
            qty = float(p.qty)
            if side != "long" or qty <= 0 or cls not in ("us_equity", "assetclass.us_equity"):
                continue
            out[p.symbol] = Position(p.symbol, qty, float(p.avg_entry_price or 0))
            if p.current_price not in (None, ""):
                self._prices[p.symbol] = float(p.current_price)
        return out

    def get_price(self, symbol: str) -> float:
        if symbol in self._prices:
            return self._prices[symbol]
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockLatestTradeRequest

        feed = DataFeed.SIP if self.feed == "sip" else DataFeed.IEX
        res = self.data.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=symbol, feed=feed))
        trade = res.get(symbol) if isinstance(res, dict) else res
        if trade is None or not getattr(trade, "price", None):
            raise RuntimeError(f"No Alpaca price for {symbol}")
        self._prices[symbol] = float(trade.price)
        return self._prices[symbol]

    def market_order(self, symbol: str, side: str, qty: int) -> OrderResult:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        side = side.upper()
        req = MarketOrderRequest(symbol=symbol, qty=int(qty), time_in_force=TimeInForce.DAY,
                                 side=OrderSide.BUY if side == "BUY" else OrderSide.SELL,
                                 client_order_id=f"autotrader-{uuid.uuid4().hex[:20]}")
        try:
            order = self.trading.submit_order(req)
        except Exception as e:  # alpaca.common.exceptions.APIError and network errors
            return OrderResult(symbol, side, qty, "rejected", raw={"error": str(e)})
        status = str(getattr(order.status, "value", order.status)).lower()
        price = float(order.filled_avg_price) if getattr(order, "filled_avg_price", None) else None
        return OrderResult(symbol, side, qty, "filled" if status == "filled" else "submitted",
                           price=price, broker_id=str(order.id))
