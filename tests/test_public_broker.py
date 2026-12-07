"""Public.com adapter tests against a fake client (no network, no real account)."""
import pytest

pytest.importorskip("public_api_sdk")

from public_api_sdk.models import AccountsResponse, Portfolio  # noqa: E402
from public_api_sdk.models import Quote  # noqa: E402

from autotrader.brokers.public import PublicBroker  # noqa: E402


class FakeOrder:
    order_id = "ord-123"


class FakeClient:
    def __init__(self):
        self.placed = []
        self.config = None

    def get_accounts(self):
        return AccountsResponse(accounts=[
            {"accountId": "IRA1", "accountType": "ROTH_IRA"},
            {"accountId": "BRK1", "accountType": "BROKERAGE"},
        ])

    def get_portfolio(self, account_id=None):
        assert account_id == "BRK1"
        return Portfolio(**{
            "accountId": "BRK1", "accountType": "BROKERAGE",
            "buyingPower": {"cashOnlyBuyingPower": "2500.50", "buyingPower": "5000", "optionsBuyingPower": "0"},
            "equity": [], "orders": [],
            "positions": [
                {"instrument": {"symbol": "AAPL", "name": "Apple", "type": "EQUITY"}, "quantity": "3",
                 "costBasis": {"unitCost": "150.25"}},
                {"instrument": {"symbol": "BTC", "name": "Bitcoin", "type": "CRYPTO"}, "quantity": "0.1"},
            ],
        })

    def get_quotes(self, instruments, account_id=None):
        return [Quote(instrument={"symbol": instruments[0].symbol, "type": "EQUITY"},
                      outcome="SUCCESS", last="190.10")]

    def place_order(self, req, account_id=None):
        self.placed.append(req.model_dump(by_alias=True, exclude_none=True, mode="json"))
        return FakeOrder()


def test_public_adapter():
    c = FakeClient()
    b = PublicBroker(client=c)
    assert b.account_id == "BRK1"                     # picks the brokerage account, not the IRA
    assert b.get_cash() == 2500.50                    # cash-only, never margin
    pos = b.get_positions()
    assert list(pos) == ["AAPL"] and pos["AAPL"].qty == 3 and pos["AAPL"].avg_cost == 150.25
    assert b.get_price("AAPL") == 190.10
    r = b.market_order("AAPL", "BUY", 2)
    assert r.status == "submitted" and r.broker_id == "ord-123"
    sent = c.placed[0]
    assert sent["orderType"] == "MARKET" and sent["orderSide"] == "BUY"
    assert sent["instrument"] == {"symbol": "AAPL", "type": "EQUITY"}
    assert sent["expiration"] == {"timeInForce": "DAY"} and float(sent["quantity"]) == 2


def test_public_order_error_is_rejected():
    c = FakeClient()
    def boom(*a, **k):
        raise RuntimeError("insufficient buying power")
    c.place_order = boom
    r = PublicBroker(client=c).market_order("AAPL", "SELL", 1)
    assert r.status == "rejected" and "insufficient" in r.raw["error"]
