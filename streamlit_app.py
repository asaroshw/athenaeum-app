"""Athenaeum Financial Intelligence — Streamlit entrypoint."""
from __future__ import annotations
import logging
import base64
import pandas as pd
import streamlit as st

from athenaeum.config import (
    GOLD, BG, CARD_BG, CARD_BG_HOVER, BORDER, BORDER_STRONG, GREEN, GREEN_SOFT,
    RED, RED_SOFT, ORANGE, ORANGE_SOFT, MUTED, MUTED_SOFT, BLUE, PURPLE, TEXT,
    TEXT_BODY, ACCENT, ACCENT_SOFT,
)
from athenaeum.utils.helpers import html_escape_fn as html_escape, style_verdict_text, to_float, compute_risk_reward, render_ai_markdown
from athenaeum.data.equity import resolve_name_to_ticker, fetch_stock_data, fetch_extended_price_history, fetch_peer_comparison_data
from athenaeum.data.snapshot_store import save_snapshot, get_snapshot_history
from athenaeum.data.ipo import (
    fetch_ipo_list_categorized, fetch_ipo_detail, score_ipo,
    _render_ipo_list_rows, _render_ipo_detail_view,
)
from athenaeum.models.technical import compute_technical_regime_badges
from athenaeum.ui.components import (
    custom_metric, card, verdict_pill, status_pill, price_history_chart,
    render_52week_range, render_analyst_consensus, render_corporate_events_and_mfs, ownership_donut,
    render_technical_regime_badges, render_scenario_matrix,
    render_valuation_bands_chart, render_seasonality_heatmap, render_peer_scatter_chart,
    snowflake_chart, score_bar_header, narrative_checklist, fair_value_bar_chart,
)
from athenaeum.ai.reports import generate_equity_narrative
from athenaeum.ui.mutual_fund_view import render_mf_mode
from athenaeum.models.fundamentals import (
    valuation_checks, past_performance_checks, financial_health_checks, dividend_checks,
    future_growth_checks, score_from_checks,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("athenaeum")


st.set_page_config(
    page_title="Athenaeum Financial Intelligence",
    page_icon="📊",
    layout="wide",
)

st.markdown(f"""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Lora:wght@500;600;700&display=swap');

    /* ---------- Hide Streamlit chrome — make it read as a native app, not a script ---------- */
    #MainMenu {{ visibility: hidden; height: 0; }}
    header[data-testid="stHeader"] {{ display: none; }}
    div[data-testid="stToolbar"] {{ visibility: hidden; height: 0; position: fixed; }}
    div[data-testid="stDecoration"] {{ display: none; }}
    div[data-testid="stStatusWidget"] {{ visibility: hidden; height: 0; }}
    footer {{ visibility: hidden; height: 0; }}
    #stDecoration {{ display: none; }}
    .block-container {{ padding-top: 1.6rem; padding-bottom: 3rem; max-width: 1200px; }}

    /* ---------- Base ---------- */
    html, body, [class*="st-"], .stApp, div, span, p, table, th, td, label {{
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif !important;
    }}
    /* Simply Wall St pairs a serif for section headings/report titles with
       sans-serif for body copy and data — applied selectively via this
       class rather than globally, since numbers/tables should stay in the
       tabular sans-serif face. */
    .swf-serif, .swf-serif * {{ font-family: 'Lora', Georgia, serif !important; }}
    /* The blanket font rule above also hit Streamlit's own icon glyphs
       (expander arrows, the sidebar collapse button), which are text
       ligatures in the Material Symbols font — forcing Inter on them
       printed the raw word ("keyboard_arrow_right") over the label. */
    [data-testid="stIconMaterial"], span[class*="material-symbols"], .material-icons {{
        font-family: 'Material Symbols Rounded', 'Material Symbols Outlined', 'Material Icons' !important;
    }}
    .stApp {{ background-color: {BG}; color: {TEXT}; }}
    /* Prices, percentages, scores — tabular figures so digits line up in
       columns instead of each number claiming a slightly different width. */
    .swf-num, .swf-card, [data-testid="stMetricValue"], .stDataFrame {{
        font-variant-numeric: tabular-nums;
    }}

    /* ---------- Header ---------- */
    .swf-title-container {{ text-align: center; padding: 4px 0 22px 0; border-bottom: 1px solid {BORDER}; margin-bottom: 22px; }}
    .swf-title {{ font-size: 1.7em; font-weight: 800; color: {TEXT}; letter-spacing: -0.01em; }}
    .swf-eyebrow {{ color: {MUTED}; font-size: 0.72em; font-weight: 600; letter-spacing: 0.09em; text-transform: uppercase; }}

    /* ---------- Cards ---------- */
    .swf-card {{
        background-color: {CARD_BG}; border: 1px solid {BORDER}; border-radius: 12px;
        padding: 18px 20px; margin-bottom: 16px; transition: border-color 0.15s ease;
    }}
    .swf-card:hover {{ border-color: {BORDER_STRONG}; }}
    .swf-h {{ color:{BLUE}; font-weight:700; font-size:1.02em; margin-bottom:6px; }}
    .swf-sub {{ color:{MUTED}; font-size:0.85em; margin-left:0px; }}
    .swf-check-pass {{ color: {GREEN}; }}
    .swf-check-fail {{ color: {RED}; }}
    .swf-check-na {{ color: {MUTED}; }}

    /* Section titles: a numbered circular badge + serif title, matching the
       SWF report's "1. Valuation", "2. Future Growth" ... walkthrough
       structure. .num is the small gold-outlined number chip; .title is
       the serif heading text beside it. */
    .swf-section-title {{
        display: flex; align-items: center; gap: 12px;
        font-size: 1.35em; font-weight: 700; color: {TEXT}; margin-top: 8px;
        padding-top: 18px; border-top: 2px solid {ACCENT}; letter-spacing: -0.01em;
    }}
    .swf-section-title .num {{
        display: flex; align-items: center; justify-content: center;
        width: 30px; height: 30px; border-radius: 50%;
        border: 1.5px solid {ACCENT}; color: {ACCENT};
        font-size: 0.6em; font-weight: 800; flex-shrink: 0;
        font-family: 'Inter', sans-serif !important;
    }}
    .swf-section-title .title {{ font-family: 'Lora', Georgia, serif; }}
    .swf-section-subtitle {{
        color: {MUTED}; font-size: 0.92em; margin: 2px 0 16px 42px; line-height: 1.5;
    }}
    .swf-subsection-title {{
        font-family: 'Lora', Georgia, serif; font-size: 1.08em; font-weight: 600;
        color: {TEXT}; margin: 18px 0 8px 0;
    }}

    /* Score-bar header used atop each checklist card — "Valuation Score 2/6" */
    .swf-score-bar {{
        display: flex; align-items: center; justify-content: space-between;
        font-weight: 700; color: {TEXT}; font-size: 1.0em; margin-bottom: 10px;
    }}
    .swf-score-bar .score {{
        background: {ACCENT_SOFT}; color: {ACCENT}; border-radius: 999px;
        padding: 3px 11px; font-size: 0.85em; font-weight: 800;
        font-variant-numeric: tabular-nums;
    }}

    /* Narrative checklist rows — "✅ Bold Label: explanation" callouts,
       replacing a bare pass/fail table row with the SWF report's
       prose-style presentation. */
    .swf-narrative-check {{
        display: flex; align-items: baseline; gap: 9px;
        padding: 7px 0; font-size: 0.93em; line-height: 1.5;
    }}
    .swf-narrative-check .icon {{ flex-shrink: 0; }}
    .swf-narrative-check .body {{ flex: 1; min-width: 0; }}
    .swf-narrative-check .label {{ font-weight: 700; }}
    .swf-narrative-check .detail {{ color: {MUTED}; }}

    /* ---------- Pill badges ---------- */
    .swf-badge {{
        display: inline-flex; align-items: center; gap: 6px;
        background: {CARD_BG}; border: 1px solid {BORDER}; color: {TEXT};
        padding: 5px 13px; border-radius: 999px; font-weight: 600; font-size: 0.82em;
        letter-spacing: 0.01em;
    }}
    .swf-pill {{
        display: inline-flex; align-items: center; gap: 6px;
        padding: 4px 12px; border-radius: 999px; font-weight: 700; font-size: 0.78em;
        letter-spacing: 0.03em; text-transform: uppercase; white-space: nowrap;
    }}
    .swf-pill-dot {{ width: 6px; height: 6px; border-radius: 50%; background: currentColor; flex-shrink: 0; }}
    .swf-pill-green  {{ background: {GREEN_SOFT};  color: {GREEN}; }}
    .swf-pill-red    {{ background: {RED_SOFT};    color: {RED}; }}
    .swf-pill-orange {{ background: {ORANGE_SOFT}; color: {ORANGE}; }}
    .swf-pill-blue   {{ background: {BLUE}1F;      color: {BLUE}; }}
    .swf-pill-muted  {{ background: {MUTED_SOFT};  color: {MUTED}; }}
    .swf-pill-accent {{ background: {ACCENT_SOFT}; color: {ACCENT}; }}

    /* ---------- Metric cards (custom_metric) ---------- */
    .swf-metric {{
        background-color: {CARD_BG}; border: 1px solid {BORDER}; border-radius: 10px;
        padding: 13px 16px; margin-bottom: 12px; transition: border-color 0.15s ease;
    }}
    .swf-metric:hover {{ border-color: {BORDER_STRONG}; }}
    .swf-metric-label {{
        font-size: 0.70em; color: {MUTED}; text-transform: uppercase;
        font-weight: 600; letter-spacing: 0.07em; margin-bottom: 5px;
    }}
    .swf-metric-value {{ font-size: 1.28em; font-weight: 700; color: {TEXT}; font-variant-numeric: tabular-nums; }}

    /* ---------- Sidebar (company header + Snowflake + numbered nav) ---------- */
    section[data-testid="stSidebar"] {{
        background-color: {CARD_BG}; border-right: 1px solid {BORDER};
    }}
    section[data-testid="stSidebar"] .block-container {{ padding-top: 2rem; }}
    .swf-sidebar-name {{
        font-family: 'Lora', Georgia, serif; font-size: 1.15em; font-weight: 700;
        color: {TEXT}; line-height: 1.3; margin-bottom: 2px;
    }}
    .swf-sidebar-meta {{ color: {MUTED}; font-size: 0.8em; margin-bottom: 10px; }}
    .swf-sidebar-mcap {{
        color: {MUTED}; font-size: 0.78em; text-transform: uppercase;
        letter-spacing: 0.06em; font-weight: 600; margin-top: 2px;
    }}
    .swf-navlist {{ list-style: none; margin: 18px 0 0 0; padding: 0; }}
    .swf-navlink, .swf-navlink:visited {{
        display: block; padding: 9px 12px; margin-bottom: 2px; border-radius: 8px;
        color: {MUTED} !important; font-size: 0.88em; font-weight: 600; text-decoration: none !important;
        transition: background-color 0.15s ease, color 0.15s ease;
    }}
    .swf-navlink:hover {{ background: {CARD_BG_HOVER}; color: {TEXT} !important; }}
    .swf-navlink.active {{ background: {ACCENT_SOFT}; color: {ACCENT} !important; }}

    /* Cards built with st.container(border=True) — a real box around real
       Streamlit widgets (charts), unlike an HTML <div> opened in one
       st.markdown call and "closed" in another, which Streamlit never
       actually joins into one box. */
    div[data-testid="stVerticalBlockBorderWrapper"] {{
        background-color: {CARD_BG} !important; border: 1px solid {BORDER} !important;
        border-radius: 12px !important;
    }}
    /* Mutual fund search results: a list of clickable fund names that
       replaces the search box (tertiary buttons, styled as list rows). */
    .st-key-mf_results button[kind="tertiary"] {{
        justify-content: flex-start !important; text-align: left; padding: 9px 12px;
        border-radius: 8px; color: {TEXT} !important; min-height: 0;
    }}
    .st-key-mf_results button[kind="tertiary"] > div,
    .st-key-mf_results button[kind="tertiary"] [data-testid="stMarkdownContainer"] {{
        width: 100%; justify-content: flex-start !important; text-align: left;
    }}
    .st-key-mf_results button[kind="tertiary"] p {{ text-align: left; font-size: 0.95em; }}
    .st-key-mf_results button[kind="tertiary"]:hover {{ background: {CARD_BG_HOVER}; color: {ACCENT} !important; }}
    .swf-card-title {{
        font-family: 'Lora', Georgia, serif; font-weight: 600; font-size: 1.05em;
        color: {TEXT}; margin: 2px 0 4px 0;
    }}

    /* ---------- Streamlit native widgets, restyled to match ---------- */
    .stButton>button[kind="primary"], .stButton>button[kind="primaryFormSubmit"] {{
        background-color: {ACCENT}; border: 1px solid {ACCENT}; border-radius: 9px;
        font-weight: 700; color: #1A1A1D; transition: filter 0.15s ease;
    }}
    .stButton>button[kind="primary"]:hover {{ filter: brightness(1.08); border-color: {ACCENT}; }}
    .stButton>button[kind="secondary"] {{
        background-color: {CARD_BG}; border: 1px solid {BORDER}; border-radius: 9px; color: {TEXT};
    }}
    .stTextInput>div>div>input, .stTextArea textarea {{
        background-color: {CARD_BG} !important; border: 1px solid {BORDER} !important;
        border-radius: 9px !important; color: {TEXT} !important;
    }}
    .stTextInput>div>div>input:focus {{ border-color: {ACCENT} !important; box-shadow: 0 0 0 1px {ACCENT} !important; }}
    div[data-baseweb="tab-list"] {{ border-bottom: 1px solid {BORDER}; gap: 4px; }}
    button[data-baseweb="tab"] {{ color: {MUTED}; font-weight: 600; }}
    button[data-baseweb="tab"][aria-selected="true"] {{ color: {TEXT}; }}
    div[data-baseweb="tab-highlight"] {{ background-color: {ACCENT} !important; height: 2px; }}
    .streamlit-expanderHeader {{
        background-color: {CARD_BG}; border: 1px solid {BORDER}; border-radius: 10px; font-weight: 600;
    }}
    div[data-testid="stMetric"] {{
        background-color: {CARD_BG}; border: 1px solid {BORDER}; border-radius: 10px; padding: 12px 16px;
    }}
    hr {{ border: none !important; border-top: 1px solid {BORDER} !important; background: transparent !important; }}
</style>
""", unsafe_allow_html=True)

# ============================================================
# APP STATE & HEADER
# ============================================================
if 'report_data'  not in st.session_state: st.session_state.report_data  = None
if 'app_mode'     not in st.session_state: st.session_state.app_mode     = 'equity'
if 'selected_ipo' not in st.session_state: st.session_state.selected_ipo = None
if 'ipo_detail'   not in st.session_state: st.session_state.ipo_detail   = None

def get_base64_image(image_path):
    try:
        with open(image_path, "rb") as img_file:
            return base64.b64encode(img_file.read()).decode('utf-8')
    except Exception:
        return None

@st.cache_resource(show_spinner=False)
def get_transparent_logo_b64(image_path, tint_hex):
    """Logo.png is black artwork on an opaque white square. The old header
    just CSS-inverted it, which turned the white square into a solid black
    box sitting on the charcoal page — the logo looked pasted on rather
    than part of the title. Here the darkness of each pixel becomes its
    opacity (black -> fully visible, white -> fully transparent, so edges
    stay smooth), the artwork is recoloured to match the title text, and
    the empty margin around it is cropped so it lines up with the title.
    Returns None on any failure so the caller can fall back.
    """
    try:
        import io
        from PIL import Image
        gray = Image.open(image_path).convert("L")
        alpha = gray.point(lambda v: 255 - v)
        tint = tuple(int(tint_hex.lstrip('#')[i:i + 2], 16) for i in (0, 2, 4))
        out = Image.new("RGBA", gray.size, tint + (0,))
        out.putalpha(alpha)
        bbox = alpha.point(lambda v: 255 if v > 24 else 0).getbbox()
        if bbox:
            out = out.crop(bbox)
        out.thumbnail((220, 220))
        buf = io.BytesIO()
        out.save(buf, format="PNG", optimize=True)
        return base64.b64encode(buf.getvalue()).decode('utf-8')
    except Exception:
        return None


logo_b64 = get_transparent_logo_b64("Logo.png", TEXT)
logo_is_transparent = logo_b64 is not None
if not logo_is_transparent:
    logo_b64 = get_base64_image("Logo.png")

if logo_b64:
    # Fallback (Pillow missing / unreadable image) keeps the old invert trick
    # but uses mix-blend-mode so the black box at least drops out visually.
    logo_style = ("height: 52px; vertical-align: middle;" if logo_is_transparent
                  else "height: 48px; filter: invert(1); mix-blend-mode: screen; vertical-align: middle;")
    st.markdown(f'''
    <div class="swf-title-container" style="display: flex; align-items: center; justify-content: center; gap: 16px; padding: 10px 0 20px 0;">
        <img src="data:image/png;base64,{logo_b64}" style="{logo_style}">
        <div class="swf-title" style="letter-spacing: 1.5px;">ATHENAEUM FINANCIAL INTELLIGENCE</div>
    </div>
    ''', unsafe_allow_html=True)
else:
    st.markdown('<div class="swf-title-container"><div class="swf-title">ATHENAEUM FINANCIAL INTELLIGENCE</div></div>', unsafe_allow_html=True)

m1, m2, m4, m3 = st.columns([1, 1, 1, 2])
with m1:
    if st.button("📈  Equity Analysis", use_container_width=True,
                  type="primary" if st.session_state.app_mode == "equity" else "secondary"):
        st.session_state.app_mode    = "equity"
        st.session_state.report_data = None
        st.rerun()
with m2:
    if st.button("🚀  IPO Analysis", use_container_width=True,
                  type="primary" if st.session_state.app_mode == "ipo" else "secondary"):
        st.session_state.app_mode   = "ipo"
        st.session_state.selected_ipo = None
        st.session_state.ipo_detail   = None
        st.rerun()
with m4:
    if st.button("🏦  Mutual Funds", use_container_width=True,
                  type="primary" if st.session_state.app_mode == "mf" else "secondary"):
        st.session_state.app_mode = "mf"
        st.rerun()
st.markdown("---")

# ============================================================
# EQUITY MODE
# ============================================================
stock_input, generate_clicked = "", False
if st.session_state.app_mode == "equity":
    col_input, col_btn = st.columns([4, 1])
    with col_input:
        stock_input = st.text_input("Enter Stock Name or Ticker:", label_visibility="collapsed",
                                     placeholder="Search a company or ticker (e.g. RELIANCE, Tata Motors)...")
    with col_btn:
        generate_clicked = st.button("Analyse", type="primary", use_container_width=True)

if generate_clicked and stock_input.strip() and st.session_state.app_mode == 'equity':
    with st.spinner('Fetching the company\'s data and running the models...'):
        try:
            rt = resolve_name_to_ticker(stock_input)
            metrics = fetch_stock_data(rt, stock_input)

            if metrics is not None and isinstance(metrics, dict):
                final_ticker = metrics.pop('working_ticker', rt)
            else:
                st.error("Error: Could not retrieve valid data for this stock ticker.")
                st.stop()

            # Point-in-time logging of THIS app's own verdict — see
            # data/snapshot_store.py's module docstring for exactly what this
            # does and does not cover. Best-effort: never blocks the page on
            # a storage failure.
            save_snapshot(final_ticker, metrics, metrics.get("predictive"))

            # {section number: text}. Split by heading, not by position —
            # see split_report_sections for why the old positional split put
            # the whole write-up into the Valuation card.
            narrative_sections, ai_source = generate_equity_narrative(metrics, final_ticker)
            st.session_state.report_data = {"metrics": metrics, "narrative": narrative_sections,
                                            "ai_source": ai_source, "ticker": final_ticker}
        except Exception as e:
            st.error(f"Error: {e}")


def _fmt_cr(value, currency="₹"):
    """Rupee amount -> '₹45,000 Cr' / '₹5.10 lakh Cr'. Passes strings through."""
    v = to_float(value)
    if v is None:
        return str(value) if value not in (None, "", "N/A") else "N/A"
    cr = v / 1e7
    if abs(cr) >= 1e5:
        return f"{currency}{cr / 1e5:,.2f} lakh Cr"
    return f"{currency}{cr:,.0f} Cr"


def _fmt_ratio(value, suffix="x"):
    v = to_float(value)
    return f"{v:.2f}{suffix}" if v is not None else "N/A"


def _check_header(label, checks):
    """'Valuation Checks 2/3' counting only checks that could be run; checks
    with no data are shown in the list as '―' but don't count against the
    score (the old header showed e.g. 0/4 when all four simply had no data)."""
    known = [c for c in checks if c[1] is not None]
    if not known:
        return (f'<div class="swf-score-bar">{html_escape(label)} '
                f'<span class="score" style="color:{MUTED};">no data</span></div>')
    return score_bar_header(label, sum(1 for c in known if c[1]), len(known))


def _checklist_card(label, checks):
    st.markdown(f'<div class="swf-card">{_check_header(label, checks)}{narrative_checklist(checks)}</div>',
                unsafe_allow_html=True)


def _section_title(anchor, num, title):
    st.markdown(f'<div id="{anchor}"></div><div class="swf-section-title"><span class="num">{num}</span>'
                f'<span class="title">{title}</span></div>', unsafe_allow_html=True)


def _score_bar_html(label, score, hint):
    """One plain horizontal 0-100 bar for the verdict card."""
    if score is None:
        return (f"<div style='margin:10px 0 2px 0; font-size:0.85em; color:{TEXT};'>{html_escape(label)}"
                f"<span style='float:right; color:{MUTED};'>not available</span></div>"
                f"<div style='font-size:0.72em; color:{MUTED};'>{html_escape(hint)}</div>")
    s = max(0.0, min(100.0, float(score)))
    color = GREEN if s >= 60 else (GOLD if s >= 40 else RED)
    return (f"<div style='margin:10px 0 2px 0; font-size:0.85em; color:{TEXT};'>{html_escape(label)}"
            f"<span style='float:right; font-weight:700;'>{s:.0f}</span></div>"
            f"<div style='height:6px; background:{BORDER}; border-radius:3px; overflow:hidden;'>"
            f"<div style='width:{s:.0f}%; height:100%; background:{color}; border-radius:3px;'></div></div>"
            f"<div style='font-size:0.72em; color:{MUTED}; margin-top:2px;'>{html_escape(hint)}</div>")


if st.session_state.report_data and st.session_state.app_mode == 'equity':
    data = st.session_state.report_data
    m = data['metrics']
    ticker = data['ticker']
    narrative = data.get('narrative') or {}
    ai_source = data.get('ai_source') or ""

    def narrative_card(title, n):
        """AI / built-in write-up for section n — only when there is one."""
        text = narrative.get(n)
        if text:
            card(title, f"<p style='color:{TEXT_BODY}; font-size:0.88em; line-height:1.6em; white-space:pre-wrap;'>"
                        f"{render_ai_markdown(text)}</p>")

    pred = m.get('predictive', {}) or {}
    current_rating = pred.get('verdict', 'OBSERVE')
    currency = m.get('currency', '₹')
    has_fair_value = bool(pred.get('has_fair_value', pred.get('base_value') is not None)) and pred.get('base_value') is not None
    company_name = m.get("name") or ticker
    industry = m.get("industry") if m.get("industry") not in (None, "", "N/A") else None
    sector = m.get("sector") if m.get("sector") not in (None, "", "N/A") else None

    val_checks = m.get('valuation_checks') or valuation_checks(m)
    past_checks = m.get('past_checks') or past_performance_checks(m)
    health_checks = m.get('health_checks') or financial_health_checks(m)
    div_checks = dividend_checks(m)
    fg_checks = m.get('future_growth_checks') or future_growth_checks(m)

    # Snowflake's 5 axes — each a 0-100 weighted score from the same
    # tri-state checklists shown in each section (score_from_checks).
    snowflake_scores = {
        "Value": score_from_checks(val_checks)[0], "Future": score_from_checks(fg_checks)[0],
        "Past": score_from_checks(past_checks)[0], "Health": score_from_checks(health_checks)[0],
        "Dividend": score_from_checks(div_checks)[0],
    }

    # ---------------- Sidebar: company header, Snowflake, numbered nav ----------------
    with st.sidebar:
        mcap_display = _fmt_cr(m.get('market_cap'), currency) if m.get('market_cap') else None
        st.markdown(
            f'<div class="swf-sidebar-name">{html_escape(company_name)}</div>'
            f'<div class="swf-sidebar-meta">{html_escape(ticker)}{" &middot; " + html_escape(industry) if industry else ""}</div>'
            f'<div class="swf-num" style="font-size:1.3em; font-weight:700; color:{TEXT};">'
            f'{currency}{m.get("price", "N/A")}</div>'
            + (f'<div class="swf-sidebar-mcap">Market Cap: {html_escape(mcap_display)}</div>' if mcap_display and mcap_display != "N/A" else '')
            + f'<div style="margin-top:10px;">{verdict_pill(current_rating)}</div>',
            unsafe_allow_html=True,
        )
        try:
            st.plotly_chart(snowflake_chart(snowflake_scores, size="small"),
                             use_container_width=True, config={'displayModeBar': False})
        except Exception:
            pass

        nav_items = [
            ("Overview", "sec-overview"), ("1. Valuation", "sec-1"),
            ("2. Future Growth", "sec-2"), ("3. Past Performance", "sec-3"),
            ("4. Financial Health", "sec-4"), ("5. Dividend", "sec-5"),
            ("6. Management", "sec-6"), ("7. Ownership", "sec-7"),
            ("8. Verdict & Summary", "sec-8"),
        ]
        st.markdown("<ul class='swf-navlist'>" + "".join(
            f'<li><a class="swf-navlink" href="#{anchor}">{html_escape(label)}</a></li>'
            for label, anchor in nav_items) + "</ul>", unsafe_allow_html=True)

    # ---------------- Header ----------------
    st.markdown('<div id="sec-overview"></div>', unsafe_allow_html=True)
    hcol1, hcol2 = st.columns([2.2, 1])
    with hcol1:
        turnaround_badge = f' {status_pill("Turnaround", tone="orange")}' if m.get('is_turnaround') else ''
        price_str = f"{currency}{m['price']}" if m.get('price') is not None else "N/A"
        eyebrow = "Stocks" + (f" / {html_escape(industry)}" if industry else "")
        st.markdown(f'<div class="swf-card"><div style="display:flex; justify-content:space-between; align-items:flex-start;"><div><div class="swf-eyebrow">{eyebrow}</div><div style="font-size:1.4em; font-weight:800; margin-top:2px;">{html_escape(company_name)}</div><div style="color:{MUTED}; font-size:0.9em;">{html_escape(ticker)} Stock Report</div>{f'<div style="margin-top:10px;">{turnaround_badge}</div>' if turnaround_badge else ''}</div><div style="text-align:right;"><div class="swf-num" style="font-size:1.6em; font-weight:800;">{price_str}</div></div></div></div>', unsafe_allow_html=True)

        past_snapshots = get_snapshot_history(ticker, limit=10)
        if len(past_snapshots) > 1:
            with st.expander(f"🕓 Verdict history for {ticker} ({len(past_snapshots)} logged runs)"):
                st.caption("This app's own past verdicts for this stock, logged each time it was analysed.")
                hist_rows = [{"As of (UTC)": s["as_of_utc"], "Verdict": s["verdict"],
                              "Score": s["composite_score"], "Fair value": s["target_price"],
                              "Price then": s["current_price"]}
                             for s in past_snapshots]
                st.dataframe(pd.DataFrame(hist_rows), use_container_width=True, hide_index=True)

        # Trend / volume / Nifty-relative tiles. (The older "price summary
        # cards" showed the same trend and a differently-measured volume
        # ratio — 0.7x next to 1.20x — so only one set is kept.)
        try:
            render_technical_regime_badges(compute_technical_regime_badges(m.get('history'), m.get('price')))
        except Exception:
            pass

        hist_df = m.get('history')
        if hist_df is not None and not hist_df.empty:
            st.plotly_chart(price_history_chart(hist_df, currency), use_container_width=True, config={'displayModeBar': False})
    with hcol2:
        # How the verdict was reached — replaces the second radar chart and
        # the separate Quality/Valuation/Health x/5 badges, which were two
        # more scoring systems on top of the Snowflake.
        comp = pred.get('composite_score')
        bars = (
            _score_bar_html("Business quality", pred.get('fundamental_score'),
                            "Profitability, growth and balance sheet")
            + _score_bar_html("Price vs value", pred.get('intrinsic_score'),
                              "Today's price against the model's fair value" if has_fair_value
                              else "Not enough data for a fair value")
            + _score_bar_html("Price trend", pred.get('technical_score'), "Recent price momentum")
        )
        st.markdown(
            f"<div class='swf-card'><div class='swf-card-title'>Verdict at a glance</div>"
            f"<div style='display:flex; align-items:center; gap:10px; margin:6px 0 4px 0;'>{verdict_pill(current_rating)}"
            + (f"<span style='color:{MUTED}; font-size:0.9em;'>Overall score <b style='color:{TEXT};'>{comp:.0f}</b>/100</span>" if comp is not None else "")
            + f"</div>{bars}</div>",
            unsafe_allow_html=True,
        )
        notes = [w for w in (m.get('data_warnings') or []) if "converted" in w or "US dollars" in w or "skipped" in w]
        _dc = m.get('data_completeness')
        if _dc is not None:
            _dc_pct = round(float(_dc) * 100 if float(_dc) <= 1 else float(_dc), 0)
            notes.append(f"{_dc_pct:.0f}% of the financial data the model uses was available.")
        for n in notes:
            st.caption(n)

    # ---------------- Recent News ----------------
    news_items = m.get('recent_news', [])
    if news_items:
        news_html = "<ul style='padding-left: 20px; margin-bottom: 0;'>" + "".join(
            f"<li style='margin-bottom: 8px;'><a href='{html_escape(item['link'], quote=True)}' target='_blank' "
            f"style='color:{BLUE}; text-decoration:none;'>{html_escape(item['title'])}</a></li>"
            for item in news_items[:5]) + "</ul>"
        card("Recent News", news_html)
    st.markdown("---")

    # ---------------- Company Overview ----------------
    st.markdown('<div class="swf-section-title"><span class="title swf-serif">Company Overview</span></div>', unsafe_allow_html=True)
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        custom_metric("Market Cap", _fmt_cr(m.get('market_cap'), currency) if m.get('market_cap') else "N/A")
        custom_metric("P/E Ratio", _fmt_ratio(m.get('pe_ratio')))
    with c2:
        custom_metric("P/BV Ratio", _fmt_ratio(m.get('pb_ratio')))
        custom_metric("ROE", f"{m.get('roe', 'N/A')}")
    with c3:
        ev = m.get('ev_ebitda')
        custom_metric("EV/EBITDA", _fmt_ratio(ev) if to_float(ev) is not None else str(ev or "N/A"))
        custom_metric("Profit Growth (YoY)", f"{m.get('pat_yoy', 'N/A')}")
    with c4:
        custom_metric("Debt-to-Equity", f"{m.get('debt_to_equity', 'N/A')}")
        custom_metric("EBITDA Margin", f"{m.get('ebitda_margin', 'N/A')}")

    render_52week_range(m.get('price'), to_float(m.get('fifty_two_low')), to_float(m.get('fifty_two_high')), currency)

    summary = m.get('business_summary')
    if summary and str(summary).strip() not in ("", "None", "N/A"):
        sub = " | ".join(x for x in [f"Sector: {html_escape(sector)}" if sector else "",
                                      f"Industry: {html_escape(industry)}" if industry else ""] if x)
        card("About the Company", f"<p style='color:{TEXT_BODY}; font-size:0.9em; line-height:1.5em;'>{html_escape(str(summary))}</p>"
                                  + (f"<div class='swf-sub'>{sub}</div>" if sub else ""))
    st.markdown("---")

    # ---------------- 1. Valuation ----------------
    _section_title("sec-1", 1, "Valuation")
    _checklist_card("Valuation Checks", val_checks)
    if has_fair_value and m.get('price'):
        st.markdown("##### Fair Value Estimate")
        try:
            fv_fig = fair_value_bar_chart(m['price'], pred['base_value'], currency)
            if fv_fig is not None:
                st.plotly_chart(fv_fig, use_container_width=True, config={'displayModeBar': False})
            diff_pct = round((m['price'] - pred['base_value']) / pred['base_value'] * 100, 1)
            n_models = pred.get('n_valuation_models') or 0
            how = f"an average of {n_models} valuation methods" if n_models >= 2 else "one valuation method"
            st.caption(f"Today's price is about {abs(diff_pct)}% {'above' if diff_pct > 0 else 'below'} the model's "
                       f"fair value of {currency}{pred['base_value']:,.2f} — {how}, assuming about "
                       f"{pred.get('growth_used', 'N/A')}% yearly growth.")
        except Exception:
            pass
        bear, base, bull = (to_float(pred.get(k)) for k in ('bear_value', 'base_value', 'bull_value'))
        if bear and bull and base and abs(bull - bear) > 0.01 * base:
            try:
                render_scenario_matrix(bear, base, bull, m.get('price'), currency)
            except Exception:
                pass
    else:
        st.info("There isn't enough financial data to estimate a fair value for this company, so the verdict "
                "doesn't rely on one (and can't go above OBSERVE).")
    render_analyst_consensus(m.get('target_mean_price'), m.get('price'), m.get('recommendation_mean'), currency)
    narrative_card("Valuation — Write-up", 1)

    # Wrapped in an expander (closed by default) so the extra fetches these need
    # (5-year price history, sector peer snapshot) only run if the user opens it.
    with st.expander("📊 Advanced Analytics — Valuation Bands · Seasonality · Peer Comparison", expanded=False):
        adv_tab1, adv_tab2, adv_tab3 = st.tabs(["Historical Valuation Bands", "Seasonality Heatmap", "Peer Comparison"])
        with adv_tab1:
            try:
                ext_hist = fetch_extended_price_history(ticker)
                render_valuation_bands_chart(ext_hist, m.get('price'), m.get('pe_ratio'), m.get('pb_ratio'), currency)
            except Exception: st.caption("Valuation band chart unavailable.")
        with adv_tab2:
            try:
                ext_hist = fetch_extended_price_history(ticker)
                render_seasonality_heatmap(ext_hist)
            except Exception: st.caption("Seasonality heatmap unavailable.")
        with adv_tab3:
            roe_val = to_float(m.get('roe'))
            try:
                peer_data = fetch_peer_comparison_data(m.get('sector_profile'), exclude_ticker=ticker)
                render_peer_scatter_chart(peer_data, company_name, roe_val, m.get('pe_ratio'), m.get('market_cap'))
            except Exception: st.caption("Peer comparison unavailable.")
    st.markdown("---")

    # ---------------- 2. Future Growth ----------------
    _section_title("sec-2", 2, "Future Growth &amp; Outlook")
    _checklist_card("Future Growth Checks", fg_checks)
    if pred.get('wacc_pct') is not None or pred.get('roic_pct') is not None:
        cc1, cc2, cc3 = st.columns(3)
        with cc1:
            custom_metric("Return on Capital (ROIC)", f"{pred['roic_pct']}%" if pred.get('roic_pct') is not None else "N/A")
        with cc2:
            custom_metric("Cost of Capital (WACC)", f"{pred['wacc_pct']}%" if pred.get('wacc_pct') is not None else "N/A")
        with cc3:
            ep = pred.get('economic_profit_pct')
            custom_metric("Value Created (ROIC − WACC)", f"{'+' if ep is not None and ep >= 0 else ''}{ep} pp" if ep is not None else "N/A")
        st.caption("What the business earns on the money invested in it, against what that money costs. "
                   "Above zero means it is creating value for shareholders.")
    narrative_card("Future Growth — Write-up", 2)
    st.markdown("---")

    # ---------------- 3. Past Performance ----------------
    _section_title("sec-3", 3, "Past Performance")
    _checklist_card("Past Performance Checks", past_checks)
    pp1, pp2 = st.columns(2)
    with pp1: custom_metric("Operating Margin", f"{m.get('operating_margin')}%" if m.get('operating_margin') is not None else "N/A")
    with pp2: custom_metric("Revenue Growth (per year)", f"{m.get('revenue_cagr')}%" if m.get('revenue_cagr') is not None else "N/A")
    if m.get('pnl_df') is not None and not m['pnl_df'].empty:
        st.markdown(f"##### Profit & Loss ({currency} Cr)")
        st.dataframe(m['pnl_df'], use_container_width=True, hide_index=True)
    narrative_card("Past Performance — Write-up", 3)
    st.markdown("---")

    # ---------------- 4. Financial Health ----------------
    _section_title("sec-4", 4, "Financial Health")
    _checklist_card("Financial Health Checks", health_checks)
    if m.get('is_financial_sector'):
        st.caption("For banks and lenders, capital adequacy and bad-loan (NPA) figures aren't available from this "
                   "data source, so they aren't shown or estimated.")
    _bs, _cf = m.get('bs_df'), m.get('cf_df')
    if (_bs is not None and not _bs.empty) or (_cf is not None and not _cf.empty):
        tab_bs, tab_cf = st.tabs([f"Balance Sheet ({currency} Cr)", f"Cash Flows ({currency} Cr)"])
        with tab_bs:
            if _bs is not None and not _bs.empty: st.dataframe(_bs, use_container_width=True, hide_index=True)
            else: st.caption("Balance sheet not available.")
        with tab_cf:
            if _cf is not None and not _cf.empty: st.dataframe(_cf, use_container_width=True, hide_index=True)
            else: st.caption("Cash flow statement not available.")
    narrative_card("Financial Health — Write-up", 4)
    st.markdown("---")

    # ---------------- 5. Dividend ----------------
    _section_title("sec-5", 5, "Dividend")
    _checklist_card("Dividend Checks", div_checks)
    narrative_card("Dividend — Write-up", 5)
    st.markdown("---")

    # ---------------- 6. Management ----------------
    _section_title("sec-6", 6, "Management &amp; Leadership")
    if m.get('company_officers'):
        st.dataframe(pd.DataFrame([{"Name": o.get('name', 'N/A'), "Position": o.get('title', 'N/A')} for o in m['company_officers']]),
                     use_container_width=True, hide_index=True)
    elif not narrative.get(6):
        st.caption("Management details aren't available from the data source for this company.")
    narrative_card("Management — Write-up", 6)
    st.markdown("---")

    # ---------------- 7. Ownership ----------------
    _section_title("sec-7", 7, "Ownership Structure")
    shareholding = m.get('shareholding') or {}
    if shareholding and "Data Unavailable" not in shareholding:
        st.plotly_chart(ownership_donut(shareholding), use_container_width=True, config={'displayModeBar': False})
        st.caption("‘Promoters’ here is the data source's insider-holding figure — close to, but not the same as, "
                   "the official promoter-group disclosure (it doesn't show pledged shares).")
    else:
        st.caption("Shareholding data isn't available from the data source for this company.")
    _mf, _cal = m.get('mutual_funds'), m.get('calendar')
    if (_mf is not None and not getattr(_mf, "empty", True)) or (_cal is not None and not getattr(_cal, "empty", True)):
        render_corporate_events_and_mfs(_cal, _mf)
    narrative_card("Ownership — Write-up", 7)
    st.markdown("---")

    # ---------------- 8. Verdict ----------------
    _section_title("sec-8", 8, "Verdict &amp; Summary")
    comp = pred.get('composite_score')
    st.markdown(f"<div style='font-size:1.05em; margin-bottom:12px; display:flex; align-items:center; gap:10px;'>"
                f"<b>Verdict:</b> {verdict_pill(current_rating)}"
                + (f"<span style='color:{MUTED}; font-size:0.85em;'>overall score {comp:.0f}/100</span>" if comp is not None else "")
                + "</div>", unsafe_allow_html=True)

    target = to_float(pred.get('target_price')) if has_fair_value else None
    if current_rating in ["BUY", "STRONG BUY"] and target:
        rr_ratio, _entry_mid = compute_risk_reward(pred.get('entry_low'), pred.get('entry_high'), target, pred.get('stop_loss'))
        rr_line = ""
        if rr_ratio is not None:
            rr_color = GREEN if rr_ratio >= 2 else (GOLD if rr_ratio >= 1 else RED)
            rr_line = f"<br><b>Risk / Reward:</b> <span style='color:{rr_color}; font-weight:800;'>1 : {rr_ratio:.2f}</span>"
        st.markdown(f"<div style='font-size:0.95em; line-height:1.8em; margin-bottom:15px;'><b>Suggested entry:</b> {pred.get('entry_range')}"
                    f"<br><b>Fair value (target):</b> {currency}{target:,.2f}<br><b>Stop loss:</b> {currency}{pred.get('stop_loss')}"
                    f"<br><b>Time frame:</b> {pred.get('time_horizon')}{rr_line}</div>", unsafe_allow_html=True)
    elif target:
        st.markdown(f"<div style='font-size:0.95em; margin-bottom:15px;'><b>Model fair value:</b> {currency}{target:,.2f}</div>",
                    unsafe_allow_html=True)

    if current_rating in ["DON'T BUY", "OBSERVE"]:
        alt = m.get('best_alternative')
        scan_summary = m.get('alternative_scan_summary')
        if alt:
            upside_line = (f"<div>Upside to fair value: <span style='color:{GREEN};font-weight:700;'>+{alt['upside_pct']}%</span></div>"
                           if alt.get('upside_pct') is not None else "")
            st.markdown(
                f"""
                <div style="background-color: {BLUE}1F; border: 1px solid {BLUE}; border-radius: 12px; padding: 15px; margin-bottom: 20px;">
                    <div style="color: {BLUE}; font-weight: 700; font-size: 1.05em; margin-bottom: 5px;">💡 A peer worth a look</div>
                    <div style="font-size: 0.9em; color: {TEXT}; margin-bottom: 8px;">
                        Run through the same analysis, this sector peer currently comes back {verdict_pill(alt.get('verdict'))}:
                    </div>
                    <div style="display: flex; gap: 20px; font-weight: 600; flex-wrap: wrap; align-items: center;">
                        <div>Stock: <span style="color: {GOLD};">{html_escape(str(alt['name']))} ({html_escape(str(alt['ticker']))})</span></div>
                        <div>Price: {currency}{alt['price']}</div>
                        <div>P/E: {f"{alt['pe']}x" if alt['pe'] != "N/A" else "N/A"}</div>
                        <div>Score: <span style="color:{GREEN};">{alt.get('composite_score')}/100</span></div>
                        {upside_line}
                    </div>
                    <div style="font-size: 0.78em; color: {MUTED}; margin-top: 8px;">
                        Search it directly to see its full report before acting — prices and data move.
                    </div>
                </div>
                """, unsafe_allow_html=True
            )
        elif scan_summary:
            st.caption(f"🔎 {scan_summary}")

    # Strengths / weaknesses: the strongest signals across all sections,
    # once each (the old lists repeated every check from every section).
    all_checks = val_checks + fg_checks + past_checks + health_checks + div_checks
    seen_labels = set()
    pros, cons = [], []
    for label, status, desc in all_checks:
        if status is None or label in seen_labels:
            continue
        seen_labels.add(label)
        (pros if status else cons).append((label, desc))

    def _pc_list(items, empty):
        if not items:
            return f"<div class='swf-sub'>{empty}</div>"
        return ("<ul style='padding-left: 20px; margin-bottom: 0; font-size: 0.9em;'>" + "".join(
            f"<li style='margin-bottom: 8px; color: {TEXT};'><b>{html_escape(str(label))}</b><br>"
            f"<span style='color: {MUTED}; font-size: 0.85em;'>{html_escape(str(desc))}</span></li>"
            for label, desc in items[:5]) + "</ul>")

    pc1, pc2 = st.columns(2)
    with pc1: card("✅ What's going well", _pc_list(pros, "Nothing stood out from the data available."))
    with pc2: card("⚠️ What to watch", _pc_list(cons, "No checks failed on the data available."))

    narrative_card("Summary", 8)
    if ai_source == "fallback_no_key":
        st.caption("The AI write-up is switched off, so these summaries come from the app's built-in template. "
                   "Add GEMINI_API_KEY to the app's secrets on Streamlit Cloud to turn it on.")
    elif ai_source.startswith("fallback_error"):
        why = ai_source.split(":", 1)[1] if ":" in ai_source else "unknown error"
        st.caption(f"The AI write-up didn't work this time ({html_escape(why)}), so the app's built-in summary is shown.")
    st.caption("This report is a model-based screen of public data, not financial advice.")


# ============================================================
# IPO MODE (Unchanged)
# ============================================================
if st.session_state.app_mode == "ipo":
    st.info("🚀 **IPO Analysis Mode** — Live Indian IPOs from public aggregators. Current issues can receive a BUY/ABSTAIN screen.")
    if st.session_state.selected_ipo and st.session_state.ipo_detail:
        _render_ipo_detail_view()
    else:
        with st.spinner("Fetching live IPO lists..."):
            cats = fetch_ipo_list_categorized()
        _total_ipos = len(cats.get('current') or []) + len(cats.get('closed') or []) + len(cats.get('upcoming') or [])
        if _total_ipos < 5:
            _health = cats.get('source_health') or {}
            _dead = [k for k, v in _health.items() if v == 0]
            if _dead:
                st.caption(f"⚠️ Fewer IPOs than usual came back — these sources returned nothing this fetch: {', '.join(_dead)}. This can be a temporary block or rate limit; it should recover within 15 minutes, or try again.")
        tab_cur, tab_closed, tab_up = st.tabs([
            f"Current ({len(cats.get('current') or [])})",
            f"Closed ({len(cats.get('closed') or [])})",
            f"Upcoming ({len(cats.get('upcoming') or [])})",
        ])
        with tab_cur: _render_ipo_list_rows(cats.get("current") or [], "current")
        with tab_closed: _render_ipo_list_rows(cats.get("closed") or [], "closed")
        with tab_up: _render_ipo_list_rows(cats.get("upcoming") or [], "upcoming")

# ============================================================
# MUTUAL FUND MODE
# ============================================================
if st.session_state.app_mode == "mf":
    render_mf_mode()
