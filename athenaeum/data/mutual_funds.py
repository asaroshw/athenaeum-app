"""Mutual fund data: the scheme list, daily NAV history, category peers, and
the Nifty 50 for comparison.

Sources (both free, no API key):
- AMFI's daily NAV file (NAVAll.txt) — the official list of every live
  scheme with its SEBI category, fund house, plan (Direct/Regular), option
  (Growth/IDCW) and latest NAV. Used for search and for finding a fund's
  category peers. One ~1.5 MB text download, cached for 6 hours.
- mfapi.in — full daily NAV history for any scheme, keyed by the same AMFI
  scheme code. Used for the fund itself and each peer.

Two quirks of NAVAll.txt that this module handles, both seen in the live
file (Dec 2026):
- The same category is spelled more than one way ("Equity Scheme - Value
  Fund" and "Equity Schemes - Value Fund" both appear), so categories are
  compared on a normalised key, not the raw heading.
- Plan and Option are sometimes blank (";;"). Those rows are still offered
  as peers; their plan/option is resolved from the scheme name mfapi.in
  returns with the NAV history, and they're dropped if it doesn't match.
The parser also accepts the older 6-column layout, where plan/option were
only part of the scheme name.
"""
from __future__ import annotations

import difflib
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pandas as pd
import requests
import streamlit as st

logger = logging.getLogger("athenaeum")

AMFI_NAV_URLS = (
    "https://portal.amfiindia.com/spages/NAVAll.txt",
    "https://www.amfiindia.com/spages/NAVAll.txt",
)
MFAPI_SCHEME_URL = "https://api.mfapi.in/mf/{code}"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Athenaeum research dashboard)"}

# Big categories (sectoral/thematic, index funds) can have 150+ funds per
# plan. Each peer is one NAV-history download, so the comparison is capped;
# the report says how many funds it actually compared against.
MAX_PEERS = 60
PEER_FETCH_WORKERS = 10


# ---------------------------------------------------------------------------
# Small classifiers (pure)
# ---------------------------------------------------------------------------

def normalize_category(category: str) -> str:
    """'Equity Schemes - ELSS- Tax Saver Fund' -> 'equity scheme elss tax saver fund'."""
    s = (category or "").lower()
    s = re.sub(r"\bschemes\b", "scheme", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def classify_plan(plan: str | None, name: str | None = None) -> str | None:
    """'direct' | 'regular' | None, from the Plan column, else the name."""
    for text in (plan, name):
        t = (text or "").lower()
        if "direct" in t:
            return "direct"
        if "regular" in t or "retail" in t:
            return "regular"
    return None


def classify_option(option: str | None, name: str | None = None) -> str | None:
    """'growth' | 'idcw' | None. IDCW (income distribution) is the post-2021
    name for the old 'dividend' option; bonus options are grouped with it
    since neither compounds like Growth."""
    for text in (option, name):
        t = (text or "").lower()
        if not t:
            continue
        if any(k in t for k in ("idcw", "dividend", "bonus", "payout", "reinvest")):
            return "idcw"
        if "growth" in t:
            return "growth"
    return None


def display_label(row: dict) -> str:
    parts = [row.get("name") or f"Scheme {row.get('code')}"]
    extra = " · ".join(p for p in (row.get("plan"), row.get("option")) if p)
    return f"{parts[0]} — {extra}" if extra else f"{parts[0]} — plan not listed (#{row.get('code')})"


# ---------------------------------------------------------------------------
# NAVAll.txt
# ---------------------------------------------------------------------------

def _parse_date(text: str):
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%d-%B-%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except (ValueError, AttributeError):
            continue
    return None


def parse_navall(text: str) -> list[dict]:
    """Parse AMFI's NAVAll.txt into one dict per scheme.

    Heading lines (no semicolons) alternate between a category heading —
    'Open Ended Schemes(Equity Scheme - Flexi Cap Fund)' — and a fund-house
    name. Column positions come from the header line, so both the current
    8-column layout (separate Plan/Option) and the older 6-column one work.
    """
    rows: list[dict] = []
    cols = None
    category, scheme_type, fund_house = "", "", ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if ";" not in line:
            m = re.match(r"^(.*?Schemes?)\s*\((.*)\)\s*$", line)
            if m:
                scheme_type, category = m.group(1).strip(), m.group(2).strip()
                fund_house = ""
            else:
                fund_house = line
            continue
        parts = [p.strip() for p in line.split(";")]
        if cols is None or parts[0].lower().startswith("scheme code"):
            if parts[0].lower().startswith("scheme code"):
                cols = {name.lower(): i for i, name in enumerate(parts)}
                continue
            # No header seen: assume the older 6-column layout.
            cols = {"scheme code": 0, "isin div payout/ isin growth": 1, "isin div reinvestment": 2,
                    "scheme name": 3, "net asset value": 4, "date": 5}

        def col(key, default=""):
            for name, idx in cols.items():
                if name.startswith(key) and idx < len(parts):
                    return parts[idx]
            return default

        code = col("scheme code")
        if not code.isdigit():
            continue
        name = col("scheme name")
        plan = col("plan")
        option = col("option")
        try:
            nav = float(col("net asset value").replace(",", ""))
        except ValueError:
            nav = None
        isins = [i for i in (col("isin div payout"), col("isin div reinvest")) if re.match(r"^IN[A-Z0-9]{10}$", i or "")]
        rows.append({
            "code": int(code),
            "isins": isins,
            "name": name,
            "plan": plan,
            "option": option,
            "plan_kind": classify_plan(plan, name),
            "option_kind": classify_option(option, name),
            "nav": nav,
            "nav_date": _parse_date(col("date")),
            "category": category,
            "category_key": normalize_category(category),
            "scheme_type": scheme_type,
            "fund_house": fund_house,
        })
    return rows


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def fetch_scheme_list() -> list[dict]:
    """Every live scheme from AMFI's daily file. Empty list if unreachable."""
    for url in AMFI_NAV_URLS:
        try:
            r = requests.get(url, headers=_HEADERS, timeout=20)
            if r.status_code == 200 and "Scheme Code" in r.text[:500]:
                rows = parse_navall(r.text)
                if rows:
                    return rows
        except Exception as e:
            logger.warning("AMFI NAVAll fetch failed (%s): %s", url, e)
    return []


def search_schemes(rows: list[dict], query: str, limit: int = 25) -> list[dict]:
    """Rank schemes for a typed query. Every word typed must appear in the
    scheme name (or fund house); if nothing matches that strictly, fall back
    to closest spelling. Direct + Growth versions are listed first because
    they're what most people should be comparing."""
    q = (query or "").lower().strip()
    if len(q) < 3 or not rows:
        return []
    words = [w for w in re.split(r"[^a-z0-9&]+", q) if w]

    def haystack(r):
        return f"{r.get('name','')} {r.get('fund_house','')} {r.get('plan','')} {r.get('option','')}".lower()

    hits = [r for r in rows if all(w in haystack(r) for w in words)]
    if not hits:
        names = {r["name"].lower(): r["name"] for r in rows if r.get("name")}
        close = set(difflib.get_close_matches(q, list(names), n=8, cutoff=0.5))
        hits = [r for r in rows if r.get("name", "").lower() in close]

    def rank(r):
        name = r.get("name", "").lower()
        return (
            0 if r.get("plan_kind") == "direct" else 1,
            0 if r.get("option_kind") == "growth" else 1,
            -difflib.SequenceMatcher(None, q, name).ratio(),
            name,
        )
    return sorted(hits, key=rank)[:limit]


# ---------------------------------------------------------------------------
# NAV history (mfapi.in)
# ---------------------------------------------------------------------------

def parse_mfapi_history(payload: dict):
    """mfapi.in JSON -> (meta dict, pd.Series of NAV indexed by date, oldest
    first). Data arrives newest-first as {'date': 'dd-mm-yyyy', 'nav': '97.05'}."""
    meta = (payload or {}).get("meta") or {}
    recs = []
    for d in (payload or {}).get("data") or []:
        try:
            nav = float(d.get("nav"))
            dt = datetime.strptime(d.get("date"), "%d-%m-%Y")
        except (TypeError, ValueError):
            continue
        if nav > 0:
            recs.append((dt, nav))
    if not recs:
        return meta, pd.Series(dtype=float)
    s = pd.Series(dict(recs)).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    s.index = pd.DatetimeIndex(s.index)
    return meta, s


def _download_nav_history(code: int):
    """Uncached download — safe to call from worker threads."""
    try:
        r = requests.get(MFAPI_SCHEME_URL.format(code=int(code)), headers=_HEADERS, timeout=15)
        if r.status_code != 200:
            return {}, pd.Series(dtype=float)
        return parse_mfapi_history(r.json())
    except Exception as e:
        logger.warning("mfapi NAV fetch failed for %s: %s", code, e)
        return {}, pd.Series(dtype=float)


@st.cache_data(ttl=12 * 3600, show_spinner=False)
def fetch_nav_history(code: int):
    """(meta, NAV series) for one scheme; empty series if unavailable."""
    return _download_nav_history(code)


def select_peer_candidates(rows: list[dict], fund: dict, plan_kind: str | None) -> list[dict]:
    """Same category, same plan (or plan not listed), Growth (or not listed),
    excluding the fund itself and other plans/options of the same fund.
    Capped at MAX_PEERS, oldest scheme codes first (established funds)."""
    key = fund.get("category_key")
    if not key:
        return []
    fund_name = (fund.get("name") or "").strip().lower()
    out = []
    for r in rows:
        if r["code"] == fund["code"] or r.get("category_key") != key:
            continue
        if (r.get("name") or "").strip().lower() == fund_name:
            continue
        if plan_kind and r.get("plan_kind") not in (plan_kind, None):
            continue
        if r.get("option_kind") not in ("growth", None):
            continue
        out.append(r)
    out.sort(key=lambda r: r["code"])
    return out[:MAX_PEERS]


@st.cache_data(ttl=12 * 3600, show_spinner=False)
def fetch_peer_histories(peer_codes: tuple, plan_kind: str | None):
    """Download every peer's NAV history in parallel. Rows whose plan/option
    weren't listed in AMFI's file are checked against the name mfapi.in
    returns and dropped if they're the wrong plan or not a Growth option.
    Returns a list of (code, scheme_name, NAV series)."""
    if not peer_codes:
        return []
    with ThreadPoolExecutor(max_workers=min(PEER_FETCH_WORKERS, len(peer_codes))) as ex:
        results = list(ex.map(_download_nav_history, peer_codes))
    out = []
    for code, (meta, series) in zip(peer_codes, results):
        if series is None or series.empty:
            continue
        name = meta.get("scheme_name") or ""
        if name:
            pk, ok = classify_plan(None, name), classify_option(None, name)
            if plan_kind and pk and pk != plan_kind:
                continue
            if ok == "idcw":
                continue
        out.append((code, name or f"Scheme {code}", series))
    return out


def find_variant(rows: list[dict], fund: dict, plan_kind: str, option_kind: str) -> dict | None:
    """Another plan/option of the same fund (same name and category)."""
    name = (fund.get("name") or "").strip().lower()
    for r in rows:
        if (r.get("name") or "").strip().lower() == name and r.get("category_key") == fund.get("category_key") \
                and r.get("plan_kind") == plan_kind and r.get("option_kind") == option_kind:
            return r
    return None


def find_twin(rows: list[dict], fund: dict, want_plan: str) -> dict | None:
    """The other plan (Direct <-> Regular) of the same fund and option."""
    name = (fund.get("name") or "").strip().lower()
    for r in rows:
        if (r.get("name") or "").strip().lower() == name and r.get("category_key") == fund.get("category_key") \
                and r.get("plan_kind") == want_plan and r.get("option_kind") == fund.get("option_kind") \
                and r["code"] != fund["code"]:
            return r
    return None


@st.cache_data(ttl=12 * 3600, show_spinner=False)
def fetch_nifty50_history(years: int = 12) -> pd.Series:
    """Nifty 50 daily closes (price index, so it leaves out dividends —
    roughly 1-1.5% a year — which makes funds look slightly better against
    it than against the official total-return index)."""
    try:
        import yfinance as yf
        df = yf.Ticker("^NSEI").history(period=f"{years}y")
        if df is None or df.empty:
            return pd.Series(dtype=float)
        s = df["Close"].dropna()
        s.index = pd.DatetimeIndex(s.index).tz_localize(None).normalize()
        return s[~s.index.duplicated(keep="last")]
    except Exception as e:
        logger.warning("Nifty 50 history fetch failed: %s", e)
        return pd.Series(dtype=float)
