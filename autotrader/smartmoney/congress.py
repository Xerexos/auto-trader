"""Stock trades by members of the US House, from their Periodic Transaction Reports.

Source: the House Clerk's public financial disclosures
(https://disclosures-clerk.house.gov). A yearly index (zip with XML) lists every
filing; each trade report (filing type "P") is a PDF. Electronically filed PDFs
are parsed; paper filings (scanned images) are listed with a link only.

Legal note (5 U.S.C. 13107, formerly Ethics in Government Act s.105(c)): these
reports may not be used for any commercial purpose (other than news media), to
establish anyone's credit rating, or to solicit money. Personal research is fine.

Members have up to 45 days to report a trade, and amounts are ranges.
"""
from __future__ import annotations

import io
import json
import re
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from autotrader.smartmoney.http import DataError, Http

BASE = "https://disclosures-clerk.house.gov/public_disc"
PARSER_VERSION = 4  # bump to re-read every cached report
INDEX_MAX_AGE = 6 * 3600  # re-download the current year's index after 6 hours

TYPES = {"P": "buy", "S": "sell", "S (partial)": "sell", "E": "exchange"}
OWNERS = {"SP": "Spouse", "JT": "Joint", "DC": "Child", "": "Self"}

# The end of one trade: [(TICKER)] [asset type] TxType date date amount
_TAIL = re.compile(
    r"(?:\((?P<ticker>[A-Z][A-Z0-9./\-]{0,9})\)\s*)?\[(?P<atype>[A-Z]{2})\]\s*"
    r"(?P<tx>S \(partial\)|P|S|E)\s+(?P<date>\d{2}/\d{2}/\d{4})\s+(?P<notified>\d{2}/\d{2}/\d{4})\s+"
    r"(?P<amount>\$[\d,]+ - \$[\d,]+|Over \$[\d,]+|\$[\d,]+(?: -)?)")
# Lines that are page furniture or a trade's notes (filing status, account, description, location)
_SKIP = re.compile(r"^(?:Filing ID #\d+|ID Owner Asset Transaction|Type|Date Notification|Date|Amount Cap\.|"
                   r"Gains >|\$200\?|Name:.*|Status:.*|State/District:.*|Clerk of the House.*|\* For the complete.*|"
                   r"Digitally Signed:.*|I CERTIFY.*|my knowledge and belief.*|Yes No|[A-Z](?: [A-Z]){0,3})$")
_NOTE = re.compile(r"^[A-Z](?: [A-Z]){0,2}\s*:")  # "F S: New", "S O: account", "D: text", "L: US"
_AMT = re.compile(r"\$([\d,]+)")
_EXCH = re.compile(r"(?:NYSE|NASDAQ|NYSEARCA|AMEX|CBOE|BATS)[A-Z]*:\s*([A-Z][A-Z.\-]{0,6})\s*$")
MAX_ASSET_LINE = 64   # asset names sit in a narrow column; longer lines are wrapped notes


def _date(s: str) -> str:
    return datetime.strptime(s, "%m/%d/%Y").date().isoformat()


def parse_amount(text: str) -> tuple[int | None, int | None]:
    nums = [int(n.replace(",", "")) for n in _AMT.findall(text)]
    if text.startswith("Over") and nums:
        return nums[0] + 1, None
    if len(nums) >= 2:
        return nums[0], nums[1]
    return (nums[0], None) if nums else (None, None)


def _clean_lines(text: str) -> list[str]:
    """Lines of the report with page furniture removed; trade notes become a '|' break."""
    out = []
    for ln in text.replace("\x00", "").splitlines():
        s = re.sub(r"\s+", " ", ln).strip()
        if not s or _SKIP.match(s):
            continue
        if _NOTE.match(s):
            if out and out[-1] != "|":
                out.append("|")
            out.append("|NOTE")  # a description may wrap onto following lines
            continue
        out.append(s)
    return out


def parse_ptr_text(text: str) -> list[dict]:
    """Trades from the text of an electronically filed House PTR."""
    lines = _clean_lines(text)
    body = "\n".join(lines)
    body = re.sub(r"(\$[\d,]+)\s*-\s*\n\s*(\$[\d,]+)", r"\1 - \2", body)  # "$250,001 -\n$500,000"
    trades = []
    prev_end = 0
    for m in _TAIL.finditer(body):
        before = body[prev_end:m.start()].split("\n")
        prev_end = m.end()
        # the asset name: the end of the text before this trade, at most 3 short lines, stopping at notes
        asset_lines = []
        for i, ln in enumerate(reversed(before)):
            last = i == 0
            if ln.startswith("|") or (not last and len(ln) > MAX_ASSET_LINE) or len(asset_lines) == 3:
                break
            asset_lines.insert(0, ln)
            if not last and asset_lines and len(ln) > MAX_ASSET_LINE:
                break
        asset = " ".join(a for a in asset_lines if a).strip(" -")
        owner = ""
        om = re.match(r"^(SP|JT|DC)\s+(.*)$", asset)
        if om:
            owner, asset = om.group(1), om.group(2)
        ticker = m["ticker"]
        if not ticker:  # e.g. "... NYSEARCA: DIA [OT]"
            t = _EXCH.search(asset)
            ticker = t.group(1) if t else None
        low, high = parse_amount(m["amount"])
        trades.append({
            "owner": OWNERS.get(owner, owner),
            "asset": asset[:120] or "(unnamed asset)", "ticker": ticker.replace("/", ".") if ticker else None,
            "asset_type": m["atype"], "type": TYPES[m["tx"]], "partial": m["tx"] == "S (partial)",
            "date": _date(m["date"]), "notified": _date(m["notified"]),
            "amount": m["amount"].strip(" -"), "amount_low": low, "amount_high": high,
        })
    return trades


def clean_name(first: str, last: str) -> str:
    """'John J Mr' + 'McGuire' -> 'John J McGuire' (titles sometimes end up in the name fields)."""
    words = [w for w in f"{first} {last}".split() if w.rstrip(".").lower() not in ("mr", "mrs", "ms", "dr", "hon")]
    return " ".join(words)


def require_pdf_reader() -> None:
    try:
        import pypdf  # noqa: F401
    except ImportError as e:
        raise DataError("The PDF reader isn't installed. Run `pip install -r requirements.txt` "
                        "(or `pip install pypdf`) in the bot's virtual environment, then restart the server.") from e


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


class HouseTrades:
    """Downloads and caches House trade reports under <cache>/congress/house."""

    def __init__(self, cache: Path, http: Http | None = None):
        self.dir = Path(cache) / "congress" / "house"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.http = http or Http()
        self.lock = threading.Lock()

    # ---------------------------------------------------------------- index
    def index(self, year: int, refresh: bool = False) -> list[dict]:
        path = self.dir / f"index_{year}.json"
        current = year >= date.today().year
        if path.exists() and not refresh and (not current or time.time() - path.stat().st_mtime < INDEX_MAX_AGE):
            return json.loads(path.read_text())
        r = self.http.request("GET", f"{BASE}/financial-pdfs/{year}FD.zip")
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".xml"))
            xml = z.read(name).decode("utf-8-sig", "replace")
        out = []
        for m in re.findall(r"<Member>(.*?)</Member>", xml, re.S):
            g = lambda t: (re.search(f"<{t}>(.*?)</{t}>", m, re.S) or [None, ""])[1].strip()  # noqa: E731
            if g("FilingType") != "P" or not g("DocID"):
                continue
            first, last = g("First"), g("Last")
            out.append({"doc_id": g("DocID"), "year": year, "first": first, "last": last,
                        "name": f"{first} {last}".strip(), "prefix": g("Prefix"), "district": g("StateDst"),
                        "filed": _date(g("FilingDate")) if g("FilingDate") else None,
                        "url": f"{BASE}/ptr-pdfs/{year}/{g('DocID')}.pdf"})
        path.write_text(json.dumps(out))
        return out

    # ---------------------------------------------------------------- reports
    def _report_path(self, f: dict) -> Path:
        return self.dir / str(f["year"]) / f"{f['doc_id']}.json"

    def report(self, f: dict) -> dict:
        """Parsed trades of one filing (cached; filings don't change once published)."""
        path = self._report_path(f)
        if path.exists():
            rep = json.loads(path.read_text())
            if rep.get("v") == PARSER_VERSION:
                return rep
        data = self.http.request("GET", f["url"]).content
        if not data.startswith(b"%PDF"):
            raise DataError(f"{f['url']} didn't return a PDF")
        try:
            text = _pdf_text(data)
        except ImportError:
            require_pdf_reader()
            raise
        except Exception as e:  # a damaged or unusual PDF: list it with a link, try again next time
            text, err = "", str(e)
        else:
            err = None
        trades = parse_ptr_text(text) if text.strip() else []
        rep = {"v": PARSER_VERSION, "doc_id": f["doc_id"], "trades": trades,
               "paper": not text.strip() and not err, "unparsed": bool(text.strip()) and not trades}
        if err:
            rep["error"] = err[:200]
            rep["unparsed"] = True
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rep))
        return rep

    def cached(self, f: dict) -> dict | None:
        path = self._report_path(f)
        if path.exists():
            rep = json.loads(path.read_text())
            return rep if rep.get("v") == PARSER_VERSION else None
        return None

    def refresh(self, years: list[int], progress=None, workers: int = 4) -> dict:
        """Download the indexes and every trade report not yet cached."""
        require_pdf_reader()
        filings = []
        for y in years:
            filings += self.index(y, refresh=True)
        todo = [f for f in filings if self.cached(f) is None]
        done = [0]
        errors = []

        def one(f):
            try:
                self.report(f)
            except DataError as e:
                errors.append(f"{f['name']} {f['doc_id']}: {e}")
            with self.lock:
                done[0] += 1
                if progress and (done[0] % 10 == 0 or done[0] == len(todo)):
                    progress(done[0], len(todo))

        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(one, todo))
        return {"filings": len(filings), "downloaded": len(todo) - len(errors), "errors": errors[:20]}

    # ---------------------------------------------------------------- queries
    def trades(self, years: list[int]) -> tuple[list[dict], dict]:
        """All cached trades for these years, newest first, plus counts of filings we couldn't read."""
        rows, stats = [], {"filings": 0, "read": 0, "paper": [], "unparsed": [], "missing": 0}
        for y in years:
            idx = self.dir / f"index_{y}.json"
            if not idx.exists():
                continue
            for f in json.loads(idx.read_text()):
                stats["filings"] += 1
                rep = self.cached(f)
                if rep is None:
                    stats["missing"] += 1
                    continue
                stats["read"] += 1
                name = clean_name(f["first"], f["last"])
                link = {"name": name, "district": f["district"], "url": f["url"], "filed": f["filed"]}
                if rep["paper"]:
                    stats["paper"].append(link)
                elif rep["unparsed"]:
                    stats["unparsed"].append(link)
                for t in rep["trades"]:
                    rows.append({**t, "member": name, "first": f["first"], "last": f["last"],
                                 "district": f["district"], "chamber": "House", "filed": f["filed"],
                                 "url": f["url"], "doc_id": f["doc_id"],
                                 # a trade dated after it was reported is a typo in the filing
                                 "date_suspect": t["date"] > t["notified"]})
        rows.sort(key=lambda r: (min(r["date"], r["notified"]), r["filed"] or ""), reverse=True)
        return rows, stats


def _norm(s: str) -> str:
    return re.sub(r"[^a-z ]", "", s.lower().replace("-", " ")).strip()


def search(rows: list[dict], name: str = "", ticker: str = "", side: str = "", days: int | None = None,
           limit: int = 200) -> list[dict]:
    """Filter trades by member name (any words, in any order), ticker, buy/sell and age."""
    words = _norm(name).split()
    tk = ticker.strip().upper().replace("/", ".")
    since = (date.today() - timedelta(days=days)).isoformat() if days else None
    out = []
    for r in rows:
        if words:
            hay = _norm(f"{r['first']} {r['last']}")
            if not all(w in hay for w in words):
                continue
        if tk and (r["ticker"] or "") != tk:
            continue
        if side and r["type"] != side:
            continue
        if since and min(r["date"], r["notified"]) < since:
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out


def members(rows: list[dict]) -> list[dict]:
    """Members with trades, for the name search suggestions."""
    agg: dict[str, dict] = {}
    for r in rows:
        m = agg.setdefault(r["member"], {"name": r["member"], "district": r["district"], "trades": 0,
                                         "buys": 0, "sells": 0, "last": r["date"]})
        m["trades"] += 1
        if r["type"] == "buy":
            m["buys"] += 1
        elif r["type"] == "sell":
            m["sells"] += 1
        m["last"] = max(m["last"], r["date"])
    return sorted(agg.values(), key=lambda m: m["name"])


def ticker_summary(rows: list[dict], ticker: str, days: int = 90) -> dict:
    """Buys and sells of one stock by members over the last `days` days."""
    recent = search(rows, ticker=ticker, days=days, limit=10_000)
    buyers = sorted({r["member"] for r in recent if r["type"] == "buy"})
    sellers = sorted({r["member"] for r in recent if r["type"] == "sell"})
    return {"days": days, "buys": sum(r["type"] == "buy" for r in recent),
            "sells": sum(r["type"] == "sell" for r in recent), "buyers": buyers, "sellers": sellers,
            "trades": recent[:50]}


ASSET_TYPES = {"ST": "Stock", "OP": "Option", "EF": "ETF", "MF": "Mutual fund", "GS": "Government bond",
               "CS": "Corporate bond", "OT": "Other", "OI": "Private company", "HN": "Hedge fund",
               "PS": "Stock (not traded)", "CT": "Crypto", "PE": "Private equity", "RE": "Real estate",
               "AB": "Asset-backed security", "BA": "Bank account", "IH": "Investment fund", "VA": "Annuity"}


def default_years(today: date | None = None) -> list[int]:
    """This year and last year: enough to cover the 45-day reporting delay and a year of history."""
    y = (today or date.today()).year
    return [y - 1, y]


_memo: dict = {}


def load(cache: Path, years: list[int] | None = None) -> tuple[list[dict], dict]:
    """Cached trades (no downloads), memoised until new files arrive."""
    years = years or default_years()
    d = Path(cache) / "congress" / "house"
    stamp = []
    for y in years:
        idx = d / f"index_{y}.json"
        yd = d / str(y)
        stamp.append((idx.stat().st_mtime if idx.exists() else 0,
                      sum(1 for _ in yd.iterdir()) if yd.exists() else 0))
    key = (str(d), tuple(years))
    hit = _memo.get(key)
    if hit and hit[0] == stamp:
        return hit[1], hit[2]
    ht = HouseTrades(cache)
    rows, stats = ht.trades(years)
    times = [t for t, _ in stamp if t]
    stats["updated"] = datetime.fromtimestamp(max(times)).isoformat(timespec="minutes") if times else None
    _memo[key] = (stamp, rows, stats)
    return rows, stats
