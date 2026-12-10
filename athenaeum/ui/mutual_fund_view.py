"""Mutual Fund Analysis tab: search a fund, then a report laid out like the
stock report (sidebar + Snowflake + numbered sections) ending in a verdict
on whether the fund is worth investing in."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from athenaeum.config import TEXT, TEXT_BODY, MUTED, BORDER, GREEN, RED, MF_RISK_FREE_PCT
from athenaeum.data.mutual_funds import (
    MAX_PEERS, classify_plan, display_label, fetch_nav_history, fetch_nifty50_history,
    fetch_peer_histories, fetch_scheme_list, find_twin, find_variant, search_schemes, select_peer_candidates,
)
from athenaeum.data.tickertape import fetch_fund_details
from athenaeum.models.mutual_fund_analysis import (
    AXES, GOOD_RETURN, build_fund_report, calendar_year_returns, inr, is_equity_category,
)
from athenaeum.ai.reports import mf_ai_summary
from athenaeum.ui.components import (
    card, custom_metric, narrative_checklist, score_bar_header, snowflake_chart, status_pill,
)
from athenaeum.utils.helpers import html_escape_fn as html_escape, render_ai_markdown

# Chart series colours, checked for colour-blind separation and contrast on
# the dark card surface (dataviz validator, Dec 2026). The brand gold
# (#D9A521) is too bright for a chart line on this background, so the fund
# uses a slightly deeper gold; the Nifty 50 a periwinkle blue. "Typical
# similar fund" is a neutral grey reference, always drawn dashed so it never
# relies on colour alone.
C_FUND = "#C4921B"
C_NIFTY = "#7A8CF0"
C_PEER = "#8D94A3"

NAV_ITEMS = [
    ("Overview", "mf-sec-overview"), ("1. Returns", "mf-sec-1"), ("2. vs Similar Funds", "mf-sec-2"),
    ("3. Consistency", "mf-sec-3"), ("4. Safety", "mf-sec-4"), ("5. Cost", "mf-sec-5"),
    ("6. Inside the Fund", "mf-sec-6"), ("7. Verdict", "mf-sec-7"),
]


def _pct(v, dp=1, signed=False):
    if v is None:
        return "—"
    return f"{v:+.{dp}f}%" if signed else f"{v:.{dp}f}%"


def _section(num, anchor, title, subtitle=None):
    st.markdown(
        f'<div id="{anchor}"></div><div class="swf-section-title"><span class="num">{num}</span>'
        f'<span class="title">{html_escape(title)}</span></div>'
        + (f'<div class="swf-section-subtitle">{html_escape(subtitle)}</div>' if subtitle else ""),
        unsafe_allow_html=True)


def _checklist_card(title, checks):
    passed = sum(1 for c in checks if c[1] is True)
    st.markdown(f'<div class="swf-card">{score_bar_header(title, passed, len(checks))}{narrative_checklist(checks)}</div>',
                unsafe_allow_html=True)


def _layout(fig, height=300, y_title=None, y_suffix=""):
    fig.update_layout(
        template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        height=height, margin=dict(t=36, b=10, l=10, r=10),
        font=dict(color=MUTED, size=12),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(color=TEXT)),
        xaxis=dict(showgrid=False, linecolor=BORDER),
        yaxis=dict(gridcolor=BORDER, zeroline=False, title=y_title, ticksuffix=y_suffix),
        hoverlabel=dict(bgcolor="#2A2A2F", font=dict(color=TEXT)),
    )
    return fig


def _verdict_tone_pill(verdict):
    return status_pill(verdict["label"], tone=verdict["tone"] if verdict["tone"] in ("green", "red", "orange") else "muted")


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

def growth_chart(df: pd.DataFrame):
    fig = go.Figure()
    styles = {"This fund": dict(color=C_FUND, width=2.5),
              "Typical similar fund": dict(color=C_PEER, width=2, dash="dash"),
              "Nifty 50": dict(color=C_NIFTY, width=2)}
    for col in ["This fund", "Typical similar fund", "Nifty 50"]:
        if col in df:
            fig.add_trace(go.Scatter(x=df.index, y=df[col], mode="lines", name=col, line=styles[col],
                                     hovertemplate="%{y:,.0f}"))
    _layout(fig, 320, y_title="₹")
    fig.update_layout(hovermode="x unified")
    fig.update_yaxes(tickprefix="₹", tickformat=",.0f", title=None)
    return fig


def calendar_chart(fund_years: dict, peer_years: dict):
    labels = list(fund_years)
    fig = go.Figure()
    fig.add_trace(go.Bar(x=labels, y=[fund_years[k] for k in labels], name="This fund",
                         marker=dict(color=C_FUND, cornerradius=4), hovertemplate="%{y:.1f}%<extra>This fund</extra>"))
    if peer_years:
        fig.add_trace(go.Bar(x=labels, y=[peer_years.get(k) for k in labels], name="Typical similar fund",
                             marker=dict(color=C_PEER, pattern=dict(shape="/", fgcolor="#2A2A2F"), cornerradius=4),
                             hovertemplate="%{y:.1f}%<extra>Typical similar fund</extra>"))
    _layout(fig, 280, y_suffix="%")
    fig.update_layout(barmode="group", bargap=0.3, bargroupgap=0.08)
    fig.add_hline(y=0, line=dict(color=BORDER, width=1))
    return fig


def peer_scatter(report):
    peers = [p for p in report["peer_rows"] if p.get("r3") is not None and p.get("vol3") is not None]
    st_ = report["stats"]
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=[p["vol3"] for p in peers], y=[p["r3"] for p in peers], mode="markers", name="Similar funds",
        marker=dict(color=C_PEER, size=9, opacity=0.75, line=dict(color="#222226", width=2)),
        text=[p["name"] for p in peers],
        hovertemplate="%{text}<br>Grew %{y:.1f}% a year · swings %{x:.1f}%<extra></extra>"))
    fig.add_trace(go.Scatter(
        x=[st_["vol3"]], y=[st_["r3"]], mode="markers+text", name="This fund",
        marker=dict(color=C_FUND, size=15, line=dict(color="#222226", width=2)),
        text=["This fund"], textposition="top center", textfont=dict(color=TEXT),
        hovertemplate="This fund<br>Grew %{y:.1f}% a year · swings %{x:.1f}%<extra></extra>"))
    _layout(fig, 340, y_suffix="%")
    fig.update_xaxes(title="How bumpy the ride was (yearly swing, %) → riskier", ticksuffix="%", showgrid=True, gridcolor=BORDER)
    fig.update_yaxes(title="Grew per year, last 3 years")
    return fig


def rolling_chart(roll: pd.Series, bench: pd.Series | None):
    fig = go.Figure()
    x = [p.to_timestamp(how="end") for p in roll.index]
    fig.add_trace(go.Scatter(x=x, y=roll.values, mode="lines", name="This fund", line=dict(color=C_FUND, width=2),
                             hovertemplate="%{y:.1f}%"))
    if bench is not None and len(bench):
        bx = [p.to_timestamp(how="end") for p in bench.index]
        fig.add_trace(go.Scatter(x=bx, y=bench.values, mode="lines", name="Nifty 50", line=dict(color=C_NIFTY, width=2),
                                 hovertemplate="%{y:.1f}%"))
    _layout(fig, 280, y_suffix="%")
    fig.update_layout(hovermode="x unified", showlegend=bench is not None and len(bench) > 0)
    fig.add_hline(y=0, line=dict(color=MUTED, width=1, dash="dot"))
    return fig


def drawdown_chart(dd: pd.Series):
    dd = dd[dd.index >= dd.index[-1] - pd.DateOffset(years=5)]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=dd.index, y=dd.values, mode="lines", name="Below previous high",
                             line=dict(color=C_FUND, width=1.5), fill="tozeroy", fillcolor="rgba(196,146,27,0.15)",
                             hovertemplate="%{y:.1f}% below its previous high<extra></extra>"))
    _layout(fig, 240, y_suffix="%")
    fig.update_layout(showlegend=False)
    return fig


def bars_chart(items, height=None, suffix="%"):
    """Horizontal bars for one series (sector or asset weights), biggest on top."""
    items = list(items)[::-1]
    fig = go.Figure(go.Bar(
        x=[v for _, v in items], y=[k for k, _ in items], orientation="h",
        marker=dict(color=C_FUND, cornerradius=4), text=[f"{v:.1f}{suffix}" for _, v in items],
        textposition="outside", textfont=dict(color=TEXT, size=12), cliponaxis=False,
        hovertemplate="%{y}: %{x:.1f}" + suffix + "<extra></extra>"))
    _layout(fig, height or max(160, 34 * len(items) + 40))
    fig.update_layout(showlegend=False, margin=dict(t=10, b=10, l=10, r=50), bargap=0.35)
    fig.update_xaxes(visible=False)
    fig.update_yaxes(gridcolor="rgba(0,0,0,0)", ticksuffix="  ", tickfont=dict(color=TEXT))
    return fig


def credit_chart(credit: dict):
    parts = [("Top-rated (AAA, government, cash)", credit["top"], GREEN),
             ("AA range", credit["mid"], "#F59E0B"), ("A or below / unrated", credit["low"], RED)]
    fig = go.Figure()
    for name, val, color in parts:
        if val > 0.05:
            fig.add_trace(go.Bar(x=[val], y=["Bonds"], orientation="h", name=f"{name} {val:.0f}%",
                                 marker=dict(color=color, line=dict(color="#222226", width=2)),
                                 hovertemplate=f"{name}: {val:.1f}%<extra></extra>"))
    _layout(fig, 120)
    fig.update_layout(barmode="stack", margin=dict(t=40, b=5, l=5, r=5))
    fig.update_xaxes(visible=False, range=[0, 100])
    fig.update_yaxes(visible=False)
    return fig


# ---------------------------------------------------------------------------
# Search + build
# ---------------------------------------------------------------------------

def _build_report(fund: dict, rows: list) -> dict | None:
    meta, series = fetch_nav_history(fund["code"])
    if series is None or series.empty:
        st.error("Couldn't download this fund's NAV history from mfapi.in. It may be very new, or the service "
                 "may be down — try again in a few minutes.")
        return None
    plan_kind = fund.get("plan_kind") or classify_plan(None, meta.get("scheme_name"))
    candidates = select_peer_candidates(rows, fund, plan_kind)
    peers = fetch_peer_histories(tuple(r["code"] for r in candidates), plan_kind)
    category = fund.get("category") or meta.get("scheme_category") or ""
    nifty = fetch_nifty50_history() if is_equity_category(category) else None
    twin = None
    if plan_kind in ("direct", "regular"):
        twin_row = find_twin(rows, fund, "regular" if plan_kind == "direct" else "direct")
        if twin_row:
            _, twin_series = fetch_nav_history(twin_row["code"])
            if twin_series is not None and not twin_series.empty:
                twin = {"plan_kind": twin_row["plan_kind"], "series": twin_series}
    report = build_fund_report(fund, meta, series, peers, nifty, twin, details=_fund_details(fund, rows))
    report["candidates_considered"] = len(candidates)
    report["peer_cap_hit"] = len(candidates) >= MAX_PEERS
    report["peer_calendar_years"] = _median_calendar(peers, list(report["calendar_years"]))
    report["ai_summary"] = mf_ai_summary(report)
    return report


def _fund_details(fund: dict, rows: list) -> dict | None:
    """Holdings, fee, size, managers etc. from the fund's Tickertape page.
    Tickertape's page is the Direct plan, Growth option, so that version's
    ISIN is what confirms the page is the right fund. Never fails the report."""
    try:
        isins = list(fund.get("isins") or [])
        dg = fund if (fund.get("plan_kind"), fund.get("option_kind")) == ("direct", "growth") \
            else find_variant(rows, fund, "direct", "growth")
        if dg:
            isins += dg.get("isins") or []
        return fetch_fund_details(fund.get("name") or "", tuple(dict.fromkeys(isins)))
    except Exception:
        return None


def _median_calendar(peers, labels):
    if not peers or not labels:
        return {}
    per_peer = [calendar_year_returns(s) for _, _, s in peers]
    out = {}
    for lab in labels:
        vals = sorted(p[lab] for p in per_peer if lab in p)
        if len(vals) >= 3:
            mid = len(vals) // 2
            out[lab] = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2
    return out


def _analyse(fund: dict, rows: list):
    with st.spinner(f"Analysing {fund.get('name')}: downloading NAV history and comparing with similar funds "
                    "(the first look at a category can take 20-30 seconds)..."):
        try:
            st.session_state.mf_report = _build_report(fund, rows)
        except Exception as e:
            st.session_state.mf_report = None
            st.error(f"Error while analysing this fund: {e}")


def _pick(fund: dict):
    """Clicked a fund in the results list: go straight to analysing it."""
    st.session_state.mf_pending = fund
    st.session_state.mf_matches = None


def _new_search():
    st.session_state.mf_matches = None


def render_mf_mode():
    """Search flow: type a name and press Enter (or Analyse). One match is
    analysed straight away; several replace the search box with a list of
    matches, and clicking one analyses it — no second button."""
    for key, default in (("mf_report", None), ("mf_matches", None), ("mf_pending", None), ("mf_last_query", "")):
        if key not in st.session_state:
            st.session_state[key] = default

    with st.spinner("Loading the list of funds from AMFI..."):
        rows = fetch_scheme_list()
    if not rows:
        st.error("Couldn't load AMFI's list of mutual funds right now (portal.amfiindia.com). "
                 "Try again in a few minutes.")
        return

    matches = st.session_state.mf_matches
    if matches:
        q = st.session_state.mf_last_query
        with st.container(border=True, key="mf_results"):
            h1, h2 = st.columns([4, 1])
            with h1:
                st.markdown(f"<div class='swf-sub' style='padding-top:6px;'>{len(matches)} funds match "
                            f"<b style='color:{TEXT};'>“{html_escape(q)}”</b> — click one to analyse it</div>",
                            unsafe_allow_html=True)
            with h2:
                st.button("✕ New search", key="mf_new_search", on_click=_new_search, use_container_width=True)
            for i, fund in enumerate(matches):
                st.button(display_label(fund), key=f"mf_pick_{i}", type="tertiary",
                          on_click=_pick, args=(fund,), use_container_width=True)
    else:
        with st.form("mf_search", border=False):
            col_q, col_btn = st.columns([4, 1])
            with col_q:
                query = st.text_input("Search a mutual fund", label_visibility="collapsed", key="mf_query",
                                      value=st.session_state.mf_last_query,
                                      placeholder="Search a mutual fund (e.g. Parag Parikh Flexi Cap, HDFC Mid Cap) and press Enter")
            with col_btn:
                submitted = st.form_submit_button("Analyse", type="primary", use_container_width=True)
        if submitted:
            st.session_state.mf_last_query = query
            found = search_schemes(rows, query, limit=30)
            if len((query or "").strip()) < 3:
                st.caption("Type at least 3 letters of the fund's name.")
            elif not found:
                st.caption("No fund matches that. Try fewer words, e.g. just the fund house and type (\"axis small cap\").")
            elif len(found) == 1:
                st.session_state.mf_pending = found[0]
            else:
                st.session_state.mf_matches = found
                st.rerun()

    if st.session_state.mf_pending is not None:
        fund, st.session_state.mf_pending = st.session_state.mf_pending, None
        _analyse(fund, rows)

    if st.session_state.mf_report:
        render_fund_report(st.session_state.mf_report)


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

def _plan_text(report):
    plan = {"direct": "Direct plan", "regular": "Regular plan"}.get(report.get("plan_kind"), "Plan not listed")
    opt = {"growth": "Growth", "idcw": "IDCW (payout)"}.get(report.get("option_kind"), "option not listed")
    return f"{plan} · {opt}"


def _render_inside(d: dict, report: dict):
    is_debt = report.get("asset_class") == "debt"
    c = st.columns(5 if is_debt and d.get("ytm") else 4)
    with c[0]: custom_metric("Fund size", f"{inr(d['fund_size_cr'])} Cr" if d.get("fund_size_cr") else "—")
    with c[1]: custom_metric("Yearly fee (Direct, all-in)", f"{d['fee_total']:.2f}%" if d.get("fee_total") is not None else "—")
    with c[2]: custom_metric("Number of holdings", str(d.get("n_holdings") or "—"))
    with c[3]: custom_metric("Top 10 holdings", f"{d['top10_weight']:.0f}% of fund" if d.get("top10_weight") else "—")
    if is_debt and d.get("ytm"):
        with c[4]: custom_metric("Current yield", f"{d['ytm']:.2f}%")
        st.caption("Current yield is roughly what the fund's bonds pay a year at today's prices, before the fee. "
                   "It's a guide to future returns, not a promise.")

    left, right = st.columns([1.25, 1])
    with left:
        st.markdown('<div class="swf-subsection-title">Top 10 holdings</div>', unsafe_allow_html=True)
        rows = []
        for h in (d.get("holdings") or [])[:10]:
            row = {"Holding": h["name"], "% of fund": f"{h['weight']:.2f}%"}
            if is_debt:
                row["Rating"] = h.get("rating") or "—"
            row["Change, 3 months"] = "—" if h.get("change_3m") is None else f"{h['change_3m']:+.2f} pts"
            rows.append(row)
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    with right:
        if d.get("asset_mix"):
            st.markdown('<div class="swf-subsection-title">What it holds</div>', unsafe_allow_html=True)
            mix = list(d["asset_mix"].items())
            top_mix = mix[:5] + ([("Other", sum(v for _, v in mix[5:]))] if len(mix) > 5 else [])
            st.plotly_chart(bars_chart(top_mix), use_container_width=True, config={"displayModeBar": False}, key="mf_mix")
        if d.get("sectors"):
            st.markdown('<div class="swf-subsection-title">Biggest sectors</div>', unsafe_allow_html=True)
            st.plotly_chart(bars_chart(d["sectors"][:8]), use_container_width=True, config={"displayModeBar": False},
                            key="mf_sectors")

    if is_debt and d.get("credit"):
        st.markdown('<div class="swf-subsection-title">Quality of the bonds it holds</div>', unsafe_allow_html=True)
        st.plotly_chart(credit_chart(d["credit"]), use_container_width=True, config={"displayModeBar": False}, key="mf_credit")

    m1, m2 = st.columns(2)
    with m1:
        mgrs = d.get("managers") or []
        body = "".join(
            f"<div style='margin-bottom:8px;'><b style='color:{TEXT};'>{html_escape(m['name'])}</b>"
            + (f"<span style='color:{MUTED};'> · {m['years']:g} years' experience</span>" if m.get("years") else "")
            + (f"<br><span style='color:{MUTED}; font-size:0.85em;'>{html_escape(m.get('qualification') or '')}</span>"
               if m.get("qualification") else "") + "</div>" for m in mgrs) or "<div class='swf-sub'>Not listed.</div>"
        card("Fund managers", body)
    with m2:
        facts = [("Benchmark", d.get("benchmark")), ("Risk level (SEBI riskometer)", d.get("risk_label")),
                 ("Exit load", d.get("exit_load_text")),
                 ("Minimum investment", inr(d["min_investment"]) if d.get("min_investment") else None),
                 ("Lock-in", _lock_in_text(d.get("lock_in")))]
        body = "".join(f"<div style='margin-bottom:8px;'><span style='color:{MUTED};'>{k}:</span> "
                       f"<span style='color:{TEXT}; white-space:pre-line;'>{html_escape(str(val))}</span></div>"
                       for k, val in facts if val)
        card("Key facts", body)
    as_of = f"{d['as_of']:%d %b %Y}" if d.get("as_of") else "latest disclosure"
    st.caption(f"Holdings as of {as_of}. Holdings, fee, exit load, managers and fund size come from the fund's page on "
               f"Tickertape ({d.get('url') or 'tickertape.in'}), used for personal research.")


def _lock_in_text(v) -> str:
    # Tickertape gives a bare number; ELSS funds (3-year lock-in) are the
    # common case, so small numbers read as years and large ones as days.
    if not v:
        return "None"
    return f"{v:g} year{'s' if v != 1 else ''}" if v <= 10 else f"{v:g} days"


def _size_fee_line(report) -> str:
    d = report.get("details") or {}
    bits = []
    if d.get("fund_size_cr"):
        bits.append(f"Fund size {inr(d['fund_size_cr'])} Cr")
    if d.get("fee_total") is not None:
        bits.append(f"Yearly fee {d['fee_total']:.2f}%" + (" (Direct plan)" if report.get("plan_kind") == "regular" else ""))
    if d.get("risk_label"):
        bits.append(f"{d['risk_label']} risk (SEBI riskometer)")
    return " · ".join(bits)


def render_fund_report(report: dict):
    st_ = report["stats"]
    v = report["verdict"]
    nav_date = report.get("nav_date")
    nav_date_txt = f"{nav_date:%d %b %Y}" if nav_date is not None else ""
    axis_scores = report["axis_scores"]

    # ---------------- Sidebar ----------------
    with st.sidebar:
        st.markdown(
            f'<div class="swf-sidebar-name">{html_escape(report["name"])}</div>'
            f'<div class="swf-sidebar-meta">{html_escape(report["category"])}</div>'
            f'<div class="swf-num" style="font-size:1.3em; font-weight:700; color:{TEXT};">NAV ₹{report["nav"]:,.2f}</div>'
            f'<div class="swf-sidebar-mcap">as of {nav_date_txt}</div>'
            f'<div style="margin-top:10px;">{_verdict_tone_pill(v)}</div>',
            unsafe_allow_html=True)
        try:
            st.plotly_chart(snowflake_chart(axis_scores, size="small", axes=AXES),
                            use_container_width=True, config={"displayModeBar": False}, key="mf_sf_small")
        except Exception:
            pass
        st.markdown("<ul class='swf-navlist'>" + "".join(
            f'<li><a class="swf-navlink" href="#{a}">{html_escape(lbl)}</a></li>' for lbl, a in NAV_ITEMS) + "</ul>",
            unsafe_allow_html=True)

    # ---------------- Overview ----------------
    st.markdown('<div id="mf-sec-overview"></div>', unsafe_allow_html=True)
    h1, h2 = st.columns([2.2, 1])
    with h1:
        launch = report.get("launch_date")
        st.markdown(
            f'<div class="swf-card"><div style="display:flex; justify-content:space-between; align-items:flex-start; gap:16px;">'
            f'<div><div class="swf-eyebrow">Mutual funds / {html_escape(report["category"])}</div>'
            f'<div style="font-size:1.35em; font-weight:800; margin-top:2px;">{html_escape(report["name"])}</div>'
            f'<div style="color:{MUTED}; font-size:0.9em;">{html_escape(report.get("fund_house") or "")} · {_plan_text(report)}'
            f' · AMFI code {report.get("code")}</div>'
            + (f'<div style="color:{MUTED}; font-size:0.9em; margin-top:2px;">{html_escape(_size_fee_line(report))}</div>'
               if _size_fee_line(report) else '')
            + f'<div style="margin-top:10px;">{_verdict_tone_pill(v)}</div></div>'
            f'<div style="text-align:right; white-space:nowrap;"><div class="swf-num" style="font-size:1.5em; font-weight:800;">₹{report["nav"]:,.2f}</div>'
            f'<div style="color:{MUTED}; font-size:0.8em;">NAV on {nav_date_txt}</div>'
            + (f'<div style="color:{MUTED}; font-size:0.8em;">History since {launch:%b %Y}</div>' if launch is not None else "")
            + '</div></div></div>', unsafe_allow_html=True)
        c = st.columns(4)
        with c[0]: custom_metric("1-year return", _pct(st_.get("r1")))
        with c[1]: custom_metric("3 years (per year)", _pct(st_.get("r3")))
        with c[2]: custom_metric("5 years (per year)", _pct(st_.get("r5")))
        with c[3]: custom_metric("Since launch (per year)", _pct(st_.get("since_launch")))
        gdf = report.get("growth_chart")
        if gdf is not None and not gdf.empty:
            years = max(1, round((gdf.index[-1] - gdf.index[0]).days / 365.25))
            st.markdown(f'<div class="swf-subsection-title">What ₹10,000 invested {years} year{"s" if years != 1 else ""} ago is worth now</div>',
                        unsafe_allow_html=True)
            st.plotly_chart(growth_chart(gdf), use_container_width=True, config={"displayModeBar": False}, key="mf_growth")
            if report.get("is_equity"):
                st.caption("Nifty 50 here is the price index, which leaves out dividends (worth roughly 1–1.5% a year), "
                           "so funds look slightly better against it than against the official total-return index.")
    with h2:
        with st.container(border=True):
            st.markdown('<div class="swf-card-title">Fund Snowflake</div>', unsafe_allow_html=True)
            try:
                st.plotly_chart(snowflake_chart(axis_scores, size="large", axes=AXES),
                                use_container_width=True, config={"displayModeBar": False}, key="mf_sf_large")
            except Exception:
                pass
            st.markdown(
                f"<div style='display:flex; justify-content:space-between; flex-wrap:wrap; gap:6px 14px; font-size:0.78em; color:{MUTED};'>"
                + "".join(f"<span>{a}: <b style='color:{TEXT};'>{int(s) if s is not None else '—'}</b></span>"
                          for a, s in axis_scores.items()) + "</div>", unsafe_allow_html=True)
            if v.get("composite") is not None:
                st.markdown(f"<div style='margin-top:10px; font-size:0.85em; color:{MUTED};'>Overall score "
                            f"<b style='color:{TEXT}; font-size:1.15em;'>{v['composite']}/100</b></div>", unsafe_allow_html=True)

    # ---------------- 1. Returns ----------------
    cls = report["asset_class"]
    _section(1, "mf-sec-1", "Returns",
             f"How much the fund has grown. For {'an equity' if cls == 'equity' else 'a ' + cls} fund we count "
             f"{GOOD_RETURN[cls]:.0f}% a year as a good long-run result.")
    _checklist_card("Returns Checks", report["checks"]["Returns"])
    sip = report.get("sip")
    if sip:
        s1, s2, s3 = st.columns(3)
        with s1: custom_metric(f"SIP: put in over {sip['years']} yrs", inr(sip["invested"]))
        with s2: custom_metric("Worth today", inr(sip["value"]))
        with s3: custom_metric("SIP return (per year)", _pct(sip.get("rate")))
        st.caption(f"Assumes {inr(sip['monthly'])} invested at the start of every month for the last {sip['years']} years, "
                   "with no tax or exit load deducted.")
    if report.get("calendar_years"):
        st.markdown('<div class="swf-subsection-title">Return in each calendar year</div>', unsafe_allow_html=True)
        st.plotly_chart(calendar_chart(report["calendar_years"], report.get("peer_calendar_years") or {}),
                        use_container_width=True, config={"displayModeBar": False}, key="mf_calendar")

    # ---------------- 2. vs Similar funds ----------------
    n = report["n_peers"]
    sub = (f"Compared with {n} other {report['category']} funds in the same plan type."
           if n else "No similar funds with enough history were available to compare against.")
    if report.get("peer_cap_hit"):
        sub += f" This category is large, so the comparison uses the {MAX_PEERS} longest-running funds in it."
    if "sectoral" in report["category"].lower() or "thematic" in report["category"].lower():
        sub += " Sector and theme funds each bet on different parts of the market, so treat this comparison loosely."
    _section(2, "mf-sec-2", "Compared with Similar Funds", sub)
    _checklist_card("Peer Checks", report["checks"]["Peers"])
    pos = report["positions"]
    rows = []
    for key, label in (("r1", "1 year"), ("r3", "3 years (per year)"), ("r5", "5 years (per year)")):
        p = pos.get(key)
        row = {"Period": label, "This fund": _pct(st_.get(key)), "Typical similar fund": _pct(p["median"]) if p else "—",
               "Rank": f"{p['rank']} of {p['out_of']}" if p else "—"}
        if report.get("nifty"):
            row["Nifty 50"] = _pct(report["nifty"].get(key))
        rows.append(row)
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
    if any(p.get("r3") is not None for p in report["peer_rows"]) and st_.get("r3") is not None and st_.get("vol3") is not None:
        st.markdown('<div class="swf-subsection-title">Return vs how bumpy the ride was (last 3 years)</div>',
                    unsafe_allow_html=True)
        st.plotly_chart(peer_scatter(report), use_container_width=True, config={"displayModeBar": False}, key="mf_scatter")
        st.caption("Top-left is best: more growth with smaller swings. Hover a dot to see the fund.")
    if report.get("top_peers"):
        st.markdown('<div class="swf-subsection-title">Best 3-year performers in this category</div>', unsafe_allow_html=True)
        tp = [{"Fund": p["name"], "3 years (per year)": _pct(p["r3"]), "5 years (per year)": _pct(p.get("r5")),
               "Yearly swing": _pct(p.get("vol3")), "Worst fall (3 yrs)": _pct(p.get("mdd3"))} for p in report["top_peers"]]
        st.dataframe(pd.DataFrame(tp), use_container_width=True, hide_index=True)

    # ---------------- 3. Consistency ----------------
    _section(3, "mf-sec-3", "Consistency",
             "Did the fund do well whenever you happened to invest, or only from one lucky starting point?")
    _checklist_card("Consistency Checks", report["checks"]["Consistency"])
    roll = report.get("rolling1")
    if roll is not None and len(roll) >= 6:
        st.markdown('<div class="swf-subsection-title">1-year return, for every month you could have invested in</div>',
                    unsafe_allow_html=True)
        bench_roll = report.get("nifty_rolling1")
        st.plotly_chart(rolling_chart(roll, bench_roll), use_container_width=True,
                        config={"displayModeBar": False}, key="mf_rolling")
        st.caption("Each point is the return of someone who invested 12 months before that date and held for exactly one year.")

    # ---------------- 4. Safety ----------------
    _section(4, "mf-sec-4", "Safety",
             "How rough the ride has been: the size of its falls and how quickly it recovered.")
    _checklist_card("Safety Checks", report["checks"]["Safety"])
    mdd = report.get("max_drawdown")
    k1, k2, k3 = st.columns(3)
    with k1: custom_metric("Yearly swing (3 yrs)", _pct(st_.get("vol3")))
    with k2: custom_metric("Worst fall (3 yrs)", _pct(st_.get("mdd3")))
    with k3: custom_metric("Worst fall ever", _pct(mdd["depth"]) if mdd else "—")
    dd = report.get("drawdown_curve")
    if dd is not None and len(dd) > 20:
        st.markdown('<div class="swf-subsection-title">How far below its previous high it was (last 5 years)</div>',
                    unsafe_allow_html=True)
        st.plotly_chart(drawdown_chart(dd), use_container_width=True, config={"displayModeBar": False}, key="mf_drawdown")

    # ---------------- 5. Cost ----------------
    _section(5, "mf-sec-5", "Cost",
             "Whether you're holding the cheapest version of this fund.")
    _checklist_card("Cost Checks", report["checks"]["Cost"])
    d = report.get("details")
    if d and d.get("fee_total") is not None:
        cap = f"Yearly fee {d['fee_total']:.2f}% all-in for the Direct plan"
        cap += ", so this Regular plan costs more than that." if report.get("plan_kind") == "regular" else "."
        if d.get("exit_load_text"):
            cap += f" Exit load: {d['exit_load_text'].splitlines()[0]}"
            cap += " …" if len(d["exit_load_text"].splitlines()) > 1 else "."
        st.caption(cap + " All returns in this report are already after the fee.")
    else:
        st.caption("The fund's yearly fee couldn't be loaded, so it isn't compared here. Returns shown are already "
                   "after the fee; for most people the Direct plan with the Growth option is the cheapest way to hold a fund.")

    # ---------------- 6. Inside the Fund ----------------
    _section(6, "mf-sec-6", "Inside the Fund", "What the fund owns, who runs it and what it charges.")
    if not d:
        st.info("Couldn't load this fund's holdings and fee details from Tickertape right now. The site may be busy, "
                "or blocking requests from the server this app runs on. Everything else in the report still applies.")
    else:
        _render_inside(d, report)

    # ---------------- 7. Verdict ----------------
    _section(7, "mf-sec-7", "Verdict: Is It Worth Investing In?")
    tone_color = {"green": GREEN, "red": RED}.get(v["tone"], "#F59E0B")
    st.markdown(
        f'<div class="swf-card" style="border-left: 4px solid {tone_color};">'
        f'<div style="display:flex; align-items:center; gap:12px; flex-wrap:wrap;">'
        f'<span style="font-size:1.6em; font-weight:800; color:{tone_color}; letter-spacing:0.02em;">{html_escape(v["label"])}</span>'
        + (f'<span style="color:{MUTED};">Overall score <b style="color:{TEXT};">{v["composite"]}/100</b></span>' if v.get("composite") is not None else "")
        + f'</div><div style="color:{TEXT_BODY}; margin-top:8px; line-height:1.55;">{html_escape(v["headline"])}</div>'
        + "".join(f'<div style="margin-top:8px; color:{TEXT};">👉 {html_escape(a)}</div>' for a in v["actions"])
        + '</div>', unsafe_allow_html=True)

    def _list(items, good):
        if not items:
            return "<div class='swf-sub'>None stood out.</div>"
        return "<ul style='padding-left:20px; margin-bottom:0; font-size:0.9em;'>" + "".join(
            f"<li style='margin-bottom:8px; color:{TEXT};'><b style='color:{GREEN if good else RED};'>{html_escape(lbl)}</b>"
            f"<br><span style='color:{MUTED}; font-size:0.9em;'>{html_escape(det)}</span></li>" for lbl, _, det in items) + "</ul>"

    p1, p2 = st.columns(2)
    with p1: card("✅ What's working", _list(v["strengths"], True))
    with p2: card("⚠️ What isn't", _list(v["weaknesses"], False))

    if v["label"] != "WORTH INVESTING" and report.get("better_peers"):
        st.markdown('<div class="swf-subsection-title">Similar funds that did better over 3 years</div>', unsafe_allow_html=True)
        bp = [{"Fund": p["name"], "3 years (per year)": _pct(p["r3"]), "5 years (per year)": _pct(p.get("r5")),
               "Yearly swing": _pct(p.get("vol3")), "AMFI code": p["code"]} for p in report["better_peers"]]
        st.dataframe(pd.DataFrame(bp), use_container_width=True, hide_index=True)
        st.caption("Search any of these above to get its own full report before deciding.")

    paras = [p.strip() for p in (report.get("ai_summary") or "").split("\n\n") if p.strip()]
    card("Summary", "".join(
        f"<p style='color:{TEXT_BODY}; font-size:0.92em; line-height:1.6em; white-space:pre-wrap; margin:0 0 10px 0;'>"
        f"{render_ai_markdown(p)}</p>" for p in paras))
    st.caption(
        "How this verdict is made: five scores (returns, rank among similar funds, consistency, safety, cost) are "
        f"combined, with rank among similar funds counting most. Funds under 3 years old aren't rated. It looks only at "
        f"the fund's past NAVs — not its fee, holdings or manager changes — and past returns don't guarantee future ones. "
        f"'Safe return' assumed: {MF_RISK_FREE_PCT:.1f}% a year. A screening tool, not investment advice; mutual fund "
        "investments are subject to market risks.")
