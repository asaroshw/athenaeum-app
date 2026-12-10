"""Gemini synthesis layer — explains quantitative engine, does not replace it."""
from __future__ import annotations
import logging
import re
import streamlit as st
from athenaeum.config import GEMINI_MODEL
from athenaeum.utils.helpers import style_verdict_text

logger = logging.getLogger("athenaeum")
try:
    from google import genai
    from google.genai import types
except Exception:
    genai = None
    types = None

def _gemini_key():
    try:
        return st.secrets.get("GEMINI_API_KEY", "")
    except Exception:
        return ""

# The eight equity write-up sections, in order. The first title in each list
# is the one the AI is asked to use; the others are accepted variants.
EQUITY_SECTION_TITLES = {
    1: ["VALUATION & FAIR VALUE", "VALUATION AND FAIR VALUE", "VALUATION"],
    2: ["FUTURE GROWTH & OUTLOOK", "FUTURE GROWTH AND OUTLOOK", "FUTURE GROWTH"],
    3: ["PAST PERFORMANCE & EARNINGS QUALITY", "PAST PERFORMANCE AND EARNINGS QUALITY", "PAST PERFORMANCE"],
    4: ["FINANCIAL HEALTH & BALANCE SHEET", "FINANCIAL HEALTH AND BALANCE SHEET", "FINANCIAL HEALTH"],
    5: ["DIVIDEND & CAPITAL ALLOCATION", "DIVIDEND AND CAPITAL ALLOCATION", "DIVIDENDS", "DIVIDEND"],
    6: ["MANAGEMENT & COMPENSATION", "MANAGEMENT AND COMPENSATION", "MANAGEMENT"],
    7: ["OWNERSHIP STRUCTURE & INSIDER SENTIMENT", "OWNERSHIP STRUCTURE AND INSIDER SENTIMENT",
        "OWNERSHIP STRUCTURE", "OWNERSHIP"],
    8: ["NARRATIVE VERDICT", "VERDICT & SUMMARY", "VERDICT AND SUMMARY", "VERDICT", "SUMMARY"],
}

_HEADING_START = re.compile(r"^[ \t]*(?:#{1,6}[ \t]*)?(?:\*\*|__)?[ \t]*([1-8])[ \t]*[.):][ \t]*", re.M)


def split_report_sections(text: str) -> dict:
    """Split the 8-section equity write-up into {section number: body}.

    The old splitter only recognised a heading written as plain text at the
    very start of a line ("2. FUTURE GROWTH"). Both the AI and the built-in
    template write bold headings ("**2. FUTURE GROWTH & OUTLOOK**"), so the
    split never happened: section 1 (Valuation) received the WHOLE write-up,
    including the verdict, and every other section showed "unavailable".
    This accepts markdown headings (#, **, __), title or upper case, "&" or
    "and", and a body on the same line or the next. A section that's absent
    is simply missing from the result; text before the first heading is
    ignored.
    """
    if not text:
        return {}
    found = []  # (heading_start, body_start, number)
    for m in _HEADING_START.finditer(text):
        n = int(m.group(1))
        rest = text[m.end(): m.end() + 120]
        upper = rest.upper()
        title = next((t for t in EQUITY_SECTION_TITLES[n] if upper.startswith(t)), None)
        if title is None:
            continue
        body_start = m.end() + len(title)
        # Skip the rest of a longer heading line (e.g. "FAIR VALUE**", ":", " —").
        tail = re.match(r"[^\n*_:—–-]{0,40}?(?:\*\*|__)?[ \t]*[:—–-]?[ \t]*", text[body_start:])
        if tail and ("**" in tail.group(0) or "__" in tail.group(0) or tail.group(0).strip(" \t") in ("", ":", "—", "–", "-")):
            body_start += tail.end()
        found.append((m.start(), body_start, n))
    sections = {}
    for i, (_, body_start, n) in enumerate(found):
        end = found[i + 1][0] if i + 1 < len(found) else len(text)
        body = text[body_start:end].strip().strip("*_").strip()
        if body and n not in sections:
            sections[n] = body
    return sections


def _plain_check(label):
    """'Reasonable P/E (<25x)' -> 'reasonable P/E' for use mid-sentence."""
    text = re.sub(r"\s*\([^)]*\)", "", str(label)).strip()
    # lower-case ordinary words; keep acronyms like P/E, ROE, YoY, EV/EBITDA
    return " ".join(w if (sum(ch.isupper() for ch in w) > 1 or "/" in w) else w.lower() for w in text.split())


def _fmt_money(cur, v):
    try:
        return f"{cur}{float(v):,.0f}"
    except (TypeError, ValueError):
        return None


def _algorithmic_fallback_report(metrics, ticker, reason="no_key"):
    """Built-in, template-based write-up used when the AI isn't available.
    Uses only figures the app has already worked out — nothing invented —
    and leaves a section out entirely when there's nothing real to say,
    instead of filling it with "outside this model's scope". `reason` is
    "no_key" (no GEMINI_API_KEY set) or "error" (the AI call failed)."""
    from athenaeum.utils.helpers import to_float
    pred = metrics.get('predictive', {}) or {}
    cur = metrics.get('currency', '₹')
    price = to_float(metrics.get('price'))
    verdict = pred.get('verdict', 'N/A')
    secs = {}

    base, bear, bull = (to_float(pred.get(k)) for k in ('base_value', 'bear_value', 'bull_value'))
    multiples = [f"{label} {to_float(metrics.get(key)):.1f}x" for key, label in
                 (('pe_ratio', 'P/E'), ('pb_ratio', 'P/B'), ('ev_ebitda', 'EV/EBITDA'))
                 if to_float(metrics.get(key)) is not None]
    if base and price:
        gap = (price / base - 1) * 100  # same convention as the fair-value chart
        v = (f"The model puts fair value at about {_fmt_money(cur, base)}; today's price of "
             f"{_fmt_money(cur, price)} is about {abs(gap):.0f}% {'above' if gap > 0 else 'below'} that, "
             f"so the shares look {'expensive' if gap > 0 else 'cheap'} on its numbers.")
        if bear and bull and abs(bear - bull) > 0.01 * base:
            v += f" In a weaker case it's {_fmt_money(cur, bear)}; in a stronger one {_fmt_money(cur, bull)}."
    else:
        v = ""  # the page itself says there's no fair value; don't repeat it here
    if multiples:
        v += (" " if v else "") + "It trades at " + ", ".join(multiples) + "."
    if v:
        secs[1] = v

    g = []
    if to_float(metrics.get('analyst_growth_pct')) is not None:
        g.append(f"Analysts expect earnings to grow about {to_float(metrics['analyst_growth_pct']):.0f}% a year.")
    if to_float(metrics.get('revenue_cagr')) is not None:
        g.append(f"Sales have grown about {to_float(metrics['revenue_cagr']):.1f}% a year over the years on record.")
    if metrics.get('order_book_hits'):
        g.append("Recent news mentions new orders or guidance: " + ", ".join(metrics['order_book_hits'][:3]) + ".")
    if g:
        secs[2] = " ".join(g)

    p = []
    yoy = to_float(metrics.get('pat_yoy'))
    if yoy is not None:
        p.append(f"Profit was {'up' if yoy >= 0 else 'down'} {abs(yoy):.1f}% on a year ago.")
    roe = to_float(metrics.get('roe'))
    if roe is not None:
        p.append(f"It earns {roe:.1f}% a year on shareholders' money (return on equity).")
    nm = to_float(metrics.get('net_margin'))
    if nm is not None:
        p.append(f"It keeps {nm:.1f}% of its sales as profit.")
    if metrics.get('is_turnaround'):
        p.append("The model flags it as a possible turnaround: losses recently, but the latest quarter was profitable.")
    if p:
        secs[3] = " ".join(p)

    h = []
    de = to_float(metrics.get('debt_to_equity'))
    if de is not None:
        h.append(f"Debt is {de:.2f}x shareholders' money — " +
                 ("high." if de > 1 else "moderate." if de > 0.5 else "low."))
    ic = to_float(metrics.get('interest_coverage'))
    if ic is not None:
        h.append(f"Operating profit covers interest costs {ic:.1f} times.")
    if h:
        secs[4] = " ".join(h)

    dy = to_float(metrics.get('dividend_yield'))
    if dy:
        secs[5] = f"The dividend over the last year works out to {dy:.2f}% of today's price."

    sh = metrics.get('shareholding') or {}
    if sh and "Data Unavailable" not in sh:
        parts = [f"{k.lower()} {v:.0f}%" for k, v in sh.items() if isinstance(v, (int, float))]
        if parts:
            secs[7] = "Who owns the shares: " + ", ".join(parts) + "."

    comp = pred.get('composite_score')
    parts = []
    if pred.get('fundamental_score') is not None:
        parts.append(f"business quality {pred['fundamental_score']:.0f}/100")
    if pred.get('intrinsic_score') is not None:
        parts.append(f"price vs value {pred['intrinsic_score']:.0f}/100")
    if pred.get('technical_score') is not None:
        parts.append(f"price trend {pred['technical_score']:.0f}/100")
    vt = f"Verdict: {verdict}."
    if comp is not None:
        vt += f" Overall score {comp:.0f}/100" + (f" ({', '.join(parts)})." if parts else ".")
    if not pred.get('has_fair_value', True):
        vt += " Without a fair value estimate the verdict can't go above OBSERVE."
    checks = [c for key in ('valuation_checks', 'past_checks', 'health_checks')
              for c in (metrics.get(key) or []) if isinstance(c, (list, tuple)) and len(c) >= 2]
    good = [c[0] for c in checks if c[1] is True][:3]
    bad = [c[0] for c in checks if c[1] is False][:3]
    if good:
        vt += " Going for it: " + "; ".join(_plain_check(g) for g in good) + "."
    if bad:
        vt += " Holding it back: " + "; ".join(_plain_check(b) for b in bad) + "."
    # (Why the AI write-up isn't shown is captioned by the page itself; `reason`
    # is kept so callers can tell the two fallback cases apart.)
    secs[8] = vt

    return "\n".join(f"**{n}. {EQUITY_SECTION_TITLES[n][0]}**\n{body}\n" for n, body in sorted(secs.items()))


def _equity_prompt(metrics, ticker):
    pred = metrics.get('predictive', {}) or {}
    cur = metrics.get('currency', '₹')
    news_titles = "; ".join([n['title'] for n in (metrics.get('recent_news') or [])[:5]]) or "No recent headlines found."
    order_book_note = (f"Forward catalyst signal(s) in recent news: {', '.join(metrics.get('order_book_hits', [])[:4])}."
                       if metrics.get('order_book_hits') else "No explicit order-book/guidance signal in recent news.")
    if pred.get('has_fair_value', True) and pred.get('target_price') is not None:
        fair = (f"Fair value (base) {cur}{pred.get('base_value')}, bear {cur}{pred.get('bear_value')}, "
                f"bull {cur}{pred.get('bull_value')}; model: {pred.get('model_used')}; growth assumed "
                f"{pred.get('growth_used')}%.")
    else:
        fair = "No fair value could be estimated (not enough financial data) — say so plainly; do not invent one."
    sh = metrics.get('shareholding') or {}
    sh_txt = ("unavailable" if (not sh or "Data Unavailable" in sh)
              else ", ".join(f"{k} {v}%" for k, v in sh.items()))
    officers = len(metrics.get('company_officers') or [])

    def fv(key, suffix=""):
        v = metrics.get(key)
        return "n/a" if v in (None, "N/A", "") else f"{v}{suffix}"

    return (f"Company: {metrics.get('name', ticker)} ({ticker}). Sector: {metrics.get('sector')}, "
            f"industry: {metrics.get('industry')}.{' TURNAROUND flagged.' if metrics.get('is_turnaround') else ''}\n"
            f"Price {cur}{metrics.get('price')}. P/E {fv('pe_ratio')}. P/B {fv('pb_ratio')}. EV/EBITDA {fv('ev_ebitda')}.\n"
            f"{fair}\n"
            f"Profit growth vs a year ago {fv('pat_yoy')}. Revenue growth per year {fv('revenue_cagr', '%')}. "
            f"Analyst growth forecast {fv('analyst_growth_pct', '%')}. ROE {fv('roe')}. Net margin {fv('net_margin')}. "
            f"Operating margin {fv('operating_margin', '%')}.\n"
            f"Debt/equity {fv('debt_to_equity')}. Interest cover {fv('interest_coverage', 'x')}. "
            f"Dividend yield {fv('dividend_yield', '%')}.\n"
            f"Shareholding: {sh_txt}. Officers listed: {officers}.\n"
            f"{order_book_note}\n"
            f"Model verdict: {pred.get('verdict')} — overall score {pred.get('composite_score')}/100 "
            f"(business quality {pred.get('fundamental_score')}, price vs value {pred.get('intrinsic_score')}, "
            f"price trend {pred.get('technical_score')}).\n"
            f"Recent headlines: {news_titles}")


def generate_equity_narrative(metrics, ticker):
    """Returns ({section number: text}, source) where source is "ai",
    "fallback_no_key" or "fallback_error:<error type>". Never raises: an AI failure must
    not throw away an already-computed analysis."""
    if not _gemini_key() or genai is None:
        return split_report_sections(_algorithmic_fallback_report(metrics, ticker, "no_key")), "fallback_no_key"
    try:
        client = genai.Client(api_key=_gemini_key())
        titles = "\n".join(f"{n}. {t[0]}" for n, t in EQUITY_SECTION_TITLES.items())
        sys = (
            "You explain a stock screening model's results to an ordinary Indian investor who is not a "
            "finance expert. Use plain, everyday words; when a ratio is needed, say in a few words what it "
            "means. You are not an analyst with access to filings: explain and stress-test only the "
            "numbers given, and never invent figures.\n"
            "Write exactly these 8 sections, each starting with its heading on its own line, written "
            f"exactly like this:\n{titles}\n"
            "Keep each section to 2-4 sentences. If a section has no data (e.g. no dividend or no "
            "ownership data), write one short sentence saying so. Section 8 must agree with the model "
            "verdict you are given. Treat news headlines as weak evidence. If a fair value is given and "
            "the implied gain is above +150% or the fall beyond -50%, say that looks extreme. Scores are "
            "model scores, not probabilities."
        )
        resp = client.models.generate_content(
            model=GEMINI_MODEL, contents=_equity_prompt(metrics, ticker),
            config=types.GenerateContentConfig(system_instruction=sys, temperature=0.2),
        )
        sections = split_report_sections(getattr(resp, "text", None) or "")
        if len(sections) >= 4 and 8 in sections:
            return sections, "ai"
        logger.warning("Gemini equity narrative for %s had %d usable sections; using built-in summary.",
                       ticker, len(sections))
        why = "reply didn't follow the 8-section format"
    except Exception as e:
        logger.warning("Gemini equity narrative failed for %s (%s); using built-in summary.", ticker, e)
        # Error type and HTTP code only — never the message text, which could echo request details.
        code = getattr(e, "code", None) or getattr(e, "status_code", None)
        why = f"{type(e).__name__}{f' {code}' if code else ''}"
    return split_report_sections(_algorithmic_fallback_report(metrics, ticker, "error")), f"fallback_error:{why}"


def generate_comprehensive_report(metrics, ticker):
    """Backward-compatible text form of generate_equity_narrative."""
    sections, _ = generate_equity_narrative(metrics, ticker)
    return "\n".join(f"**{n}. {EQUITY_SECTION_TITLES[n][0]}**\n{body}\n" for n, body in sorted(sections.items()))


# ============================================================
# IPO FEATURE — DATA ENGINE (ipomarket.in primary + graceful fallbacks)
# ============================================================
from datetime import datetime, timedelta
from html import escape as _esc

_IPO_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9",
}


def _algorithmic_fallback_ipo_narrative(detail: dict, score, verdict, pros, cons, bucket: str = "current") -> str:
    """Deterministic, template-based IPO narrative used when GEMINI_API_KEY is not
    configured. Mirrors the AI narrative's Key Strengths / Key Risks / Should You
    Invest? structure using only numbers already scraped/computed — nothing invented."""
    name = detail.get("name") or "This IPO"
    news_titles = [n.get("title", "") for n in (detail.get("ipo_news") or [])[:4] if n.get("title")]
    vm = detail.get("valuation_matrix") or {}
    fins = detail.get("financials") or []
    latest_fin = fins[-1] if fins else {}

    lines = [f"**{name}** — algorithmic summary (GEMINI_API_KEY not configured; showing the model's own data, not AI-authored analysis)."]
    lines.append(f"Offer: {detail.get('offer_type', 'N/A')}. Issue size: {detail.get('issue_size_str', 'N/A')}. "
                 f"Price band: {detail.get('price_band_str', 'N/A')}.")
    if latest_fin:
        lines.append(f"Latest reported year ({latest_fin.get('year', 'N/A')}): revenue "
                     f"₹{latest_fin.get('revenue_cr', 'N/A')} Cr, PAT ₹{latest_fin.get('pat_cr', 'N/A')} Cr.")
    if detail.get("revenue_cagr") is not None:
        lines.append(f"Revenue CAGR across reported years: {detail['revenue_cagr']}%.")
    if vm.get("pre") or vm.get("post"):
        pre_pe = vm.get("pre", {}).get("pe")
        post_pe = vm.get("post", {}).get("pe")
        lines.append(f"Valuation: pre-IPO P/E {pre_pe if pre_pe is not None else 'N/A'}x, "
                     f"post-IPO (diluted) P/E {post_pe if post_pe is not None else 'N/A'}x.")
    if bucket != "upcoming" and detail.get("gmp_pct") is not None:
        lines.append(f"Grey market premium: {detail['gmp_pct']}%. Subscription: "
                     f"{detail.get('subscription_total', 'N/A')}x overall.")

    lines.append("\n**Key Strengths:** " + ("; ".join(pros[:4]) if pros else "None flagged by the model."))
    lines.append("**Key Risks:** " + ("; ".join(cons[:4]) if cons else "None flagged by the model."))
    if news_titles:
        lines.append("**Recent news:** " + "; ".join(news_titles))

    if bucket == "current":
        lines.append(f"\n**Should You Invest?** Model verdict: **{verdict}** (score {score}/100). "
                     "This is a template-generated readout of the quantitative score, not independent judgment.")
    elif bucket == "closed":
        lines.append("\nThis IPO has closed for bidding — figures above reflect the latest data captured; "
                     "no BUY/ABSTAIN verdict is given for a closed issue.")
    else:
        lines.append("\nThis IPO has not yet opened — GMP, subscription, and a verdict aren't available yet.")
    return "\n".join(lines)


def ipo_ai_narrative(detail: dict, score, verdict, pros, cons, bucket: str = "current") -> str:
    if not _gemini_key() or genai is None:
        return _algorithmic_fallback_ipo_narrative(detail, score, verdict, pros, cons, bucket)
    try:
        client = genai.Client(api_key=_gemini_key())
        if bucket == "current":
            sys = (
                "You are an IPO research synthesis layer producing a Tier-1 institutional-style note. "
                "You are given: issue structure (size, fresh/OFS split, price band, dates), 3-year financials "
                "(revenue, EBITDA, PAT, assets, net worth, borrowings), margin ratios (ROE, ROCE, PAT margin, "
                "debt/equity), a pre-IPO vs. post-IPO valuation matrix (EPS, P/E, market cap — post-IPO figures "
                "are already diluted for the fresh issue), GMP and subscription data, and recent news headlines. "
                "Use the news to give real-world context for the numbers — say plainly whether it supports or "
                "challenges the quantitative picture, don't just restate headlines. "
                "Structure your output in exactly these sections, in this order:\n"
                "**Key Strengths** — 3-5 bullet points, specific to this business and its numbers.\n"
                "**Key Risks** — 3-5 bullet points, specific business risks (not generic market risk).\n"
                "**Should You Invest?** — a direct verdict consistent with the given model score, weighing "
                "valuation (is post-IPO dilution reasonable given growth/margins?), financial trend, and news "
                "context together.\n"
                "Do not invent numbers beyond what is given to you."
            )
        elif bucket == "closed":
            sys = (
                "You are an IPO research synthesis layer. This IPO has closed for bidding. Using the issue "
                "structure, 3-year financials, valuation matrix, GMP, and subscription data given, summarize: "
                "**Key Strengths**, **Key Risks**, and the issue outcome (subscription/GMP and listing result if "
                "available). Weave in any recent news for context. Do NOT give a BUY/ABSTAIN recommendation for "
                "a closed issue — there is nothing left to decide. Do not invent numbers."
            )
        else:
            sys = (
                "You are an IPO research synthesis layer. This IPO has not yet opened. Using the issue structure "
                "and any 3-year financials/valuation-matrix data given, summarize **Key Strengths** and **Key "
                "Risks** from the business fundamentals alone. Do NOT invent GMP, subscription, or a BUY/ABSTAIN "
                "verdict — flag explicitly that these aren't available yet. Weave in any recent news for context."
            )

        news_txt = "; ".join(n.get("title", "") for n in (detail.get("ipo_news") or [])[:4]) or "None found."
        fins = detail.get("financials") or []
        fin_txt = "; ".join(
            f"{f.get('year','?')}: revenue ₹{f.get('revenue_cr','N/A')}Cr, EBITDA ₹{f.get('ebitda_cr','N/A')}Cr, "
            f"PAT ₹{f.get('pat_cr','N/A')}Cr, assets ₹{f.get('assets_cr','N/A')}Cr, net worth ₹{f.get('net_worth_cr','N/A')}Cr, "
            f"borrowings ₹{f.get('borrowings_cr','N/A')}Cr"
            for f in fins[-3:]
        ) or "Not available."
        vm = detail.get("valuation_matrix") or {}
        vm_txt = (f"Pre-IPO: EPS ₹{vm['pre']['eps']}, P/E {vm['pre']['pe']}x, market cap ₹{vm['pre']['market_cap_cr']}Cr. "
                  f"Post-IPO (diluted): EPS ₹{vm['post']['eps']}, P/E {vm['post']['pe']}x, market cap ₹{vm['post']['market_cap_cr']}Cr."
                  if vm.get("pre") and vm.get("post") else "Not available.")
        roe_txt = (f"ROE by year: {detail['roe_by_year']}. ROCE by year: {detail.get('roce_by_year','N/A')}."
                   if detail.get("roe_by_year") else "Not available.")

        prompt = (
            f"IPO: {detail.get('name')} ({detail.get('symbol')}). Bucket: {bucket}.\n"
            f"ISSUE STRUCTURE — Offer: {detail.get('offer_type','N/A')}. Total issue: {detail.get('issue_size_str','N/A')}. "
            f"Fresh issue: {detail.get('fresh_issue_str','N/A')}. OFS: {detail.get('ofs_str','N/A')}. "
            f"Price band: {detail.get('price_band_str','N/A')}. Lot size: {detail.get('lot_size','N/A')}. "
            f"Open/Close/Allotment/Listing: {detail.get('open_date_str','N/A')} / {detail.get('close_date_str','N/A')} / "
            f"{detail.get('allotment_date_str','N/A')} / {detail.get('listing_date_str','N/A')}.\n"
            f"3-YEAR FINANCIALS (₹ Cr) — {fin_txt}\n"
            f"MARGIN RATIOS — {roe_txt}\n"
            f"VALUATION MATRIX — {vm_txt}\n"
            f"Revenue CAGR: {detail.get('revenue_cagr','N/A')}%. Profitable in latest year: {detail.get('is_profitable_latest','N/A')}.\n"
            f"GMP%: {detail.get('gmp_pct','N/A')}. Subscription (overall): {detail.get('subscription_total','N/A')}x "
            f"(QIB {detail.get('subscription_qib','N/A')}x / NII {detail.get('subscription_nii','N/A')}x / "
            f"Retail {detail.get('subscription_retail','N/A')}x).\n"
            f"Model score: {score}. Model verdict: {verdict}. "
            f"Model-flagged pros: {'; '.join(pros[:4]) or 'None'}. Model-flagged cons: {'; '.join(cons[:4]) or 'None'}.\n"
            f"About: {(detail.get('about') or '')[:400]}.\n"
            f"Recent news headlines: {news_txt}"
        )
        resp = client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt,
            config=types.GenerateContentConfig(system_instruction=sys, temperature=0.2))
        return resp.text
    except Exception as e:
        return _algorithmic_fallback_ipo_narrative(detail, score, verdict, pros, cons, bucket)



# ---------------------------------------------------------------------------
# Mutual fund summary
# ---------------------------------------------------------------------------

def _fmt_pct(v):
    return "n/a" if v is None else f"{v:.1f}%"


def _algorithmic_fallback_mf_summary(report: dict) -> str:
    """Plain-language summary built only from the model's own numbers, used
    when GEMINI_API_KEY isn't configured or the call fails."""
    v = report["verdict"]
    st_ = report["stats"]
    lines = [f"**Verdict: {v['label']}.** {v['headline']}"]
    lines.append(
        f"Over the last 3 years it grew {_fmt_pct(st_.get('r3'))} a year"
        + (f" and over 5 years {_fmt_pct(st_.get('r5'))} a year." if st_.get('r5') is not None else ".")
    )
    def lc_first(t):  # "Beat the Nifty 50" -> "beat the Nifty 50" (keeps proper nouns)
        return t[:1].lower() + t[1:]
    if v["strengths"]:
        lines.append("**What's working:** " + "; ".join(lc_first(c[0]) for c in v["strengths"][:3]) + ".")
    if v["weaknesses"]:
        lines.append("**What isn't:** " + "; ".join(lc_first(c[0]) for c in v["weaknesses"][:3]) + ".")
    for a in v["actions"]:
        lines.append(a)
    lines.append("*Written from the model's own numbers (no GEMINI_API_KEY configured), not an AI-authored analysis.*")
    return "\n\n".join(lines)


def _mf_details_txt(d: dict | None) -> str:
    if not d:
        return "Fund details (fee, holdings, managers): unavailable."
    top = ", ".join(f"{h['name']} {h['weight']:.1f}%" for h in (d.get("holdings") or [])[:5])
    credit = d.get("credit")
    credit_txt = (f" Bond quality: {credit['top']:.0f}% top-rated/government/cash, {credit['low']:.0f}% lower-rated."
                  if credit else "")
    return (f"Fund details (Tickertape, as of {d.get('as_of')}): yearly fee {d.get('fee_total')}% all-in; "
            f"fund size ₹{d.get('fund_size_cr')} Cr; exit load: {(d.get('exit_load_text') or 'n/a')[:120]}; "
            f"benchmark {d.get('benchmark')}; {d.get('n_holdings')} holdings, top 10 = {d.get('top10_weight') or 0:.0f}% of the fund; "
            f"top holdings: {top or 'n/a'}; yield (debt funds): {d.get('ytm') or 'n/a'}%;{credit_txt} "
            f"managers: {', '.join(m['name'] for m in d.get('managers') or []) or 'n/a'}.")


def mf_ai_summary(report: dict) -> str:
    """Short plain-English explanation of a mutual fund report. The model's
    verdict is passed in and the AI is told to stay consistent with it — it
    explains the numbers, it doesn't re-decide them."""
    if not _gemini_key() or genai is None:
        return _algorithmic_fallback_mf_summary(report)
    try:
        client = genai.Client(api_key=_gemini_key())
        st_, v, pos = report["stats"], report["verdict"], report["positions"]
        nifty = report.get("nifty") or {}
        p3 = pos.get("r3") or {}
        sys = (
            "You explain a mutual fund's track record to an ordinary Indian investor who is not a finance "
            "expert. Use plain, everyday words. Never use jargon such as Sharpe ratio, standard deviation, "
            "alpha, beta, drawdown, CAGR, XIRR, quartile or percentile — say 'grew X% a year', 'its worst fall', "
            "'how bumpy the ride was', 'did better than N of M similar funds' instead. "
            "Write exactly three short sections with these bold headings: **How it has done**, "
            "**Watch out for**, **Should you invest?**. Keep the whole thing under 200 words. "
            "Your answer to 'Should you invest?' must agree with the model verdict you are given. "
            "Use only the numbers given; do not invent any. If fund details (fee, holdings, managers) are "
            "given, use them; if they are marked unavailable, say once that the fee and holdings couldn't be "
            "checked. Mention once that past returns don't guarantee future ones."
        )
        checks_txt = "; ".join(f"{c[0]}: {'yes' if c[1] else 'no'} ({c[2]})"
                               for axis in report["checks"].values() for c in axis if c[1] is not None)
        prompt = (
            f"Fund: {report['name']} ({report.get('fund_house','')}). Category: {report['category']}. "
            f"Plan: {report.get('plan_kind') or 'unknown'}, option: {report.get('option_kind') or 'unknown'}.\n"
            f"Age: {st_['age']:.1f} years. Yearly growth — 1y {_fmt_pct(st_.get('r1'))}, 3y {_fmt_pct(st_.get('r3'))}, "
            f"5y {_fmt_pct(st_.get('r5'))}, since launch {_fmt_pct(st_.get('since_launch'))}.\n"
            f"Nifty 50 yearly growth (price only): 3y {_fmt_pct(nifty.get('r3'))}, 5y {_fmt_pct(nifty.get('r5'))}.\n"
            f"Compared with {report['n_peers']} similar funds over 3 years: beat {p3.get('beaten','n/a')} of {p3.get('n','n/a')}; "
            f"typical similar fund grew {_fmt_pct(p3.get('median'))} a year.\n"
            f"Worst fall in last 3 years: {_fmt_pct(st_.get('mdd3'))}. How bumpy (yearly swing): {_fmt_pct(st_.get('vol3'))}.\n"
            f"Checks: {checks_txt}\n"
            f"{_mf_details_txt(report.get('details'))}\n"
            f"Model verdict: {v['label']} — {v['headline']} Suggested actions: {' '.join(v['actions']) or 'none'}."
        )
        resp = client.models.generate_content(
            model=GEMINI_MODEL, contents=prompt,
            config=types.GenerateContentConfig(system_instruction=sys, temperature=0.2))
        return resp.text or _algorithmic_fallback_mf_summary(report)
    except Exception as e:
        logger.warning("Gemini MF summary failed: %s", e)
        return _algorithmic_fallback_mf_summary(report)
