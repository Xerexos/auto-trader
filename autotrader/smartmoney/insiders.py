"""Company insiders' trades from SEC Form 4 filings."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

from autotrader.smartmoney.http import Http, cached_json
from autotrader.smartmoney.tickers import lookup

CODES = {
    "P": "Open-market buy", "S": "Open-market sale", "A": "Award / grant", "M": "Option exercise",
    "F": "Shares withheld for tax", "G": "Gift", "D": "Returned to company", "C": "Conversion",
    "X": "Option exercise", "J": "Other", "W": "Inheritance", "I": "Discretionary",
}


def _t(el, path: str) -> str | None:
    x = el.find(path)
    if x is None:
        return None
    v = x.find("value")
    txt = (v.text if v is not None else x.text) or ""
    return txt.strip() or None


def _f(s: str | None) -> float | None:
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


def parse_form4(xml: str) -> list[dict]:
    """Return one dict per non-derivative transaction in a Form 4 XML document."""
    root = ET.fromstring(xml)
    owners, roles = [], set()
    for o in root.findall("reportingOwner"):
        owners.append(_t(o, "reportingOwnerId/rptOwnerName") or "?")
        rel = o.find("reportingOwnerRelationship")
        if rel is None:
            continue
        if (_t(rel, "officerTitle")):
            roles.add(_t(rel, "officerTitle"))
        elif _t(rel, "isOfficer") in ("1", "true"):
            roles.add("Officer")
        if _t(rel, "isDirector") in ("1", "true"):
            roles.add("Director")
        if _t(rel, "isTenPercentOwner") in ("1", "true"):
            roles.add("10% owner")
    issuer_cik = int(_t(root, "issuer/issuerCik") or 0)
    notes = " ".join((n.text or "") for n in root.iter("footnote")).lower()
    plan = _t(root, "aff10b5One") in ("1", "true") or "10b5-1" in notes
    out = []
    for tx in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = _t(tx, "transactionCoding/transactionCode")
        shares = _f(_t(tx, "transactionAmounts/transactionShares"))
        price = _f(_t(tx, "transactionAmounts/transactionPricePerShare"))
        out.append({
            "date": _t(tx, "transactionDate"),
            "insider": "; ".join(owners),
            "role": ", ".join(sorted(roles)) or "Insider",
            "code": code,
            "type": CODES.get(code or "", code or "?"),
            "acquired": _t(tx, "transactionAmounts/transactionAcquiredDisposedCode") == "A",
            "shares": shares,
            "price": price,
            "value": round(shares * price, 2) if shares and price else None,
            "owned_after": _f(_t(tx, "postTransactionAmounts/sharesOwnedFollowingTransaction")),
            "planned": plan,
            "issuer_cik": issuer_cik,
        })
    return out


def _doc_url(cik: int, acc: str, primary: str) -> str:
    parts = primary.split("/")
    if len(parts) > 1 and parts[0].lower().startswith("xsl"):
        primary = "/".join(parts[1:])  # the xsl folder is the rendered HTML; the raw XML sits beside it
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{primary}"


def insider_activity(http: Http, cache_dir: Path, symbol: str, days: int = 90,
                     max_filings: int = 80, today: date | None = None) -> dict:
    info = lookup(http, cache_dir, symbol)
    if not info:
        return {"available": False, "reason": f"{symbol} isn't in the SEC's company list (ETFs and funds have no insiders)."}
    cik = info["cik"]
    subs = cached_json(cache_dir / "submissions" / f"{cik}.json", 6 * 3600,
                       lambda: http.get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json"))
    recent = subs.get("filings", {}).get("recent", {})
    cutoff = ((today or date.today()) - timedelta(days=days)).isoformat()
    filings = [(recent["accessionNumber"][i], recent["primaryDocument"][i], recent["filingDate"][i])
               for i, form in enumerate(recent.get("form", []))
               if form == "4" and recent["filingDate"][i] >= cutoff][:max_filings]
    txs = []
    fdir = cache_dir / "form4"
    fdir.mkdir(parents=True, exist_ok=True)
    for acc, primary, filed in filings:
        p = fdir / f"{acc}.v2.json"
        if p.exists():
            rows = json.loads(p.read_text())
        else:
            try:
                rows = parse_form4(http.get_text(_doc_url(cik, acc, primary)))
            except ET.ParseError:
                rows = []
            p.write_text(json.dumps(rows))
        for r in rows:
            if r.get("issuer_cik") and r["issuer_cik"] != cik:
                continue  # filed by this company as an owner of ANOTHER company's stock
            txs.append({**r, "filed": filed,
                        "url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=4"})
    txs.sort(key=lambda r: (r["date"] or "", r["filed"]), reverse=True)
    return {"available": True, "company": info["title"], "cik": cik, "days": days,
            "filings": len(filings), "transactions": txs, "summary": summarize(txs)}


def summarize(txs: list[dict]) -> dict:
    buys = [t for t in txs if t["code"] == "P"]
    sells = [t for t in txs if t["code"] == "S"]
    unplanned = [t for t in sells if not t["planned"]]
    v = lambda rows: round(sum(t["value"] or 0 for t in rows), 2)  # noqa: E731
    return {
        "buys": len(buys), "buy_value": v(buys), "buyers": len({t["insider"] for t in buys}),
        "sells": len(sells), "sell_value": v(sells), "sellers": len({t["insider"] for t in sells}),
        "unplanned_sell_value": v(unplanned),
        "planned_sell_pct": round(100 * (1 - v(unplanned) / v(sells)), 1) if v(sells) else None,
        "net_value": round(v(buys) - v(sells), 2),
    }
