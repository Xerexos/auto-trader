"""Ticker <-> SEC company (CIK) and 13F security (CUSIP) lookups."""
from __future__ import annotations

import re
from pathlib import Path

from autotrader.smartmoney.http import Http, cached_json

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"

# 13F reports list securities by CUSIP, not ticker. Many ETFs appear only under generic
# trust names ("ISHARES TR") and some companies have several share classes under one
# name, so those are mapped explicitly. Each was checked against the SEC 13F data.
KNOWN_CUSIPS = {
    "GOOGL": "02079K305", "GOOG": "02079K107", "BRK-B": "084670702", "BRK-A": "084670108",
    "SPY": "78462F103", "QQQ": "46090E103", "IWM": "464287655", "DIA": "78467X109",
    "VTI": "922908769", "VOO": "922908363", "IVV": "464287200", "IJH": "464287507",
    "XLE": "81369Y506", "XLF": "81369Y605", "XLK": "81369Y803", "XBI": "78464A870",
    "GLD": "78463V107", "BND": "921937835", "VWO": "922042858", "IEMG": "46434G103",
    "EEM": "464287234", "SPLV": "46138E354",
}

_DROP = {"INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LIMITED", "PLC",
         "CL", "CLASS", "COM", "NEW", "THE", "SA", "NV", "AG", "SE", "LP", "LLC", "HLDGS",
         "HOLDINGS", "GROUP", "GRP", "ETF", "TR", "TRUST", "FD", "FUND", "SHS", "ORD", "ADR", "SPON",
         "SPONSORED", "ADS", "DEL", "A", "B", "C"}


_ABBR = {"INTL": "INTERNATIONAL", "INTERNATL": "INTERNATIONAL", "TECHNOLOGIES": "TECHNOLOGY",
         "TECH": "TECHNOLOGY", "TECHS": "TECHNOLOGY", "PHARMACEUTICALS": "PHARMA", "PHARMACEUTICAL": "PHARMA",
         "SYS": "SYSTEMS", "SVCS": "SERVICES", "SVC": "SERVICES", "MGMT": "MANAGEMENT", "FINL": "FINANCIAL",
         "COMMUNICATIONS": "COMM", "COMMUNICATION": "COMM", "COMMNS": "COMM", "ENTMT": "ENTERTAINMENT",
         "BANCORPORATION": "BANCORP", "LABS": "LABORATORIES", "INDS": "INDUSTRIES", "AMER": "AMERICA",
         "AMERN": "AMERICAN", "NATL": "NATIONAL", "MFG": "MANUFACTURING", "PPTYS": "PROPERTIES",
         "RES": "RESOURCES", "MATLS": "MATERIALS", "MATL": "MATERIALS", "PETE": "PETROLEUM", "SOLUTIONS": "SOLUTION", "THERAPEUTICS": "THERAPEUT", "THERAPEUTIC": "THERAPEUT"}


def norm_name(name: str) -> str:
    n = re.sub(r"\s/[A-Z]{2,3}/?.*$", "", str(name).upper())  # "APPLIED MATERIALS INC /DE"
    words = re.sub(r"[^A-Z0-9 ]", " ", n.replace("&", "")).split()
    return " ".join(_ABBR.get(w, w) for w in words if w not in _DROP)


def name_key(name: str) -> str:
    """Spacing-insensitive key ("EXXON MOBIL" == "EXXONMOBIL")."""
    return norm_name(name).replace(" ", "")


def sec_symbol(symbol: str) -> str:
    return symbol.upper().replace(".", "-").replace("/", "-")


def company_tickers(http: Http, cache_dir: Path) -> dict[str, dict]:
    data = cached_json(cache_dir / "company_tickers.json", 7 * 86400, lambda: http.get_json(TICKERS_URL))
    out: dict[str, dict] = {}
    for row in data.values():
        out.setdefault(row["ticker"].upper(), {"cik": int(row["cik_str"]), "title": row["title"]})
    return out


def lookup(http: Http, cache_dir: Path, symbol: str) -> dict | None:
    """{cik, title, class_rank, classes}: class_rank is this ticker's position among the
    company's tickers in the SEC list (the most widely held class comes first)."""
    tickers = company_tickers(http, cache_dir)
    sym = sec_symbol(symbol)
    info = tickers.get(sym)
    if not info:
        return None
    sib = [t for t, i in tickers.items() if i["cik"] == info["cik"]]
    return {**info, "class_rank": sib.index(sym), "classes": len(sib)}


def name_to_ticker(tickers: dict[str, dict]) -> dict[str, str]:
    """Normalized company name -> ticker. The SEC file is ordered by size, so the main share class wins."""
    out: dict[str, str] = {}
    for t, info in tickers.items():
        out.setdefault(name_key(info["title"]), t)
    for t, c in KNOWN_CUSIPS.items():
        out.setdefault("cusip:" + c, t)
    return out
