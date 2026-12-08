"""Big institutions' holdings from the SEC's quarterly Form 13F data sets.

Every investment manager with over $100M in US stocks files a 13F each quarter, within
45 days of quarter end. The SEC publishes all of them as one zip per quarter (~100 MB).
`refresh()` downloads the two newest quarters and boils each down to small summary files:

  filers.csv       every filer: CIK, name, portfolio value, rank by size
  holders.csv.gz   per security (CUSIP): number of holders, shares, value, call/put holders
  top.csv.gz       holdings of the largest TOP_STORE filers, for quarter-over-quarter changes
  names.csv.gz     CUSIP -> issuer name and share class
"""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from autotrader.smartmoney.http import Http
from autotrader.smartmoney.tickers import KNOWN_CUSIPS, name_key, norm_name

INDEX_URL = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"
TOP_STORE = 300
CHUNK = 200_000
PC = {"": 0, "CALL": 1, "PUT": 2}


# ------------------------------------------------------------------ datasets
def list_datasets(http: Http) -> list[dict]:
    html = http.get_text(INDEX_URL)
    out = {}
    for href in re.findall(r'href="([^"]+?_form13f\.zip)"', html):
        m = re.search(r"(\d{2}[a-z]{3}\d{4})-(\d{2}[a-z]{3}\d{4})_form13f\.zip", href)
        if not m:
            continue
        end = datetime.strptime(m.group(2), "%d%b%Y").date()
        out[m.group(0)] = {"key": m.group(0).replace("_form13f.zip", ""), "end": end.isoformat(),
                           "url": href if href.startswith("http") else "https://www.sec.gov" + href}
    return sorted(out.values(), key=lambda d: d["end"], reverse=True)


def processed(cache_dir: Path) -> list[dict]:
    """Processed quarters, newest first."""
    base = cache_dir / "13f"
    out = []
    for meta in base.glob("*/meta.json") if base.exists() else []:
        out.append(json.loads(meta.read_text()))
    return sorted(out, key=lambda m: m["period"], reverse=True)


def refresh(http: Http, cache_dir: Path, quarters: int = 2, progress=None) -> list[dict]:
    say = progress or (lambda msg, frac=None: None)
    say("Checking the SEC for new 13F data…")
    sets = list_datasets(http)[:quarters]
    if not sets:
        raise RuntimeError("Couldn't find the SEC's 13F data sets page.")
    base = cache_dir / "13f"
    base.mkdir(parents=True, exist_ok=True)
    have = {m["dataset"] for m in processed(cache_dir)}
    for i, ds in enumerate(sets):
        if ds["key"] in have:
            continue
        z = base / f"{ds['key']}.zip"
        label = f"quarter {i + 1} of {len(sets)}"
        http.download(ds["url"], z, lambda d, t: say(
            f"Downloading {label}: {d / 1e6:.0f} of {t / 1e6:.0f} MB" if t else f"Downloading {label}…",
            (d / t) if t else None))
        say(f"Processing {label} (this takes a minute)…", None)
        try:
            process_zip(z, base, ds["key"])
        finally:
            z.unlink(missing_ok=True)
    # keep only the newest `quarters` processed sets
    keep = {m["dataset"] for m in processed(cache_dir)[:quarters]}
    for d in base.iterdir():
        if d.is_dir() and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)
    say("Done.", 1.0)
    return processed(cache_dir)


# ------------------------------------------------------------------ processing
def _read(z: zipfile.ZipFile, name: str, **kw) -> pd.DataFrame:
    return pd.read_csv(z.open(name), sep="\t", dtype=str, keep_default_na=False, **kw)


def process_zip(zip_path: Path, out_base: Path, key: str) -> dict:
    with zipfile.ZipFile(zip_path) as z:
        sub = _read(z, "SUBMISSION.tsv")
        sub = sub[sub.SUBMISSIONTYPE == "13F-HR"].copy()
        period = sub.PERIODOFREPORT.mode().iloc[0]
        sub = sub[sub.PERIODOFREPORT == period].copy()
        sub["fd"] = pd.to_datetime(sub.FILING_DATE, format="%d-%b-%Y", errors="coerce")
        sub = sub.sort_values("fd").drop_duplicates("CIK", keep="last")  # newest original filing per manager
        cover = _read(z, "COVERPAGE.tsv", usecols=["ACCESSION_NUMBER", "FILINGMANAGER_NAME"])
        sub = sub.merge(cover, on="ACCESSION_NUMBER", how="left")
        acc_id = {a: i for i, a in enumerate(sub.ACCESSION_NUMBER)}

        cusip_id: dict[str, int] = {}
        parts, name_counts = [], Counter()
        cols = ["ACCESSION_NUMBER", "NAMEOFISSUER", "TITLEOFCLASS", "CUSIP", "VALUE", "SSHPRNAMT",
                "SSHPRNAMTTYPE", "PUTCALL"]
        for ch in pd.read_csv(z.open("INFOTABLE.tsv"), sep="\t", dtype=str, keep_default_na=False,
                              usecols=cols, chunksize=CHUNK):
            ch = ch[(ch.SSHPRNAMTTYPE == "SH") & ch.ACCESSION_NUMBER.isin(acc_id)]
            if ch.empty:
                continue
            ch = ch.assign(CUSIP=ch.CUSIP.str.upper().str.strip())
            for c in ch.CUSIP.unique():
                if c not in cusip_id:
                    cusip_id[c] = len(cusip_id)
            name_counts.update(ch.groupby(["CUSIP", "NAMEOFISSUER", "TITLEOFCLASS"]).size().to_dict())
            parts.append(pd.DataFrame({
                "acc": ch.ACCESSION_NUMBER.map(acc_id).astype("int32"),
                "cid": ch.CUSIP.map(cusip_id).astype("int32"),
                "pc": ch.PUTCALL.str.upper().str.strip().map(PC).fillna(0).astype("int8"),
                "value": pd.to_numeric(ch.VALUE, errors="coerce").fillna(0),
                "shares": pd.to_numeric(ch.SSHPRNAMT, errors="coerce").fillna(0),
            }).groupby(["acc", "cid", "pc"], as_index=False).sum())
    h = pd.concat(parts, ignore_index=True).groupby(["acc", "cid", "pc"], as_index=False).sum()
    del parts
    cusips = np.array(list(cusip_id), dtype=object)

    # Some managers report values in thousands of dollars (the pre-2023 rule) or otherwise
    # off by a power of ten. Compare each filer's implied prices with the market median.
    stock = h[(h.pc == 0) & (h.shares > 0) & (h.value > 0)]
    px = stock.value / stock.shares
    med = px.groupby(stock.cid).median()
    ratio = (px / stock.cid.map(med)).groupby(stock.acc).median()
    scale = ratio.apply(lambda r: 10 ** round(np.log10(r)) if r > 30 or r < 1 / 30 else 1.0)
    h["value"] = h.value / h.acc.map(scale).fillna(1.0)

    # Then drop filings whose rows mostly disagree with market prices (shares and values
    # mixed up), and single rows that are wildly off. Both happen in raw 13F data.
    stock = h[(h.pc == 0) & (h.shares > 0) & (h.value > 0)]
    lr = np.log((stock.value / stock.shares) / stock.cid.map(med)).abs()
    consistent = (lr < np.log(1.5)).groupby(stock.acc).mean()
    bad_acc = set(consistent[consistent < 0.5].index)
    bad_rows = lr[lr > np.log(5)].index
    h = h.drop(index=bad_rows)
    h = h[~h.acc.isin(bad_acc)]

    # per-filer totals and ranking
    tot = h.groupby("acc").agg(value=("value", "sum"), positions=("cid", "nunique"))
    filers = pd.DataFrame({
        "cik": sub.CIK.astype(int).values, "name": sub.FILINGMANAGER_NAME.fillna("").values,
        "filed": sub.fd.dt.date.astype(str).values,
    }, index=range(len(sub))).join(tot).fillna({"value": 0, "positions": 0})
    filers = filers[~filers.index.isin(bad_acc)]
    filers = filers.sort_values("value", ascending=False).reset_index(names="acc")
    filers["rank"] = np.arange(1, len(filers) + 1)

    # per-security holder counts across all filers
    def side(pc, pre):
        g = h[h.pc == pc].groupby("cid").agg(**{f"{pre}holders": ("acc", "nunique"),
                                                 f"{pre}shares": ("shares", "sum"),
                                                 f"{pre}value": ("value", "sum")})
        return g
    holders = side(0, "").join(side(1, "call_"), how="outer").join(side(2, "put_"), how="outer").fillna(0)
    holders["price"] = med
    holders.insert(0, "cusip", cusips[holders.index])

    top_acc = set(filers.acc[filers["rank"] <= TOP_STORE])
    top = h[h.acc.isin(top_acc)].copy()
    top["cik"] = top.acc.map(dict(zip(filers.acc, filers.cik)))
    top["cusip"] = cusips[top.cid.values]
    top = top[["cik", "cusip", "pc", "shares", "value"]]

    nc = pd.DataFrame([(*k, n) for k, n in name_counts.items()],
                      columns=["CUSIP", "NAMEOFISSUER", "TITLEOFCLASS", "n"])
    del name_counts
    nc = nc.sort_values("n", ascending=False).drop_duplicates("CUSIP")
    names = nc.rename(columns={"CUSIP": "cusip", "NAMEOFISSUER": "name", "TITLEOFCLASS": "title"})[
        ["cusip", "name", "title"]]

    out = out_base / key
    out.mkdir(parents=True, exist_ok=True)
    filers.drop(columns="acc").to_csv(out / "filers.csv", index=False)
    holders.round(2).to_csv(out / "holders.csv.gz", index=False)
    top.to_csv(out / "top.csv.gz", index=False)
    names.to_csv(out / "names.csv.gz", index=False)
    per = datetime.strptime(period, "%d-%b-%Y").date().isoformat()
    meta = {"dataset": key, "period": per, "filers": int(len(filers)), "excluded_filers": len(bad_acc),
            "dropped_rows": int(len(bad_rows)),
            "securities": int(len(holders)), "processed": datetime.now().isoformat(timespec="seconds")}
    (out / "meta.json").write_text(json.dumps(meta))
    return meta


# ------------------------------------------------------------------ analysis
class Quarter:
    def __init__(self, folder: Path):
        self.meta = json.loads((folder / "meta.json").read_text())
        self.period = self.meta["period"]
        self.filers = pd.read_csv(folder / "filers.csv")
        self.holders = pd.read_csv(folder / "holders.csv.gz", dtype={"cusip": str}).set_index("cusip")
        self.top = pd.read_csv(folder / "top.csv.gz", dtype={"cusip": str})
        self.names = pd.read_csv(folder / "names.csv.gz", dtype=str, keep_default_na=False).set_index("cusip")
        # CUSIPs that are real securities (held as shares); option-only CUSIPs are not in here
        hh = self.holders
        self.stock_cusips = set(hh.index[(hh.holders >= 5) & (hh.holders >= hh.call_holders + hh.put_holders)])


_cache: dict[tuple, tuple] = {}


def load_pair(cache_dir: Path) -> tuple[Quarter, Quarter | None] | None:
    metas = processed(cache_dir)
    if not metas:
        return None
    key = tuple((m["dataset"], m["processed"]) for m in metas[:2])
    if key not in _cache:
        _cache.clear()
        qs = [Quarter(cache_dir / "13f" / m["dataset"]) for m in metas[:2]]
        _cache[key] = (qs[0], qs[1] if len(qs) > 1 else None)
    return _cache[key]


def resolve_cusip(q: Quarter, symbol: str, company_title: str | None, overrides: dict | None = None,
                  class_rank: int = 0) -> str | None:
    sym = symbol.upper().replace(".", "-")
    if overrides and overrides.get(sym):
        return str(overrides[sym]).upper()
    if sym in KNOWN_CUSIPS:
        return KNOWN_CUSIPS[sym]
    if not company_title:
        return None
    target = norm_name(company_title)
    if not target:
        return None
    nn = q.names["name"].map(norm_name)
    hits = nn[nn.str.replace(" ", "") == name_key(company_title)].index
    if not len(hits):
        # tolerate abbreviations at the end ("ALPHABET" vs "ALPHABET CAP STK")
        hits = nn[nn.str.startswith(target + " ") | (nn.map(lambda s: bool(s) and target.startswith(s + " ")))].index
    titles = q.names["title"]
    hits = [c for c in hits if c in q.holders.index
            and not re.search(r"\b(PUT|CALL|NOTE|NOTES|BOND|DEBT|WARRANT|WTS?|RIGHTS?|DEP SHS|PFD)\b",
                              str(titles.get(c, "")).upper())]
    if not hits:
        return None
    # rank share classes by how widely held they are; the SEC ticker list uses the same order
    hits.sort(key=lambda c: q.holders.at[c, "holders"], reverse=True)
    top = q.holders.at[hits[0], "holders"]
    hits = [c for c in hits if q.holders.at[c, "holders"] >= 0.05 * top]
    return hits[min(class_rank, len(hits) - 1)]


def split_factor(cur: Quarter, prev: Quarter, cusip: str) -> float:
    """Multiplier for previous-quarter share counts when a stock split in between."""
    try:
        p_now, p_prev = cur.holders.at[cusip, "price"], prev.holders.at[cusip, "price"]
        s_now, s_prev = cur.holders.at[cusip, "shares"], prev.holders.at[cusip, "shares"]
    except KeyError:
        return 1.0
    if not (p_now and p_prev and s_now and s_prev) or any(map(pd.isna, (p_now, p_prev))):
        return 1.0
    r = p_prev / p_now
    for price_ratio, share_ratio, forward in ((r, s_now / s_prev, True), (1 / r, s_prev / s_now, False)):
        k = round(price_ratio)
        if k >= 2 and abs(price_ratio - k) / k < 0.12 and abs(share_ratio - k) / k < 0.3:
            return float(k) if forward else 1.0 / k
    return 1.0


def _holding(top: pd.DataFrame, ciks, cusip: str, pc: int = 0, stocks=None) -> pd.Series:
    # options are sometimes reported under the option's own CUSIP, which shares the issuer's
    # first 6 characters, so match options on the issuer part
    if pc == 0 or stocks is None:
        match = top.cusip == cusip
    else:
        match = (top.cusip == cusip) | ((top.cusip.str[:6] == cusip[:6]) & ~top.cusip.isin(stocks))
    t = top[match & (top.pc == pc) & top.cik.isin(ciks)]
    return t.groupby("cik").shares.sum()


def symbol_summary(pair, symbol: str, company_title: str | None, top_n: int = 200,
                   overrides: dict | None = None, class_rank: int = 0, classes: int = 1) -> dict:
    cur, prev = pair
    cusip = resolve_cusip(cur, symbol, company_title, overrides, class_rank)
    base = {"available": True, "period": cur.period, "prev_period": prev.period if prev else None,
            "top_n": top_n}
    if not cusip or cusip not in cur.holders.index:
        return {**base, "available": False,
                "reason": f"Couldn't match {symbol} to a security in the 13F data. You can set its CUSIP "
                          f"under smart_money: cusips: in config.yaml."}
    row = cur.holders.loc[cusip]
    name = cur.names["name"].get(cusip, "")
    sym = symbol.upper().replace(".", "-")
    guessed = classes > 1 and sym not in KNOWN_CUSIPS and not (overrides or {}).get(sym)
    out = {**base, "cusip": cusip, "issuer": name, "share_class": cur.names["title"].get(cusip, ""),
           "match_note": (f"{symbol} has {classes} share classes; this is matched to "
                          f"{name} {cur.names['title'].get(cusip, '')} (CUSIP {cusip}). If that's the wrong "
                          f"class, set the right CUSIP under smart_money: cusips: in config.yaml.")
           if guessed else None,
           "price": _num(row.get("price")),
           "all": {"holders": int(row["holders"]), "shares": _num(row["shares"]),
                   "call_holders": int(row["call_holders"]), "put_holders": int(row["put_holders"])}}
    f = split_factor(cur, prev, cusip) if prev is not None else 1.0
    out["split_adjusted"] = f != 1.0
    if prev is not None and cusip in prev.holders.index:
        p = prev.holders.loc[cusip]
        out["all"].update(prev_holders=int(p["holders"]), prev_shares=_num(p["shares"] * f),
                          prev_call_holders=int(p["call_holders"]), prev_put_holders=int(p["put_holders"]))

    topf = cur.filers[cur.filers["rank"] <= top_n]
    ciks = list(topf.cik)
    now = _holding(cur.top, ciks, cusip)
    names = dict(zip(topf.cik, topf.name))
    t = {"holders": int((now > 0).sum()), "shares": _num(now.sum())}
    if prev is not None:
        prev_ciks = set(prev.filers.cik[prev.filers["rank"] <= TOP_STORE])
        comparable = [c for c in ciks if c in prev_ciks]
        before = _holding(prev.top, comparable, cusip) * f
        nowc = now.reindex(comparable, fill_value=0)
        beforec = before.reindex(comparable, fill_value=0)
        chg = nowc - beforec
        t.update(
            compared=len(comparable),
            new=int(((beforec == 0) & (nowc > 0)).sum()),
            sold_out=int(((beforec > 0) & (nowc == 0)).sum()),
            added=int(((beforec > 0) & (nowc > beforec * 1.05)).sum()),
            trimmed=int(((nowc > 0) & (nowc < beforec * 0.95)).sum()),
            net_shares=_num(chg.sum()),
            net_pct=round(100 * chg.sum() / beforec.sum(), 2) if beforec.sum() else None,
        )
        for pc, lab in ((1, "call"), (2, "put")):
            a = _holding(cur.top, ciks, cusip, pc, cur.stock_cusips)
            b = _holding(prev.top, comparable, cusip, pc, prev.stock_cusips)
            t[f"{lab}_holders"], t[f"prev_{lab}_holders"] = int((a > 0).sum()), int((b > 0).sum())
        movers = pd.DataFrame({"now": nowc, "before": beforec, "chg": chg})
        movers = movers[movers.chg != 0].assign(abs=lambda d: d.chg.abs()).sort_values("abs", ascending=False)
        price = _num(row.get("price")) or 0
        t["movers"] = [{"name": names.get(c, str(c)), "shares": _num(r.now), "change": _num(r.chg),
                        "change_value": _num(r.chg * price),
                        "status": "new" if r.before == 0 else "sold out" if r.now == 0 else
                        "added" if r.chg > 0 else "trimmed"} for c, r in movers.head(12).iterrows()]
    largest = now.sort_values(ascending=False).head(10)
    t["largest"] = [{"name": names.get(c, str(c)), "shares": _num(s),
                     "value": _num(s * (_num(row.get("price")) or 0))} for c, s in largest.items()]
    out["top"] = t
    return out


def market_moves(pair, top_n: int = 200, limit: int = 15, ticker_of=None) -> dict:
    """What the largest `top_n` managers bought and sold most between the last two quarters."""
    cur, prev = pair
    if prev is None:
        return {"available": False, "reason": "Need two quarters of 13F data to compare."}
    topf = cur.filers[cur.filers["rank"] <= top_n]
    prev_ciks = set(prev.filers.cik[prev.filers["rank"] <= TOP_STORE])
    ciks = [c for c in topf.cik if c in prev_ciks]

    def frame(q, pc):
        t = q.top[(q.top.pc == pc) & q.top.cik.isin(ciks)]
        return t.groupby(["cik", "cusip"]).agg(shares=("shares", "sum"), value=("value", "sum"))

    a, b = frame(cur, 0), frame(prev, 0)
    m = a.merge(b, how="outer", left_index=True, right_index=True, suffixes=("_now", "_prev")).fillna(0)
    m = m.reset_index()
    # split-adjust previous share counts
    common = m.cusip.unique()
    hp_now = cur.holders.price.reindex(common)
    hp_prev = prev.holders.price.reindex(common)
    r = (hp_prev / hp_now).replace([np.inf, -np.inf], np.nan)
    fac = r.apply(lambda x: float(round(x)) if pd.notna(x) and round(x) >= 2 and abs(x - round(x)) / round(x) < 0.12
                  else (1 / round(1 / x) if pd.notna(x) and x > 0 and round(1 / x) >= 2 and
                        abs(1 / x - round(1 / x)) / round(1 / x) < 0.12 else 1.0))
    m["shares_prev"] = m.shares_prev * m.cusip.map(fac).fillna(1.0)
    m["price"] = m.cusip.map(cur.holders.price)
    m["flow"] = (m.shares_now - m.shares_prev) * m.price
    g = m.groupby("cusip").agg(
        flow=("flow", "sum"), value_now=("value_now", "sum"),
        buyers=("flow", lambda s: int((s > 0).sum())), sellers=("flow", lambda s: int((s < 0).sum())),
        new=("shares_prev", lambda s: 0), exits=("shares_now", lambda s: 0))
    g["new"] = m[(m.shares_prev == 0) & (m.shares_now > 0)].groupby("cusip").size().reindex(g.index, fill_value=0)
    g["exits"] = m[(m.shares_prev > 0) & (m.shares_now == 0)].groupby("cusip").size().reindex(g.index, fill_value=0)
    g = g[g.flow.notna()]

    def rows(df):
        out = []
        for c, r in df.iterrows():
            nm = cur.names["name"].get(c, c)
            out.append({"cusip": c, "name": nm, "ticker": ticker_of(c, nm) if ticker_of else None,
                        "flow": _num(r.flow), "value_now": _num(r.value_now), "buyers": int(r.buyers),
                        "sellers": int(r.sellers), "new": int(r.new), "exits": int(r.exits),
                        "note": _note(c, r)})
        return out

    def _note(c, r):
        # nearly everyone exiting at once (or appearing at once) is usually a merger, spin-off,
        # IPO or identifier change rather than a decision to buy or sell
        if r.sellers >= 20 and r.exits >= 0.8 * r.sellers and r.buyers <= 0.05 * r.sellers:
            return "Almost every holder closed out at once: usually a merger, spin-off or ticker change."
        if r.buyers >= 20 and r.new >= 0.8 * r.buyers and c not in prev.holders.index:
            return "New security this quarter: an IPO, spin-off or ticker change."
        return None

    # bearish bets: growth in put positions (by underlying value), merged by issuer (first 6
    # CUSIP characters) and shown under that issuer's most widely held security
    held = cur.holders.holders.sort_values(ascending=False)
    main = pd.Series(held.index, index=held.index.str[:6]).groupby(level=0).first()

    def by_issuer(q):
        f = frame(q, 2).reset_index()
        own = f.cusip.isin(q.stock_cusips)
        f["issuer"] = f.cusip.where(own, f.cusip.str[:6].map(main))
        f["issuer"] = f.issuer.fillna(f.cusip)
        return f

    fa, fb = by_issuer(cur), by_issuer(prev)
    puts = pd.DataFrame({"now": fa.groupby("issuer").value.sum(),
                         "before": fb.groupby("issuer").value.sum()}).fillna(0)
    puts["chg"] = puts.now - puts.before
    puts["holders"] = fa.groupby("issuer").cik.nunique()
    puts = puts.fillna({"holders": 0})
    put_rows = []
    for c, r in puts.sort_values("chg", ascending=False).head(limit).iterrows():
        nm = cur.names["name"].get(c, c)
        put_rows.append({"cusip": c, "name": nm, "ticker": ticker_of(c, nm) if ticker_of else None,
                         "put_value": _num(r.now), "change": _num(r.chg), "holders": int(r.holders or 0)})
    return {
        "available": True, "period": cur.period, "prev_period": prev.period, "top_n": top_n,
        "compared": len(ciks),
        "buys": rows(g.sort_values("flow", ascending=False).head(limit)),
        "sells": rows(g.sort_values("flow").head(limit)),
        "new_positions": rows(g.sort_values(["new", "flow"], ascending=False).head(limit)),
        "put_bets": put_rows,
        "managers": [{"rank": int(r["rank"]), "name": r["name"], "value": _num(r.value)}
                     for _, r in topf.head(top_n).iterrows()],
    }


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(x) else round(x, 2)
