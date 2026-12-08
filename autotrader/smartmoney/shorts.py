"""Short sellers: FINRA short interest, daily short-sale volume, and shares outstanding."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from autotrader.smartmoney.http import DataError, Http, cached_json
from autotrader.smartmoney.tickers import lookup

FINRA = "https://api.finra.org/data/group/otcMarket/name/"


def _finra(http: Http, dataset: str, field: str, symbol: str, date_field: str, start: date, end: date):
    body = {"limit": 5000,
            "compareFilters": [{"compareType": "equal", "fieldName": field,
                                "fieldValue": symbol.upper().replace("-", ".")}],
            "dateRangeFilters": [{"fieldName": date_field, "startDate": start.isoformat(), "endDate": end.isoformat()}]}
    return http.post_json(FINRA + dataset, body) or []


def short_interest(http: Http, symbol: str, months: int = 12, today: date | None = None) -> list[dict]:
    end = today or date.today()
    rows = _finra(http, "consolidatedShortInterest", "symbolCode", symbol, "settlementDate",
                  end - timedelta(days=31 * months), end)
    by_date = {}
    for r in rows:  # one row per settlement date (keep the largest market listing if duplicated)
        d = r["settlementDate"]
        if d not in by_date or (r.get("currentShortPositionQuantity") or 0) > by_date[d]["short_shares"]:
            by_date[d] = {"date": d, "short_shares": r.get("currentShortPositionQuantity") or 0,
                          "previous": r.get("previousShortPositionQuantity"),
                          "change_pct": r.get("changePercent"),
                          "days_to_cover": r.get("daysToCoverQuantity"),
                          "avg_volume": r.get("averageDailyVolumeQuantity")}
    return [by_date[d] for d in sorted(by_date)]


def short_volume(http: Http, symbol: str, days: int = 45, today: date | None = None) -> list[dict]:
    end = today or date.today()
    rows = _finra(http, "regShoDaily", "securitiesInformationProcessorSymbolIdentifier", symbol,
                  "tradeReportDate", end - timedelta(days=days), end)
    agg = defaultdict(lambda: [0.0, 0.0])
    for r in rows:
        a = agg[r["tradeReportDate"]]
        a[0] += r.get("shortParQuantity") or 0
        a[1] += r.get("totalParQuantity") or 0
    return [{"date": d, "short": round(s), "total": round(t), "ratio": round(100 * s / t, 1) if t else None}
            for d, (s, t) in sorted(agg.items())]


def shares_outstanding(http: Http, cache_dir: Path, symbol: str) -> float | None:
    info = lookup(http, cache_dir, symbol)
    if not info:
        return None
    cik = info["cik"]
    try:
        data = cached_json(cache_dir / "shares" / f"{cik}.json", 7 * 86400, lambda: http.get_json(
            f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/dei/EntityCommonStockSharesOutstanding.json"))
    except DataError:
        return None  # ETFs and some filers don't report it
    pts = (data.get("units") or {}).get("shares") or []
    if not pts:
        return None
    latest = max(p["end"] for p in pts)
    # companies with several share classes report one value per class on the same date
    return float(sum({p["val"] for p in pts if p["end"] == latest and p.get("filed") == max(
        q.get("filed", "") for q in pts if q["end"] == latest)}))


def short_activity(http: Http, cache_dir: Path, symbol: str, today: date | None = None) -> dict:
    si = short_interest(http, symbol, today=today)
    vol = short_volume(http, symbol, today=today)
    out = {"available": bool(si or vol), "interest": si, "volume": vol}
    so = shares_outstanding(http, cache_dir, symbol)
    out["shares_outstanding"] = so
    if si:
        last = si[-1]
        out["latest"] = last
        out["pct_of_shares"] = round(100 * last["short_shares"] / so, 2) if so else None
        ago = [r for r in si if r["date"] <= (date.fromisoformat(last["date"]) - timedelta(days=28)).isoformat()]
        if ago and ago[-1]["short_shares"]:
            out["change_1m_pct"] = round(100 * (last["short_shares"] / ago[-1]["short_shares"] - 1), 1)
        else:
            out["change_1m_pct"] = None
    if len(vol) >= 10:
        recent = [v["ratio"] for v in vol[-5:] if v["ratio"] is not None]
        before = [v["ratio"] for v in vol[-25:-5] if v["ratio"] is not None]
        if recent and before:
            out["volume_ratio_5d"] = round(sum(recent) / len(recent), 1)
            out["volume_ratio_prior"] = round(sum(before) / len(before), 1)
    return out
