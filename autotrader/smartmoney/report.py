"""Combine insiders, short sellers and institutions into one report with plain-English signals."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from autotrader.smartmoney import institutions, insiders, shorts
from autotrader.smartmoney.http import DataError, Http, user_agent
from autotrader.smartmoney.tickers import company_tickers, lookup, name_key, name_to_ticker


def cache_dir(cfg: dict) -> Path:
    p = Path(cfg.get("state_dir", "state")) / "smartmoney"
    p.mkdir(parents=True, exist_ok=True)
    return p


def settings(cfg: dict) -> dict:
    sm = cfg.get("smart_money") or {}
    return {"top_institutions": int(sm.get("top_institutions") or 200),
            "insider_days": int(sm.get("insider_days") or 90),
            "cusips": {str(k).upper(): v for k, v in (sm.get("cusips") or {}).items()}}


def _safe(fn):
    try:
        return fn()
    except DataError as e:
        return {"available": False, "reason": str(e)}


def symbol_report(cfg: dict, symbol: str, top_n: int | None = None, http: Http | None = None,
                  today: date | None = None) -> dict:
    s = settings(cfg)
    top_n = top_n or s["top_institutions"]
    http = http or Http(user_agent(cfg))
    cd = cache_dir(cfg)
    symbol = symbol.upper().strip()
    info = _safe(lambda: lookup(http, cd, symbol) or {})
    if info.get("available") is False:
        info = {}
    title = info.get("title")
    ins = _safe(lambda: insiders.insider_activity(http, cd, symbol, days=s["insider_days"], today=today))
    sh = _safe(lambda: shorts.short_activity(http, cd, symbol, today=today))
    pair = institutions.load_pair(cd)
    inst = (institutions.symbol_summary(pair, symbol, title, top_n, s["cusips"],
                                        info.get("class_rank", 0), info.get("classes", 1)) if pair else
            {"available": False, "missing": True,
             "reason": "Institutional data hasn't been downloaded yet."})
    rep = {"symbol": symbol, "company": title, "insiders": ins, "shorts": sh, "institutions": inst,
           "congress": _safe(lambda: _congress(cd, symbol))}
    rep["signals"] = signals(rep)
    bull = sum(1 for x in rep["signals"] if x["tone"] == "bull")
    bear = sum(1 for x in rep["signals"] if x["tone"] == "bear")
    rep["lean"] = "bullish" if bull > bear else "bearish" if bear > bull else "mixed" if bull else "neutral"
    return rep


def _congress(cd: Path, symbol: str) -> dict:
    from autotrader.smartmoney import congress
    try:
        rows, stats = congress.load(cd)
    except Exception as e:  # never let this optional section break the whole report
        return {"available": False, "reason": f"Couldn't read the Congress data: {e}"}
    if not stats["read"]:
        return {"available": False, "missing": True,
                "reason": "Congress trades haven't been downloaded yet."}
    return {"available": True, **congress.ticker_summary(rows, symbol, days=90), "updated": stats["updated"]}


def _m(v: float) -> str:
    a = abs(v)
    return ("$%.1fB" % (a / 1e9) if a >= 1e9 else "$%.1fM" % (a / 1e6) if a >= 1e6 else
            "$%.0fK" % (a / 1e3) if a >= 1e3 else "$%.0f" % a)


def signals(rep: dict) -> list[dict]:
    """Rule-of-thumb readings of the data. Each has a tone: bull, bear or info."""
    out = []
    add = lambda tone, text: out.append({"tone": tone, "text": text})  # noqa: E731

    ins = rep["insiders"]
    if ins.get("available"):
        sm = ins["summary"]
        if sm["buyers"] >= 2:
            add("bull", f"{sm['buyers']} different insiders bought shares on the open market "
                        f"({_m(sm['buy_value'])}) in the last {ins['days']} days. Several insiders buying "
                        f"with their own money is one of the stronger insider signals.")
        elif sm["buys"]:
            add("bull", f"An insider bought {_m(sm['buy_value'])} of shares on the open market.")
        if sm["unplanned_sell_value"] >= 1e6 and sm["sellers"] >= 3:
            add("bear", f"{sm['sellers']} insiders sold {_m(sm['unplanned_sell_value'])} outside of "
                        f"pre-scheduled (10b5-1) plans.")
        elif sm["sells"]:
            plan = (f", {sm['planned_sell_pct']:.0f}% of it under pre-scheduled 10b5-1 plans"
                    if sm["planned_sell_pct"] is not None else "")
            add("info", f"Insiders sold {_m(sm['sell_value'])}{plan}. Insider selling is common "
                        f"(taxes, diversification) and is a weak signal on its own.")

    sh = rep["shorts"]
    if sh.get("available") and sh.get("latest"):
        c = sh.get("change_1m_pct")
        if c is not None and c >= 20:
            add("bear", f"Short interest rose {c:.0f}% in about a month: more traders are betting the price falls.")
        elif c is not None and c <= -20:
            add("bull", f"Short interest fell {abs(c):.0f}% in about a month: short sellers are covering.")
        pct = sh.get("pct_of_shares")
        if pct is not None and pct >= 10:
            add("bear", f"Heavily shorted: {pct:.1f}% of shares are sold short.")
        dtc = sh["latest"].get("days_to_cover")
        if dtc and dtc >= 5:
            add("info", f"It would take {dtc:.1f} days of normal volume for shorts to buy back. "
                        f"Crowded shorts can spike sharply if the price rises (a short squeeze).")
        r5, rp = sh.get("volume_ratio_5d"), sh.get("volume_ratio_prior")
        if r5 is not None and rp is not None and r5 - rp >= 10:
            add("bear", f"Short-sale share of daily volume jumped to {r5:.0f}% (from {rp:.0f}% before).")

    cg = rep.get("congress") or {}
    if cg.get("available") and (cg["buys"] or cg["sells"]):
        who = lambda names: ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")  # noqa: E731
        parts = []
        if cg["buyers"]:
            parts.append(f"bought by {who(cg['buyers'])}")
        if cg["sellers"]:
            parts.append(f"sold by {who(cg['sellers'])}")
        add("info", f"Members of Congress reported {cg['buys']} buy(s) and {cg['sells']} sale(s) in the last "
                    f"{cg['days']} days: {'; '.join(parts)}. Trades are reported up to 45 days late, and "
                    f"copying them hasn't reliably beaten the market.")

    inst = rep["institutions"]
    t = inst.get("top") if inst.get("available") else None
    if t and t.get("net_pct") is not None:
        n = inst["top_n"]
        if t["net_pct"] >= 5:
            add("bull", f"The {n} largest institutions increased their combined holding by {t['net_pct']:.1f}% "
                        f"last quarter ({t['new']} new positions, {t['sold_out']} sold out).")
        elif t["net_pct"] <= -5:
            add("bear", f"The {n} largest institutions cut their combined holding by {abs(t['net_pct']):.1f}% "
                        f"last quarter ({t['sold_out']} sold out, {t['new']} new positions).")
        if t.get("put_holders", 0) - t.get("prev_put_holders", 0) >= 3 and \
                t.get("put_holders", 0) > t.get("call_holders", 0):
            add("bear", f"More of the largest institutions hold put options (bets on a fall): "
                        f"{t['prev_put_holders']} → {t['put_holders']}.")
    return out


# ---------------------------------------------------------------- market-wide
def market_report(cfg: dict, top_n: int | None = None, http: Http | None = None) -> dict:
    s = settings(cfg)
    cd = cache_dir(cfg)
    pair = institutions.load_pair(cd)
    if not pair:
        return {"available": False, "missing": True, "reason": "Institutional data hasn't been downloaded yet."}
    http = http or Http(user_agent(cfg))
    try:
        n2t = name_to_ticker(company_tickers(http, cd))
    except DataError:
        n2t = {}
    rev = {v: k for k, v in s["cusips"].items()}
    return institutions.market_moves(pair, top_n or s["top_institutions"],
                                     ticker_of=lambda c, nm: rev.get(c) or n2t.get("cusip:" + c) or n2t.get(name_key(nm)))
