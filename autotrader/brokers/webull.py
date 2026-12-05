"""Webull broker via the UNOFFICIAL `webull` library.

Supports Webull's paper-trading account (config: webull.paper: true, the
default) and real accounts. Automated access may conflict with Webull's
terms of service, and the library can break when Webull changes its API.

Install:  pip install webull
First run `python -m autotrader webull-login` to complete Webull's MFA
and security question; the session token is saved under state/.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from autotrader.brokers.base import Broker, OrderResult, Position


def _client(paper: bool):
    try:
        from webull import paper_webull, webull
    except ImportError as e:
        raise RuntimeError("Webull support needs: pip install webull") from e
    return paper_webull() if paper else webull()


def interactive_login(state_dir: str | Path, paper: bool) -> None:
    """One-time login with MFA code + security question; saves a token."""
    user = os.getenv("WEBULL_USERNAME") or input("Webull username (email or +1-phone): ")
    pw = os.getenv("WEBULL_PASSWORD") or input("Webull password: ")
    device = os.getenv("WEBULL_DEVICE_NAME", "auto-trader")
    wb = _client(paper)
    wb.get_mfa(user)
    code = input("Enter the verification code Webull just sent you: ").strip()
    qid = answer = ""
    sec = wb.get_security(user)
    if sec:
        q = sec[0] if isinstance(sec, list) else sec
        print("Security question:", q.get("questionName", q))
        qid = str(q.get("questionId", ""))
        answer = input("Answer: ").strip()
    token_path = Path(state_dir) / "webull_token.json"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    res = wb.login(user, pw, device_name=device, mfa=code, question_id=qid,
                   question_answer=answer)
    if "accessToken" not in res:
        raise RuntimeError(f"Webull login failed: {res}")
    token_path.write_text(json.dumps(res))
    print(f"Logged in. Token saved to {token_path}")


class WebullBroker(Broker):
    name = "webull"

    def __init__(self, state_dir: str | Path = "state", paper: bool = True):
        self.paper = paper
        self.wb = _client(paper)
        token_path = Path(state_dir) / "webull_token.json"
        if not token_path.exists():
            raise RuntimeError("No Webull session. Run: python -m autotrader webull-login")
        t = json.loads(token_path.read_text())
        self.wb.api_login(access_token=t["accessToken"], refresh_token=t["refreshToken"],
                          token_expire=t["tokenExpireTime"], uuid=t["uuid"])
        refreshed = self.wb.refresh_login()
        if isinstance(refreshed, dict) and "accessToken" in refreshed:
            t.update(refreshed)
            token_path.write_text(json.dumps(t))
        if not paper:
            pin = os.getenv("WEBULL_TRADE_PIN")
            if not pin or not self.wb.get_trade_token(pin):
                raise RuntimeError("Set a valid WEBULL_TRADE_PIN in .env for real-money Webull trading")

    def _account(self) -> dict:
        return self.wb.get_account() or {}

    def get_cash(self) -> float:
        acct = self._account()
        for key in ("usableCash", "cashBalance"):
            if key in acct:
                return float(acct[key])
        for m in acct.get("accountMembers", []):
            if m.get("key") in ("usableCash", "cashBalance", "dayBuyingPower"):
                return float(m["value"])
        raise RuntimeError(f"Could not read Webull cash balance: {list(acct)}")

    def get_positions(self) -> dict[str, Position]:
        out = {}
        for p in self._account().get("positions", []) or []:
            sym = (p.get("ticker") or {}).get("symbol")
            qty = float(p.get("position", 0))
            if sym and qty > 0:
                out[sym] = Position(sym, qty, float(p.get("costPrice", 0) or 0))
        return out

    def get_price(self, symbol: str) -> float:
        q = self.wb.get_quote(stock=symbol) or {}
        for key in ("close", "pPrice", "price"):
            if q.get(key):
                return float(q[key])
        raise RuntimeError(f"No Webull price for {symbol}: {q}")

    def market_order(self, symbol: str, side: str, qty: int) -> OrderResult:
        res = self.wb.place_order(stock=symbol, action=side.upper(), orderType="MKT",
                                  enforce="DAY", quant=qty, outsideRegularTradingHour=False) or {}
        ok = res.get("success", True) and ("orderId" in res or "data" in res)
        oid = str(res.get("orderId") or (res.get("data") or {}).get("orderId", "")) if isinstance(res, dict) else ""
        return OrderResult(symbol, side.upper(), qty, "submitted" if ok else "rejected",
                           broker_id=oid or None, raw=res)
