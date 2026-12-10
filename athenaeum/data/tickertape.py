"""Fund details scraped from Tickertape's public fund pages: holdings,
sector and asset mix, yearly fee, exit load, benchmark, fund managers,
fund size, and (for debt funds) yield and bond credit ratings — the things
AMFI's NAV file and mfapi.in don't carry.

Ground rules, checked against the live site in Dec 2026:
- Only www.tickertape.in fund pages and its mutual fund sitemap are used.
  Both are allowed by www.tickertape.in/robots.txt, which is checked before
  every request. Tickertape's data API (api.tickertape.in) is NOT used: its
  robots.txt disallows everything.
- Tickertape's terms allow downloading material for your own personal,
  non-commercial use. Athenaeum is a personal project; don't use this
  module if that ever changes.
- Light touch: the sitemap is fetched at most once a day, and only the one
  fund being analysed is looked up (never its 60 comparison funds), with at
  most MAX_CANDIDATE_PAGES page downloads, each cached for a day.

How a fund is found: Tickertape has one page per fund for its Direct plan,
Growth option, named in its own abbreviated style ("aditya-birla-sl-...",
"icici-pru-...", "large--mid-cap"). Names are matched loosely to pick a few
candidate pages, and a page is only accepted if the ISIN inside it equals
the AMFI ISIN of that fund's Direct-Growth version — so a wrong fund can't
slip into the report on a near-miss name.

Each page embeds its data as JSON in a <script id="__NEXT_DATA__"> tag
(props.pageProps). Every field is read defensively: if Tickertape changes
its layout, the affected section is left out instead of breaking the report.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import urllib.robotparser
from datetime import datetime, timezone

import requests
import streamlit as st

logger = logging.getLogger("athenaeum")

TT_BASE = "https://www.tickertape.in"
SITEMAP_URL = f"{TT_BASE}/sitemaps/mutualfunds/sitemap.xml"
MAX_CANDIDATE_PAGES = 3
MIN_MATCH_SCORE = 0.70
_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    "Accept-Language": "en-IN,en;q=0.9",
}

_PAYOUT_MARKERS = ("idcw", "dividend", "bonus", "payout", "reinv")

# Tickertape's abbreviations -> AMFI's spelling (applied to both sides so
# either spelling compares equal).
_ABBREV = {
    "sl": "sun life", "pru": "prudential", "rob": "robeco", "corp": "corporate",
    "opp": "opportunities", "opps": "opportunities", "fin": "financial", "serv": "services",
    "govt": "government", "mgmt": "management", "intl": "international", "tech": "technology",
}
_DROP = {"fund", "plan", "direct", "regular", "growth", "option", "the", "scheme", "of", "an", "a", "and", "fof"}
_JOIN = (("mid cap", "midcap"), ("small cap", "smallcap"), ("large cap", "largecap"), ("multi cap", "multicap"),
         ("flexi cap", "flexicap"), ("micro cap", "microcap"), ("flexicap", "flexicap"))


# ---------------------------------------------------------------------------
# Matching (pure)
# ---------------------------------------------------------------------------

def split_slug(slug: str):
    """'parag-parikh-flexi-cap-fund-M_PARO' -> ('parag-parikh-flexi-cap-fund', 'M_PARO')."""
    m = re.match(r"^(.*)-(M_[A-Z0-9]+)$", slug or "")
    return (m.group(1), m.group(2)) if m else (slug or "", None)


def is_growth_slug(slug: str) -> bool:
    name, mf_id = split_slug(slug)
    return bool(mf_id) and not any(k in name for k in _PAYOUT_MARKERS)


def normalize_name(text: str) -> str:
    """Comparable form of a fund name from either side:
    'Aditya Birla Sun Life Large & Mid Cap Fund - Direct Plan - Growth' and
    'aditya-birla-sl-large--mid-cap-fund' both -> 'adityabirlasunlifelargemidcap'."""
    t = (text or "").lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    words = [w for w in t.split() if w]
    words = " ".join(_ABBREV.get(w, w) for w in words)
    for a, b in _JOIN:
        words = words.replace(a, b)
    return "".join(w for w in words.split() if w not in _DROP)


def _first_word(text: str) -> str:
    m = re.match(r"[^a-z0-9]*([a-z0-9]+)", (text or "").lower())
    return m.group(1) if m else ""


def rank_candidates(fund_name: str, slugs, top: int = MAX_CANDIDATE_PAGES) -> list[tuple[float, str]]:
    """Best-matching Growth-option pages for a fund name, most likely first."""
    target = normalize_name(fund_name)
    house = _first_word(fund_name)
    if not target:
        return []
    scored = []
    for slug in slugs:
        if not is_growth_slug(slug):
            continue
        # Same fund house only: stops HDFC/HSBC or UTI/ITI near-misses.
        if house and _first_word(split_slug(slug)[0]) != house:
            continue
        cand = normalize_name(split_slug(slug)[0])
        if not cand:
            continue
        score = difflib.SequenceMatcher(None, target, cand).ratio()
        if score >= MIN_MATCH_SCORE:
            scored.append((score, slug))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return scored[:top]


def parse_sitemap(xml_text: str) -> list[str]:
    return re.findall(r"<loc>https?://(?:www\.)?tickertape\.in/mutualfunds/([^<\s]+)</loc>", xml_text or "")


# ---------------------------------------------------------------------------
# Page parsing (pure)
# ---------------------------------------------------------------------------

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _ms_to_date(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date()
    except (TypeError, ValueError, OSError):
        return None


def _fund_size_cr(labels) -> float | None:
    for lab in labels or []:
        m = re.search(r"Assets Under Mgmt:\s*₹\s*([\d,\.]+)\s*Cr", str(lab.get("description", "")))
        if m:
            return _num(m.group(1).replace(",", ""))
    return None


def credit_bucket(rating: str | None, holding_type: str | None) -> str | None:
    """'top' (AAA, A1+, government, cash), 'mid' (AA range), 'low' (A and
    below, unrated). None for things that aren't bonds or cash (shares)."""
    r = (rating or "").upper().replace(" ", "")
    t = (holding_type or "").lower()
    if t == "equity" or r == "EQUITY":
        return None
    if not r:
        return "low" if t == "debt" else None
    if any(k in r for k in ("AAA", "A1+", "SOV", "CASH", "GSEC", "G-SEC", "GOI", "TREPS", "TBILL")):
        return "top"
    if "AA" in r:
        return "mid"
    return "low"


def parse_fund_page(html: str, url: str | None = None) -> dict | None:
    """Pull the fund details out of a Tickertape fund page. None if the
    page has no fund data (layout changed, error page, bot challenge)."""
    m = re.search(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', html or "", re.S)
    if not m:
        return None
    try:
        pp = json.loads(m.group(1))["props"]["pageProps"]
    except (ValueError, KeyError, TypeError):
        return None
    summ = pp.get("securitySummary") or {}
    meta = summ.get("meta") or {}
    if not meta.get("isin"):
        return None
    ratios = {r.get("backL"): r.get("value") for r in summ.get("keyRatios") or [] if isinstance(r, dict)}
    scheme = {r.get("backL"): r for r in summ.get("schemeInfo") or [] if isinstance(r, dict)}

    hg = pp.get("holdingsGraph") or {}
    history = [h for h in hg.get("assetAllocationHistory") or [] if isinstance(h, dict) and h.get("date")]
    latest_ms = max((h["date"] for h in history), default=None)
    asset_mix = {}
    for h in history:
        if h["date"] == latest_ms:
            for a in h.get("holdings") or []:
                v = _num(a.get("value"))
                if v and v > 0:
                    name = (a.get("assetClass") or "").strip() or "Other"
                    asset_mix[name] = asset_mix.get(name, 0) + v
    sectors = []
    for s in hg.get("sectorWeightage") or []:
        vals = [h for h in s.get("holdings") or [] if h.get("date") == latest_ms]
        v = _num(vals[0].get("value")) if vals else None
        if v and v > 0 and s.get("sector"):
            sectors.append((s["sector"], v))
    sectors.sort(key=lambda x: -x[1])

    holdings = []
    for h in hg.get("currentAllocation") or []:
        w = _num(h.get("latest"))
        if w is None or not h.get("title"):
            continue
        holdings.append({"name": str(h["title"]).rstrip("^ ").strip(), "weight": w,
                         "change_3m": _num(h.get("change3m")), "type": h.get("type"),
                         "rating": h.get("rating"), "ticker": h.get("ticker")})
    holdings.sort(key=lambda h: -h["weight"])

    credit = {"top": 0.0, "mid": 0.0, "low": 0.0}
    for h in holdings:
        b = credit_bucket(h.get("rating"), h.get("type"))
        if b:
            credit[b] += h["weight"]
    credit_total = sum(credit.values())

    peers = []
    for p in summ.get("peers") or []:
        pr = {r.get("backL"): r.get("value") for r in p.get("ratios") or [] if isinstance(r, dict)}
        peers.append({"name": p.get("name"), "fee_base": _num(pr.get("expRatio")),
                      "r1": _num(pr.get("ret1y")), "r3": _num(pr.get("ret3y"))})

    managers = []
    for f in pp.get("fundManagers") or []:
        if f.get("name"):
            managers.append({"name": f["name"], "years": _num(f.get("exp")), "qualification": f.get("qualification")})

    exit_info = scheme.get("exitLoad") or {}
    lock = scheme.get("lockInPeriod") or {}
    min_inv = scheme.get("minLumpInvAmt") or {}
    return {
        "source": "Tickertape", "url": url, "mf_id": pp.get("mfId"),
        "isin": meta.get("isin"), "full_name": meta.get("fullName") or meta.get("name"),
        "plan": meta.get("plan"), "option": meta.get("option"),
        "category": meta.get("subsector"), "benchmark": meta.get("benchmarkIndex"),
        "risk_label": meta.get("riskClassification"),
        "exit_load_text": (meta.get("exitLoadRemarks") or exit_info.get("info") or "").strip() or None,
        "exit_load_pct": _num(exit_info.get("value")),
        "lock_in": _num(lock.get("value")), "min_investment": _num(min_inv.get("value")),
        "fee_total": _num(ratios.get("totalExpRatio")), "fee_base": _num(ratios.get("expRatio")),
        "ytm": _num(ratios.get("ytm")), "fund_size_cr": _fund_size_cr(summ.get("labels")),
        "managers": managers, "holdings": holdings, "n_holdings": len(holdings),
        "top10_weight": sum(h["weight"] for h in holdings[:10]) if holdings else None,
        "asset_mix": dict(sorted(asset_mix.items(), key=lambda x: -x[1])),
        "sectors": sectors, "as_of": _ms_to_date(latest_ms),
        "credit": {k: v / credit_total * 100 for k, v in credit.items()} if credit_total >= 20 else None,
        "peers": peers,
    }


# ---------------------------------------------------------------------------
# Network (cached, robots-aware)
# ---------------------------------------------------------------------------

@st.cache_resource(ttl=24 * 3600, show_spinner=False)
def _robots():
    rp = urllib.robotparser.RobotFileParser()
    try:
        r = requests.get(f"{TT_BASE}/robots.txt", headers=_HEADERS, timeout=10)
        if r.status_code != 200:
            return None
        rp.parse(r.text.splitlines())
        return rp
    except Exception as e:
        logger.warning("Tickertape robots.txt unavailable: %s", e)
        return None


def _allowed(url: str) -> bool:
    rp = _robots()
    return bool(rp) and rp.can_fetch(_HEADERS["User-Agent"], url)


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def fetch_sitemap_slugs() -> list[str]:
    if not _allowed(SITEMAP_URL):
        return []
    try:
        r = requests.get(SITEMAP_URL, headers=_HEADERS, timeout=20)
        return parse_sitemap(r.text) if r.status_code == 200 else []
    except Exception as e:
        logger.warning("Tickertape sitemap fetch failed: %s", e)
        return []


@st.cache_data(ttl=24 * 3600, show_spinner=False)
def fetch_page(slug: str) -> dict | None:
    url = f"{TT_BASE}/mutualfunds/{slug}"
    if not _allowed(url):
        return None
    try:
        r = requests.get(url, headers=_HEADERS, timeout=20)
        return parse_fund_page(r.text, url) if r.status_code == 200 else None
    except Exception as e:
        logger.warning("Tickertape page fetch failed (%s): %s", slug, e)
        return None


def fetch_fund_details(fund_name: str, isins: tuple) -> dict | None:
    """Details for one fund, or None if it can't be found and confirmed.
    `isins` are the AMFI ISINs that count as a match (the fund's own and its
    Direct-plan Growth version's — Tickertape's page is the latter)."""
    wanted = {i for i in isins if i}
    if not wanted:
        return None
    slugs = fetch_sitemap_slugs()
    for _, slug in rank_candidates(fund_name, slugs):
        details = fetch_page(slug)
        if details and details.get("isin") in wanted:
            return details
    return None
