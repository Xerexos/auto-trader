"""Charles Schwab broker via Schwab's official Trader API, using the `schwab-py` library.

Schwab's API places REAL orders; it has no paper-trading mode (thinkorswim
paperMoney is not reachable through the API). Until live trading is enabled
the bot runs in DRY-RUN mode with this broker.

One-time setup (see README "Charles Schwab"):
  1. Register an app at developer.schwab.com (product: "Accounts and Trading
     Production"); callback URL https://127.0.0.1:8182 . Approval can take days.
  2. Put SCHWAB_APP_KEY / SCHWAB_APP_SECRET in .env.
  3. pip install "schwab-py>=1.5,<2.0"
  4. python -m autotrader schwab-login      (repeat at least every 7 days:
     Schwab expires the login after 7 days)
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from autotrader.brokers.base import Broker, OrderResult, Position

TOKEN_NAME = "schwab_token.json"
DEFAULT_CALLBACK = "https://127.0.0.1:8182"
REFRESH_TOKEN_DAYS = 7
# Instruments the bot may hold/trade: stocks and ETFs. Schwab's account response
# describes an instrument with `assetType` (EQUITY, COLLECTIVE_INVESTMENT, ...)
# and/or a sub-`type` (the documented example only shows e.g. "SWEEP_VEHICLE").
TRADABLE_ASSET_TYPES = {"EQUITY", "ETF"}
TRADABLE_SUBTYPES = {"EXCHANGE_TRADED_FUND", "COMMON_STOCK", "PREFERRED_STOCK", "DEPOSITORY_RECEIPT",
                     "RESTRICTED_STOCK", "COMPONENT_UNIT", "RIGHT", "WARRANT", "LIMITED_PARTNERSHIP"}
# cash sweep / money market / mutual funds are never treated as tradable positions
EXCLUDED_SUBTYPES = {"SWEEP_VEHICLE", "MONEY_MARKET_FUND", "SAVINGS", "OPEN_END_NON_TAXABLE",
                     "OPEN_END_TAXABLE", "NO_LOAD_NON_TAXABLE", "NO_LOAD_TAXABLE", "UNIT_INVESTMENT_TRUST"}


def is_tradable(inst: dict) -> bool:
    asset, sub = inst.get("assetType"), inst.get("type")
    if sub in EXCLUDED_SUBTYPES:
        return False
    if asset in TRADABLE_ASSET_TYPES or sub in TRADABLE_SUBTYPES:
        return True
    # COLLECTIVE_INVESTMENT covers ETFs but also funds: only ETFs (or unspecified) count
    return asset == "COLLECTIVE_INVESTMENT" and sub in (None, "EXCHANGE_TRADED_FUND")


def _import_auth():
    try:
        from schwab import auth
    except ImportError as e:
        raise RuntimeError('Schwab support needs: pip install "schwab-py>=1.5,<2.0"') from e
    return auth


def _keys() -> tuple[str, str]:
    key, secret = os.getenv("SCHWAB_APP_KEY"), os.getenv("SCHWAB_APP_SECRET")
    if not key or not secret:
        raise RuntimeError("Set SCHWAB_APP_KEY and SCHWAB_APP_SECRET in .env (from developer.schwab.com)")
    return key, secret


def interactive_login(state_dir: str | Path) -> None:
    """Browser-free login: open the printed URL, sign in, paste the final URL back."""
    auth = _import_auth()
    key, secret = _keys()
    token_path = Path(state_dir) / TOKEN_NAME
    token_path.parent.mkdir(parents=True, exist_ok=True)
    if token_path.exists():
        token_path.unlink()  # start a fresh 7-day login
    auth.client_from_manual_flow(key, secret, os.getenv("SCHWAB_CALLBACK_URL", DEFAULT_CALLBACK), str(token_path))
    try:
        os.chmod(token_path, 0o600)
    except OSError:
        pass
    print(f"Logged in to Schwab. Token saved to {token_path}. Log in again within {REFRESH_TOKEN_DAYS} days.")


def login_age_days(state_dir: str | Path) -> float | None:
    p = Path(state_dir) / TOKEN_NAME
    if not p.exists():
        return None
    import json
    try:
        created = json.loads(p.read_text()).get("creation_timestamp")
    except ValueError:
        created = None
    created = created or p.stat().st_mtime
    return (time.time() - created) / 86400


class SchwabBroker(Broker):
    name = "schwab"

    def __init__(self, state_dir: str | Path = "state", client=None, account_number: str | None = None):
        if client is None:
            auth = _import_auth()
            key, secret = _keys()
            token_path = Path(state_dir) / TOKEN_NAME
            if not token_path.exists():
                raise RuntimeError("No Schwab login yet. Run: python -m autotrader schwab-login")
            age = login_age_days(state_dir)
            if age is not None and age >= REFRESH_TOKEN_DAYS:
                raise RuntimeError("Your Schwab login expired (Schwab requires a new login every 7 days). "
                                   "Run: python -m autotrader schwab-login")
            client = auth.client_from_token_file(str(token_path), key, secret)
        self.client = client
        self.account_hash = self._find_account_hash(account_number or os.getenv("SCHWAB_ACCOUNT_NUMBER"))

    @staticmethod
    def _json(resp):
        if getattr(resp, "is_error", False) or getattr(resp, "status_code", 200) >= 400:
            raise RuntimeError(f"Schwab API error {resp.status_code}: {resp.text[:300]}")
        return resp.json()

    def _find_account_hash(self, account_number: str | None) -> str:
        accounts = self._json(self.client.get_account_numbers())
        if not accounts:
            raise RuntimeError("No Schwab accounts are linked to this API app")
        if account_number:
            for a in accounts:
                if str(a.get("accountNumber")) == str(account_number):
                    return a["hashValue"]
            raise RuntimeError("SCHWAB_ACCOUNT_NUMBER not found among your Schwab accounts")
        if len(accounts) > 1:
            raise RuntimeError(f"You have {len(accounts)} Schwab accounts; set SCHWAB_ACCOUNT_NUMBER in .env "
                               f"(accounts ending in {', '.join(str(a.get('accountNumber'))[-4:] for a in accounts)})")
        return accounts[0]["hashValue"]

    def _account(self) -> dict:
        from schwab.client import Client
        data = self._json(self.client.get_account(self.account_hash, fields=[Client.Account.Fields.POSITIONS]))
        return data.get("securitiesAccount", data)

    def get_cash(self) -> float:
        acct = self._account()
        cur, init = acct.get("currentBalances", {}) or {}, acct.get("initialBalances", {}) or {}
        # Cash available WITHOUT borrowing, so the bot never trades on margin.
        # Cash accounts report cashAvailableForTrading; margin accounts report
        # availableFundsNonMarginableTrade. Margin-inclusive fields such as
        # buyingPower / availableFunds / stockBuyingPower are deliberately not used.
        for bal, key in ((cur, "cashAvailableForTrading"), (cur, "availableFundsNonMarginableTrade"),
                         (cur, "cashBalance"), (init, "cashAvailableForTrading"), (init, "cashBalance")):
            if bal.get(key) is not None:
                return max(0.0, float(bal[key]))
        raise RuntimeError("Could not find a cash-only balance in your Schwab account data "
                           f"(fields: {sorted(cur)}). Please report this so it can be added.")

    def get_positions(self) -> dict[str, Position]:
        out = {}
        for p in self._account().get("positions", []) or []:
            inst = p.get("instrument", {}) or {}
            if not is_tradable(inst):
                continue
            qty = float(p.get("longQuantity", 0) or 0)
            if qty > 0 and inst.get("symbol"):
                avg = p.get("averageLongPrice") or p.get("averagePrice") or 0
                out[inst["symbol"]] = Position(inst["symbol"], qty, float(avg))
        return out

    def get_price(self, symbol: str) -> float:
        # Documented QuoteResponse: a map keyed by symbol (even for one symbol), each an
        # EquityResponse whose prices are in the nested `quote` (QuoteEquity) object.
        # No `fields` filter is passed, so `quote` is always included.
        data = self._json(self.client.get_quote(symbol))
        entry = data.get(symbol) or data.get(symbol.upper()) or {}
        q = entry.get("quote") or {}
        for key in ("lastPrice", "mark", "closePrice"):
            if q.get(key):
                return float(q[key])
        if q.get("bidPrice") and q.get("askPrice"):
            return (float(q["bidPrice"]) + float(q["askPrice"])) / 2
        reg = entry.get("regular") or {}
        if reg.get("regularMarketLastPrice"):
            return float(reg["regularMarketLastPrice"])
        raise RuntimeError(f"No Schwab quote for {symbol}")

    def market_order(self, symbol: str, side: str, qty: int) -> OrderResult:
        from schwab.orders.equities import equity_buy_market, equity_sell_market
        from schwab.utils import Utils

        side = side.upper()
        spec = (equity_buy_market if side == "BUY" else equity_sell_market)(symbol, int(qty))
        resp = self.client.place_order(self.account_hash, spec)
        if getattr(resp, "is_error", False) or resp.status_code >= 400:
            return OrderResult(symbol, side, qty, "rejected",
                               raw={"status": resp.status_code, "error": resp.text[:500]})
        try:
            oid = Utils(self.client, self.account_hash).extract_order_id(resp)
        except Exception:
            oid = None
        return OrderResult(symbol, side, qty, "submitted", broker_id=str(oid) if oid else None)
