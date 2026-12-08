"""Smart money: what insiders, big institutions and short sellers are doing.

All data is public and free:
  * Company insiders: SEC Form 4 filings (filed within 2 business days of a trade).
  * Institutions: SEC Form 13F (quarterly, up to 45 days after quarter end).
  * Short sellers: FINRA short interest (twice a month) and daily short-sale volume.

These are signals with delays, not advice. See README "Smart money".
"""
from autotrader.smartmoney.report import symbol_report  # noqa: F401
