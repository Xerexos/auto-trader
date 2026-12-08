"""Schwab adapter tests against a fake client shaped like Schwab Trader API responses."""
import json
import time

import pytest

pytest.importorskip("schwab")

from autotrader.brokers.schwab import SchwabBroker, login_age_days  # noqa: E402


class Resp:
    def __init__(self, data=None, status=200, headers=None):
        self._d, self.status_code, self.headers = data, status, headers or {}
        self.is_error = status >= 400
        self.text = json.dumps(data) if data is not None else ""

    def json(self):
        return self._d


ACCOUNT = {"securitiesAccount": {
    "accountNumber": "12345678", "type": "CASH",
    "currentBalances": {"cashAvailableForTrading": 4321.5, "cashBalance": 5000.0, "buyingPower": 9000.0},
    "positions": [
        {"longQuantity": 10.0, "shortQuantity": 0, "averagePrice": 180.5,
         "instrument": {"assetType": "EQUITY", "symbol": "AAPL"}},
        {"longQuantity": 4.0, "averagePrice": 450.0,
         "instrument": {"assetType": "COLLECTIVE_INVESTMENT", "symbol": "SPY"}},
        {"longQuantity": 1.0, "averagePrice": 2.0,
         "instrument": {"assetType": "OPTION", "symbol": "AAPL  261218C00200000"}},
        {"longQuantity": 100.0, "averagePrice": 1.0,
         "instrument": {"assetType": "CASH_EQUIVALENT", "symbol": "SWVXX"}},
        # shaped like the documented example: only `type`, no `assetType`
        {"longQuantity": 50.0, "averagePrice": 1.0,
         "instrument": {"cusip": "x", "symbol": "SNSXX", "type": "SWEEP_VEHICLE"}},
        {"longQuantity": 2.0, "averagePrice": 99.0, "averageLongPrice": 98.5,
         "instrument": {"symbol": "VOO", "type": "EXCHANGE_TRADED_FUND"}},
        {"longQuantity": 7.0, "averagePrice": 30.0,
         "instrument": {"assetType": "COLLECTIVE_INVESTMENT", "type": "OPEN_END_NON_TAXABLE", "symbol": "SWPPX"}},
    ]}}


class FakeClient:
    def __init__(self, accounts=None, order_status=201):
        self.accounts = accounts or [{"accountNumber": "12345678", "hashValue": "HASH1"}]
        self.order_status = order_status
        self.orders = []

    def get_account_numbers(self):
        return Resp(self.accounts)

    def get_account(self, h, fields=None):
        assert h == "HASH1"
        return Resp(ACCOUNT)

    def get_quote(self, symbol, fields=None):
        return Resp({symbol: {"assetMainType": "EQUITY", "quote": {"lastPrice": 190.25, "mark": 190.2}}})

    def place_order(self, h, spec):
        self.orders.append(spec.build())
        if self.order_status >= 400:
            return Resp({"message": "Insufficient funds"}, status=self.order_status)
        return Resp(None, status=201, headers={
            "Location": f"https://api.schwabapi.com/trader/v1/accounts/{h}/orders/998877"})


def test_schwab_reads_account():
    b = SchwabBroker(client=FakeClient())
    assert b.account_hash == "HASH1"
    assert b.get_cash() == 4321.5                     # cash available, not margin buying power
    pos = b.get_positions()
    assert set(pos) == {"AAPL", "SPY", "VOO"}         # options, sweep, money-market and mutual funds ignored
    assert pos["VOO"].avg_cost == 98.5                # averageLongPrice preferred
    assert pos["AAPL"].qty == 10 and pos["AAPL"].avg_cost == 180.5
    assert b.get_price("AAPL") == 190.25


def test_schwab_market_order():
    c = FakeClient()
    r = SchwabBroker(client=c).market_order("AAPL", "BUY", 3)
    assert r.status == "submitted" and r.broker_id == "998877"
    o = c.orders[0]
    assert o["orderType"] == "MARKET" and o["duration"] == "DAY" and o["session"] == "NORMAL"
    leg = o["orderLegCollection"][0]
    assert leg["instruction"] == "BUY" and leg["quantity"] == 3 and leg["instrument"]["symbol"] == "AAPL"


def test_schwab_rejected_order():
    r = SchwabBroker(client=FakeClient(order_status=400)).market_order("AAPL", "SELL", 1)
    assert r.status == "rejected" and "Insufficient" in r.raw["error"]


def test_schwab_multiple_accounts_need_choice():
    accts = [{"accountNumber": "11112222", "hashValue": "H1"}, {"accountNumber": "33334444", "hashValue": "H2"}]
    with pytest.raises(RuntimeError, match="SCHWAB_ACCOUNT_NUMBER"):
        SchwabBroker(client=FakeClient(accounts=accts))
    assert SchwabBroker(client=FakeClient(accounts=accts), account_number="33334444").account_hash == "H2"


def test_schwab_login_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHWAB_APP_KEY", "k")
    monkeypatch.setenv("SCHWAB_APP_SECRET", "s")
    with pytest.raises(RuntimeError, match="schwab-login"):
        SchwabBroker(state_dir=tmp_path)              # never logged in
    (tmp_path / "schwab_token.json").write_text(json.dumps({"creation_timestamp": time.time() - 8 * 86400}))
    assert login_age_days(tmp_path) > 7
    with pytest.raises(RuntimeError, match="expired"):
        SchwabBroker(state_dir=tmp_path)


def test_schwab_margin_account_uses_cash_only_balance():
    c = FakeClient()
    margin = {"securitiesAccount": {"accountNumber": "1", "positions": [],
              "initialBalances": {"cashBalance": 800.0, "buyingPower": 5000.0},
              "currentBalances": {"availableFunds": 2500.0, "availableFundsNonMarginableTrade": 1200.0,
                                  "buyingPower": 5000.0, "stockBuyingPower": 5000.0, "marginBalance": 0}}}
    c.get_account = lambda h, fields=None: Resp(margin)
    assert SchwabBroker(client=c).get_cash() == 1200.0   # never margin buying power


def test_schwab_unknown_balance_fields_raise():
    c = FakeClient()
    c.get_account = lambda h, fields=None: Resp({"securitiesAccount": {"currentBalances": {"buyingPower": 5}}})
    with pytest.raises(RuntimeError, match="cash-only balance"):
        SchwabBroker(client=c).get_cash()


def test_schwab_quote_matches_documented_schema():
    c = FakeClient()
    doc = {"AAPL": {"assetMainType": "EQUITY", "assetSubType": "COE", "ssid": 1, "symbol": "AAPL",
                    "realtime": True, "quoteType": "NBBO",
                    "quote": {"lastPrice": 201.5, "mark": 201.4, "bidPrice": 201.3, "askPrice": 201.6,
                              "closePrice": 199.0, "52WeekHigh": 250.0},
                    "regular": {"regularMarketLastPrice": 201.5}, "fundamental": {}, "reference": {}}}
    c.get_quote = lambda s, fields=None: Resp(doc)
    b = SchwabBroker(client=c)
    assert b.get_price("AAPL") == 201.5
    doc["AAPL"]["quote"] = {"bidPrice": 10.0, "askPrice": 12.0}       # only bid/ask -> midpoint
    assert b.get_price("AAPL") == 11.0
    c.get_quote = lambda s, fields=None: Resp({"lastPrice": 5.0})     # never read from top level
    with pytest.raises(RuntimeError):
        b.get_price("AAPL")
