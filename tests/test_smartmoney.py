"""Smart money: parsing and analysis on small hand-made SEC/FINRA data (no network)."""
import json
import zipfile
from datetime import date

import pytest

from autotrader.smartmoney import institutions as I
from autotrader.smartmoney import insiders, report, shorts
from autotrader.smartmoney.tickers import name_key, norm_name

FORM4 = """<?xml version="1.0"?><ownershipDocument>
<issuer><issuerCik>0000320193</issuerCik><issuerTradingSymbol>AAPL</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>true</isDirector><isOfficer>true</isOfficer><officerTitle>CFO</officerTitle></reportingOwnerRelationship></reportingOwner>
<aff10b5One>false</aff10b5One>
<nonDerivativeTable>
<nonDerivativeTransaction><transactionDate><value>2026-11-20</value></transactionDate>
<transactionCoding><transactionCode>P</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1000</value></transactionShares><transactionPricePerShare><value>50.5</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
<postTransactionAmounts><sharesOwnedFollowingTransaction><value>5000</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
</nonDerivativeTransaction>
<nonDerivativeTransaction><transactionDate><value>2026-11-21</value></transactionDate>
<transactionCoding><transactionCode>F</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>100</value></transactionShares><transactionPricePerShare><value>51</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts></nonDerivativeTransaction>
</nonDerivativeTable></ownershipDocument>"""


def test_parse_form4():
    rows = insiders.parse_form4(FORM4)
    assert len(rows) == 2
    buy = rows[0]
    assert buy["code"] == "P" and buy["type"] == "Open-market buy" and buy["acquired"]
    assert buy["value"] == 50500 and buy["owned_after"] == 5000
    assert buy["role"] == "CFO, Director" and not buy["planned"] and buy["issuer_cik"] == 320193
    s = insiders.summarize(rows)
    assert s["buys"] == 1 and s["buyers"] == 1 and s["sells"] == 0


def test_name_normalization():
    assert norm_name("APPLIED MATERIALS INC /DE") == norm_name("APPLIED MATLS INC") == "APPLIED MATERIALS"
    assert name_key("ExxonMobil Corp") == name_key("EXXON MOBIL CORP")
    assert norm_name("HONEYWELL INTL INC") == "HONEYWELL INTERNATIONAL"


# ---------------------------------------------------------------- 13F
def _zip(path, period, holdings):
    """holdings: list of (cik, name, [(cusip, issuer, shares, value, putcall), ...])"""
    sub = ["ACCESSION_NUMBER\tFILING_DATE\tSUBMISSIONTYPE\tCIK\tPERIODOFREPORT"]
    cover = ["ACCESSION_NUMBER\tFILINGMANAGER_NAME"]
    info = ["ACCESSION_NUMBER\tNAMEOFISSUER\tTITLEOFCLASS\tCUSIP\tVALUE\tSSHPRNAMT\tSSHPRNAMTTYPE\tPUTCALL"]
    for i, (cik, name, rows) in enumerate(holdings):
        acc = f"000{cik}-26-{i:06d}"
        sub.append(f"{acc}\t14-AUG-2026\t13F-HR\t{cik:010d}\t{period}")
        cover.append(f"{acc}\t{name}")
        for cusip, issuer, sh, val, pc in rows:
            info.append(f"{acc}\t{issuer}\tCOM\t{cusip}\t{val}\t{sh}\tSH\t{pc}")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("SUBMISSION.tsv", "\n".join(sub) + "\n")
        z.writestr("COVERPAGE.tsv", "\n".join(cover) + "\n")
        z.writestr("INFOTABLE.tsv", "\n".join(info) + "\n")


AAA, BBB, CCC = "000000AA1", "000000BB2", "000000CC3"


@pytest.fixture
def pair(tmp_path):
    base = tmp_path / "smartmoney" / "13f"
    base.mkdir(parents=True)
    prev = [
        (1, "Big Fund", [(AAA, "ALPHA CORP", 1000, 100_000, ""), (BBB, "BETA INC", 500, 10_000, "")]),
        (2, "Mid Fund", [(AAA, "ALPHA CORP", 200, 20_000, ""), (CCC, "GAMMA CO", 100, 3_000, "")]),
        (3, "Small Fund", [(BBB, "BETA INC", 50, 1_000, "")]),
    ]
    cur = [
        # Big Fund adds ALPHA, sells out of BETA
        (1, "Big Fund", [(AAA, "ALPHA CORP", 1500, 165_000, ""), (CCC, "GAMMA CO", 300, 9_000, "")]),
        # Mid Fund trims ALPHA, buys puts on it
        (2, "Mid Fund", [(AAA, "ALPHA CORP", 100, 11_000, ""), (AAA, "ALPHA CORP", 500, 55_000, "Put"),
                         (CCC, "GAMMA CO", 100, 3_000, "")]),
        (3, "Small Fund", [(BBB, "BETA INC", 50, 1_000, ""), (AAA, "ALPHA CORP", 10, 1_100, "")]),
        # A filing whose shares and values are mixed up gets dropped
        (4, "Broken Fund", [(AAA, "ALPHA CORP", 5, 900_000, ""), (BBB, "BETA INC", 9_000_000, 7, "")]),
    ]
    _zip(tmp_path / "p.zip", "31-MAR-2026", prev)
    _zip(tmp_path / "c.zip", "30-JUN-2026", cur)
    I.process_zip(tmp_path / "p.zip", base, "01mar2026-31may2026")
    meta = I.process_zip(tmp_path / "c.zip", base, "01jun2026-31aug2026")
    assert meta["period"] == "2026-06-30" and meta["excluded_filers"] == 1
    I._cache.clear()
    return I.load_pair(tmp_path / "smartmoney")


def test_symbol_summary(pair):
    cur, prev = pair
    assert I.resolve_cusip(cur, "ALP", "Alpha Corp") == AAA
    s = I.symbol_summary(pair, "ALP", "Alpha Corp", top_n=10)
    t = s["top"]
    assert s["cusip"] == AAA and s["price"] == 110
    assert t["holders"] == 3 and t["new"] == 1 and t["added"] == 1 and t["trimmed"] == 1
    assert t["net_shares"] == (1500 + 100 + 10) - (1000 + 200)
    assert t["put_holders"] == 1 and t["prev_put_holders"] == 0
    assert s["all"]["holders"] == 3 and s["all"]["prev_holders"] == 2
    assert {m["name"] for m in t["movers"]} == {"Big Fund", "Mid Fund", "Small Fund"}


def test_market_moves(pair):
    m = I.market_moves(pair, top_n=10, ticker_of=lambda c, n: {AAA: "ALP"}.get(c))
    assert m["buys"][0]["ticker"] == "ALP" and m["buys"][0]["buyers"] == 2
    sells = {r["cusip"]: r for r in m["sells"]}
    assert sells[BBB]["flow"] < 0 and sells[BBB]["exits"] == 1
    assert m["put_bets"][0]["cusip"] == AAA and m["put_bets"][0]["holders"] == 1


def test_split_adjustment(tmp_path):
    base = tmp_path / "smartmoney" / "13f"
    base.mkdir(parents=True)
    _zip(tmp_path / "p.zip", "31-MAR-2026", [(1, "F", [(AAA, "ALPHA CORP", 100, 100_000, "")]),
                                             (2, "G", [(AAA, "ALPHA CORP", 50, 50_000, "")])])
    # 10-for-1 split: 10x the shares at a tenth of the price, nobody actually traded
    _zip(tmp_path / "c.zip", "30-JUN-2026", [(1, "F", [(AAA, "ALPHA CORP", 1000, 100_000, "")]),
                                             (2, "G", [(AAA, "ALPHA CORP", 500, 50_000, "")])])
    I.process_zip(tmp_path / "p.zip", base, "a")
    I.process_zip(tmp_path / "c.zip", base, "b")
    I._cache.clear()
    pair = I.load_pair(tmp_path / "smartmoney")
    s = I.symbol_summary(pair, "ALP", "Alpha Corp", top_n=10)
    assert s["split_adjusted"] and s["top"]["net_shares"] == 0 and s["top"]["added"] == 0


# ---------------------------------------------------------------- shorts + report
class FakeHttp:
    def __init__(self, finra=None, sec=None):
        self.finra, self.sec = finra or {}, sec or {}

    def post_json(self, url, body):
        return self.finra.get(url.rsplit("/", 1)[-1], [])

    def get_json(self, url, **kw):
        for k, v in self.sec.items():
            if k in url:
                return v
        from autotrader.smartmoney.http import DataError
        raise DataError("not found")

    def get_text(self, url, **kw):
        return FORM4


SI = [{"settlementDate": d, "currentShortPositionQuantity": q, "previousShortPositionQuantity": None,
       "changePercent": None, "daysToCoverQuantity": 6.5, "averageDailyVolumeQuantity": 1000}
      for d, q in (("2026-10-15", 1_000_000), ("2026-10-31", 1_100_000), ("2026-11-14", 1_500_000))]
TICKERS = {"0": {"cik_str": 320193, "ticker": "ALP", "title": "Alpha Corp"}}
SUBS = {"filings": {"recent": {"form": ["4", "10-Q"], "filingDate": ["2026-11-22", "2026-11-01"],
                               "accessionNumber": ["0001-26-1", "0001-26-2"],
                               "primaryDocument": ["xslF345X05/f4.xml", "q.htm"]}}}


def test_short_activity(tmp_path):
    http = FakeHttp(finra={"consolidatedShortInterest": SI},
                    sec={"company_tickers": TICKERS,
                         "companyconcept": {"units": {"shares": [{"end": "2026-09-30", "val": 10_000_000, "filed": "x"}]}}})
    sh = shorts.short_activity(http, tmp_path, "ALP", today=date(2026, 12, 1))
    assert sh["latest"]["short_shares"] == 1_500_000
    assert sh["pct_of_shares"] == 15.0
    assert sh["change_1m_pct"] == 50.0


def test_full_report_signals(tmp_path, pair, monkeypatch):
    cfg = {"state_dir": str(tmp_path)}
    http = FakeHttp(finra={"consolidatedShortInterest": SI},
                    sec={"company_tickers": TICKERS, "submissions": SUBS,
                         "companyconcept": {"units": {"shares": [{"end": "2026-09-30", "val": 10_000_000, "filed": "x"}]}}})
    rep = report.symbol_report(cfg, "ALP", top_n=10, http=http, today=date(2026, 12, 1))
    assert rep["company"] == "Alpha Corp"
    assert rep["insiders"]["summary"]["buys"] == 1
    tones = [s["tone"] for s in rep["signals"]]
    texts = " ".join(s["text"] for s in rep["signals"])
    assert "Short interest rose 50%" in texts and "Heavily shorted" in texts and "days of normal volume" in texts
    assert "insider bought" in texts
    assert "bear" in tones and "bull" in tones
    assert rep["institutions"]["available"] and rep["institutions"]["top"]["holders"] == 3


def test_report_without_13f(tmp_path):
    http = FakeHttp(sec={"company_tickers": TICKERS, "submissions": SUBS})
    rep = report.symbol_report({"state_dir": str(tmp_path)}, "ALP", http=http, today=date(2026, 12, 1))
    assert rep["institutions"]["missing"] and rep["shorts"]["available"] is False
