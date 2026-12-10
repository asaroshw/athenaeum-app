"""Backfills for when Yahoo's company-summary call (`Ticker.info`) comes back
empty, plus currency handling for companies whose accounts Yahoo reports in a
different currency from the share price.

Why this exists
---------------
On Streamlit Cloud, `Ticker.info` (Yahoo's "quoteSummary") can return nothing
while the price history and the three financial statements still load fine.
Everything the report read ONLY from `.info` then showed "N/A": company name,
sector, P/E, P/B, EV/EBITDA, dividend yield, 52-week range. Most of those can
be worked out from data that did arrive — the statements and the price — so
this module does exactly that. Nothing here is estimated or invented: each
figure is either computed from reported numbers or left as None.

Currency: Yahoo reports some Indian companies' accounts in US dollars (e.g.
Infosys, INFY.NS) while the share price is in rupees. Mixing the two made the
report show "Operating Cash Flow ₹403.90 Cr" for what is really ~$4 billion,
and would make any P/E or DCF built on them off by ~85x. Statements are
converted to the price currency before anything uses them.

All functions are pure (no network) so they can be unit-tested.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

import pandas as pd

# Row labels in Yahoo statement frames that are counts or ratios, not money —
# never currency-converted.
_NON_MONEY_ROW = re.compile(r"\bshares\b|share issued|tax rate|ratio|number", re.IGNORECASE)

# Yahoo .info fields that are money amounts in the FINANCIAL currency (not the
# price currency). Converted alongside the statements.
INFO_MONEY_FIELDS = (
    "ebitda", "totalDebt", "totalCash", "totalRevenue", "grossProfits",
    "freeCashflow", "operatingCashflow", "netIncomeToCommon", "totalEquity",
)
# Yahoo .info per-share / ratio fields that silently MIX the two currencies
# when they differ (e.g. a USD book value against a rupee price). Dropped and
# recomputed from converted statements instead.
INFO_MIXED_FIELDS = (
    "trailingEps", "forwardEps", "bookValue", "priceToBook", "trailingPE",
    "forwardPE", "enterpriseToEbitda", "enterpriseToRevenue", "revenuePerShare",
    "totalCashPerShare", "pegRatio",
)

# Plausibility bars for the "currency unknown" check below. Indian listed
# companies essentially never trade above 60x BOTH sales and book value; a
# company whose dollar figures were read as rupees lands far above both
# (Infosys: ~270x sales, ~460x book).
_IMPLAUSIBLE_MULTIPLE = 60.0
_IMPLAUSIBLE_BOOK_ONLY = 150.0


def first_row_value(df, labels):
    """Most recent non-empty value of the first matching row label, or None."""
    if df is None or getattr(df, "empty", True):
        return None
    for label in labels:
        if label in df.index:
            series = pd.to_numeric(df.loc[label], errors="coerce").dropna()
            if len(series) > 0:
                return float(series.iloc[0])
    return None


def shares_from_balance_sheet(bs):
    """Shares outstanding from the balance sheet ('Ordinary Shares Number',
    else 'Share Issued' minus treasury shares where reported)."""
    n = first_row_value(bs, ["Ordinary Shares Number"])
    if n and n > 0:
        return n
    issued = first_row_value(bs, ["Share Issued"])
    if issued and issued > 0:
        treasury = first_row_value(bs, ["Treasury Shares Number"]) or 0.0
        return issued - treasury if issued > treasury else issued
    return None


def ebitda_from_financials(fin):
    return first_row_value(fin, ["EBITDA", "Normalized EBITDA"])


def cash_from_balance_sheet(bs):
    return first_row_value(bs, ["Cash Cash Equivalents And Short Term Investments",
                                "Cash And Cash Equivalents"])


def trailing_dividend_per_share(dividends, as_of=None):
    """Sum of dividends paid in the 365 days to `as_of` (default: today).
    `dividends` is the date-indexed Series yfinance's `Ticker.dividends` gives."""
    if dividends is None or getattr(dividends, "empty", True):
        return None
    try:
        idx = pd.to_datetime(dividends.index)
        if getattr(idx, "tz", None) is not None:
            idx = idx.tz_localize(None)
        s = pd.Series(pd.to_numeric(dividends.values, errors="coerce"), index=idx).dropna()
    except Exception:
        return None
    end = pd.Timestamp(as_of or datetime.today())
    recent = s[(s.index > end - timedelta(days=365)) & (s.index <= end)]
    total = float(recent.sum()) if len(recent) else 0.0
    return total if total > 0 else None


def fifty_two_week_range(hist):
    """(low, high) of closing prices over the last ~252 trading days."""
    if hist is None or getattr(hist, "empty", True) or "Close" not in hist:
        return None, None
    closes = pd.to_numeric(hist["Close"], errors="coerce").dropna().tail(252)
    if closes.empty:
        return None, None
    return round(float(closes.min()), 2), round(float(closes.max()), 2)


def convert_statement(df, fx):
    """Copy of a Yahoo statement frame with money rows multiplied by `fx`.
    Share counts, tax rates and ratios are left untouched."""
    if df is None or getattr(df, "empty", True) or not fx or fx == 1:
        return df
    out = df.copy()
    for label in out.index:
        if _NON_MONEY_ROW.search(str(label)):
            continue
        out.loc[label] = pd.to_numeric(out.loc[label], errors="coerce") * fx
    return out


def looks_like_foreign_currency(market_cap, revenue, equity):
    """True when market cap is implausibly large against BOTH revenue and
    equity — the signature of statements in a stronger currency (USD) being
    read as rupees. With no revenue figure, equity alone must clear a much
    higher bar. Used only when Yahoo didn't say which currency the accounts
    are in."""
    try:
        if not market_cap or not equity or equity <= 0:
            return False
        if not revenue or revenue <= 0:
            return (market_cap / equity) > _IMPLAUSIBLE_BOOK_ONLY
        return (market_cap / revenue) > _IMPLAUSIBLE_MULTIPLE and (market_cap / equity) > _IMPLAUSIBLE_MULTIPLE
    except (TypeError, ZeroDivisionError):
        return False


def relevant_news(items, company_name, ticker, limit=5):
    """Headlines that actually mention the company. A plain name search on
    Google News also returns rivals' stories (an Infosys search returned a
    Wipro quote page); keep only items naming the company or its ticker,
    falling back to the unfiltered list if the filter would leave nothing."""
    items = [i for i in (items or []) if i.get("title")]
    base = (ticker or "").split(".")[0].lower()
    words = [w for w in re.findall(r"[a-z0-9]+", (company_name or "").lower())
             if w not in {"ltd", "limited", "the", "and", "of", "india", "industries", "co", "company", "inc"}]
    key = words[0] if words else ""
    keep = []
    for item in items:
        t = item["title"].lower()
        if (key and len(key) >= 3 and key in t) or (base and len(base) >= 3 and re.search(rf"\b{re.escape(base)}\b", t)):
            keep.append(item)
    return (keep or items)[:limit]
