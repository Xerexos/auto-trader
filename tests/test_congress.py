import io
import json
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest

from autotrader.smartmoney import congress as C
from autotrader.smartmoney.http import DataError  # noqa: F401

FIX = Path(__file__).parent / "fixtures"


def text(doc):
    return (FIX / f"house_ptr_{doc}.txt").read_text()


def test_parse_real_report_with_long_notes():
    trades = C.parse_ptr_text(text("20034201"))
    assert [t["ticker"] for t in trades][:5] == ["AMZN", "AAPL", "T", "BRK.B", "DIA"]
    t = trades[0]
    assert t["type"] == "sell" and t["partial"] and t["date"] == "2026-03-16"
    assert t["amount"] == "$1,001 - $15,000" and (t["amount_low"], t["amount_high"]) == (1001, 15000)
    assert t["asset"] == "Amazon.com, Inc. - Common Stock"
    assert all("shares sold" not in x["asset"] for x in trades)  # notes don't leak into names


def test_parse_joint_owner_and_split_amount():
    (t,) = C.parse_ptr_text(text("20033829"))
    assert t["owner"] == "Joint" and t["ticker"] == "UNH" and t["type"] == "sell"
    assert (t["amount_low"], t["amount_high"]) == (250001, 500000)
    assert t["date"] == "2025-12-23" and t["notified"] == "2025-12-24"


def test_parse_amount_forms():
    assert C.parse_amount("Over $50,000,000") == (50000001, None)
    assert C.parse_amount("$1,001 - $15,000") == (1001, 15000)


def _rows():
    today = date.today()
    d = lambda n: (today - timedelta(days=n)).isoformat()  # noqa: E731
    base = {"asset": "x", "asset_type": "ST", "owner": "Self", "amount": "$1,001 - $15,000", "district": "CA11",
            "url": "u", "filed": d(1), "partial": False, "date_suspect": False}
    return [
        {**base, "member": "Nancy Pelosi", "first": "Nancy", "last": "Pelosi", "ticker": "NVDA", "type": "buy",
         "date": d(10), "notified": d(5)},
        {**base, "member": "Nancy Pelosi", "first": "Nancy", "last": "Pelosi", "ticker": "AAPL", "type": "sell",
         "date": d(200), "notified": d(190)},
        {**base, "member": "Maria Elvira Salazar", "first": "Maria Elvira", "last": "Salazar", "ticker": "NVDA",
         "type": "buy", "date": d(20), "notified": d(15), "district": "FL27"},
    ]


def test_search_by_name_ticker_side_and_period():
    rows = _rows()
    assert len(C.search(rows, name="pelosi")) == 2
    assert len(C.search(rows, name="Pelosi Nancy")) == 2  # any order
    assert len(C.search(rows, name="salazar maria")) == 1
    assert len(C.search(rows, name="nancy", days=90)) == 1
    assert {r["member"] for r in C.search(rows, ticker="nvda")} == {"Nancy Pelosi", "Maria Elvira Salazar"}
    assert C.search(rows, name="pelosi", side="sell")[0]["ticker"] == "AAPL"
    s = C.ticker_summary(rows, "NVDA", days=90)
    assert s["buys"] == 2 and s["buyers"] == ["Maria Elvira Salazar", "Nancy Pelosi"]
    m = {x["name"]: x for x in C.members(rows)}
    assert m["Nancy Pelosi"]["trades"] == 2 and m["Nancy Pelosi"]["buys"] == 1


XML = """﻿<?xml version="1.0" encoding="utf-8"?><FinancialDisclosure>
<Member><Prefix>Hon.</Prefix><Last>Hern</Last><First>Kevin</First><Suffix /><FilingType>P</FilingType>
<StateDst>OK01</StateDst><Year>{y}</Year><FilingDate>1/22/{y}</FilingDate><DocID>20033829</DocID></Member>
<Member><Prefix /><Last>Paper</Last><First>Pat</First><Suffix /><FilingType>P</FilingType>
<StateDst>TX01</StateDst><Year>{y}</Year><FilingDate>2/2/{y}</FilingDate><DocID>9000001</DocID></Member>
<Member><Prefix /><Last>Other</Last><First>Olly</First><Suffix /><FilingType>C</FilingType>
<StateDst>TX02</StateDst><Year>{y}</Year><FilingDate>2/2/{y}</FilingDate><DocID>10000001</DocID></Member>
</FinancialDisclosure>"""


class FakeHttp:
    def __init__(self):
        self.urls = []

    def request(self, method, url, **kw):
        self.urls.append(url)
        r = type("R", (), {})()
        if url.endswith("FD.zip"):
            y = int(url.rsplit("/", 1)[1][:4])
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr(f"{y}FD.xml", XML.format(y=y))
            r.content = buf.getvalue()
        else:
            r.content = b"%PDF-1.7 " + url.encode()
        return r


def test_refresh_reads_reports_and_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "_pdf_text", lambda data: text("20033829") if b"20033829" in data else "")
    http = FakeHttp()
    ht = C.HouseTrades(tmp_path, http)
    y = date.today().year
    res = ht.refresh([y])
    assert res["filings"] == 2 and res["downloaded"] == 2  # the "C" filing isn't a trade report
    rows, stats = ht.trades([y])
    assert len(rows) == 1 and rows[0]["member"] == "Kevin Hern" and rows[0]["chamber"] == "House"
    assert [p["name"] for p in stats["paper"]] == ["Pat Paper"]
    n = len(http.urls)
    ht.refresh([y])  # second run: only the index, no reports again
    assert len(http.urls) == n + 1
    rows2, stats2 = C.load(tmp_path, [y])
    assert len(rows2) == 1 and stats2["read"] == 2 and stats2["updated"]


def test_congress_api(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from tests.test_web import H, client as _client
    gen = _client.__wrapped__(tmp_path)
    c = next(gen)
    try:
        r = c.get("/api/congress", headers=H).json()
        assert r["stats"]["read"] == 0 and r["trades"] == []
        assert c.get("/api/congress").status_code == 401
        assert c.get("/api/congress?side=nope", headers=H).status_code == 400

        def fake_refresh(self, years, progress=None, workers=4):
            for y in years:
                (self.dir / f"index_{y}.json").write_text(json.dumps([{
                    "doc_id": "1", "year": y, "first": "Nancy", "last": "Pelosi", "name": "Nancy Pelosi",
                    "prefix": "", "district": "CA11", "filed": f"{y}-01-01", "url": "u"}]))
                (self.dir / str(y)).mkdir(exist_ok=True)
                (self.dir / str(y) / "1.json").write_text(json.dumps({
                    "v": C.PARSER_VERSION, "doc_id": "1", "paper": False, "unparsed": False,
                    "trades": [{"owner": "Spouse", "asset": "NVIDIA", "ticker": "NVDA", "asset_type": "OP",
                                "type": "buy", "partial": False, "date": date.today().isoformat(),
                                "notified": date.today().isoformat(), "amount": "$1,000,001 - $5,000,000",
                                "amount_low": 1000001, "amount_high": 5000000}]}))
            if progress:
                progress(1, 1)
            return {"filings": len(years), "downloaded": len(years), "errors": []}
        monkeypatch.setattr(C.HouseTrades, "refresh", fake_refresh)
        assert c.post("/api/congress/refresh", headers=H).status_code == 200
        import time
        for _ in range(50):
            r = c.get("/api/congress?name=pelosi", headers=H).json()
            if r["job"]["status"] != "running":
                break
            time.sleep(0.05)
        assert r["job"]["status"] == "done" and r["trades"][0]["ticker"] == "NVDA"
        assert c.get("/api/congress?ticker=AAPL", headers=H).json()["trades"] == []
        assert c.get("/api/congress/members", headers=H).json()["members"][0]["name"] == "Nancy Pelosi"
    finally:
        next(gen, None)


def test_missing_pdf_reader_is_an_error_not_paper(tmp_path, monkeypatch):
    import builtins
    real = builtins.__import__

    def no_pypdf(name, *a, **k):
        if name == "pypdf":
            raise ImportError("No module named 'pypdf'")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_pypdf)
    ht = C.HouseTrades(tmp_path, FakeHttp())
    with pytest.raises(C.DataError, match="pip install"):
        ht.refresh([date.today().year])
    assert not list((tmp_path / "congress" / "house").glob("*/*.json"))  # nothing cached as "paper"


def test_unreadable_pdf_is_retried_later(tmp_path, monkeypatch):
    def boom(data):
        raise ValueError("bad xref")
    monkeypatch.setattr(C, "_pdf_text", boom)
    ht = C.HouseTrades(tmp_path, FakeHttp())
    y = date.today().year
    ht.refresh([y])
    rows, stats = ht.trades([y])
    assert stats["paper"] == [] and len(stats["unparsed"]) == 2
