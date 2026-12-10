"""Mutual fund report model: everything is computed from daily NAV history
(the fund's, its category peers', and the Nifty 50's), so it works for any
fund AMFI lists without paid data.

What it can't see, and says so in the report: the fund's expense ratio,
size (AUM), holdings and fund-manager changes. Past returns don't promise
future ones; the verdict is a screen on the track record, not advice.

All functions are pure (pandas in, plain dicts out) so they're unit-tested
without the network.

Checklists use the same (label, True/False/None, detail) shape as the stock
report: None means "applies, but there isn't enough history to judge";
checks that don't apply to a fund (e.g. the Nifty 50 comparison for a debt
fund) are left out rather than marked None, so they don't drag its score.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from athenaeum.config import MF_INFLATION_PCT, MF_RISK_FREE_PCT
from athenaeum.data.mutual_funds import normalize_category, classify_plan, classify_option
from athenaeum.models.fundamentals import score_from_checks

# What counts as a good long-run yearly return, by kind of fund. Opinionated
# but stated in the report text so the reader can disagree with it.
GOOD_RETURN = {"equity": 12.0, "hybrid": 10.0, "debt": 7.0}
# Share of 1-year holding periods (over the last 5 years) that should have
# made money for the fund to count as steady.
POSITIVE_SHARE_BAR = {"equity": 75.0, "hybrid": 85.0, "debt": 97.0}
CLASS_LABEL = {"equity": "an equity", "hybrid": "a hybrid", "debt": "a debt"}

AXES = ["Returns", "Peers", "Consistency", "Safety", "Cost"]
AXIS_WEIGHTS = {"Returns": 0.20, "Peers": 0.30, "Consistency": 0.20, "Safety": 0.20, "Cost": 0.10}
MIN_PEERS = 3


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def is_equity_category(category: str) -> bool:
    c = normalize_category(category)
    if any(k in c for k in ("hybrid", "balanced", "arbitrage", "debt", "income")):
        return False
    return "equity" in c or "elss" in c


def asset_class(category: str, vol3: float | None = None) -> str:
    """'equity' | 'hybrid' | 'debt'. From the SEBI category where it's
    clear; for index funds, ETFs, fund-of-funds, solution-oriented and
    children's funds (which can hold anything) from how bumpy the NAV is.
    Arbitrage funds are filed under Hybrid but behave like debt, so a
    hybrid/other fund that barely moves is treated as debt."""
    c = normalize_category(category)
    if any(k in c for k in ("hybrid", "balanced", "arbitrage", "equity savings", "asset allocation")):
        cls = "hybrid"
    elif any(k in c for k in ("debt", "income", "liquid", "gilt", "money market", "overnight",
                                "bond", "duration", "credit risk", "floater", "fixed maturity")):
        cls = "debt"
    elif "equity" in c or "elss" in c:
        cls = "equity"
    else:
        cls = None
    if vol3 is not None:
        if cls in ("hybrid", None) and vol3 < 3.0:
            return "debt"
        if cls is None:
            return "equity" if vol3 >= 10.0 else ("hybrid" if vol3 >= 3.5 else "debt")
    return cls or "hybrid"


# ---------------------------------------------------------------------------
# Return / risk maths on a NAV series (DatetimeIndex, oldest first)
# ---------------------------------------------------------------------------

def _value_on_or_before(s: pd.Series, when):
    i = s.index.searchsorted(pd.Timestamp(when), side="right") - 1
    return (s.index[i], float(s.iloc[i])) if i >= 0 else (None, None)


def _value_on_or_after(s: pd.Series, when):
    i = s.index.searchsorted(pd.Timestamp(when), side="left")
    return (s.index[i], float(s.iloc[i])) if i < len(s) else (None, None)


def age_years(s: pd.Series) -> float:
    if s is None or len(s) < 2:
        return 0.0
    return (s.index[-1] - s.index[0]).days / 365.25


def trailing_return(s: pd.Series, years: float) -> float | None:
    """Yearly growth rate (%) over the last `years` (simple % change when
    under a year). None if the fund isn't that old (a week's slack allowed)."""
    if s is None or len(s) < 2:
        return None
    end = s.index[-1]
    start_target = end - pd.Timedelta(days=round(365.25 * years))
    if s.index[0] > start_target + pd.Timedelta(days=7):
        return None
    _, start_val = _value_on_or_before(s, start_target)
    if start_val is None:
        start_val = float(s.iloc[0])
    end_val = float(s.iloc[-1])
    if start_val <= 0:
        return None
    growth = end_val / start_val
    return (growth ** (1 / years) - 1) * 100 if years >= 1 else (growth - 1) * 100


def since_launch_return(s: pd.Series) -> float | None:
    a = age_years(s)
    if a <= 0:
        return None
    growth = float(s.iloc[-1]) / float(s.iloc[0])
    return (growth ** (1 / a) - 1) * 100 if a >= 1 else (growth - 1) * 100


def xirr(cashflows) -> float | None:
    """Yearly rate (%) that makes the cash flows net to zero. Bisection:
    slow-ish but can't diverge, and SIP cash flows are short."""
    if len(cashflows) < 2:
        return None
    t0 = cashflows[0][0]
    times = [(d - t0).days / 365.25 for d, _ in cashflows]
    amts = [a for _, a in cashflows]

    def npv(r):
        return sum(a / (1 + r) ** t for a, t in zip(amts, times))

    lo, hi = -0.99, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    mid = lo
    for _ in range(200):
        mid = (lo + hi) / 2
        f = npv(mid)
        if abs(f) < 1e-7:
            break
        if f_lo * f < 0:
            hi, f_hi = mid, f
        else:
            lo, f_lo = mid, f
    return mid * 100


def sip_result(s: pd.Series, years: int, monthly: float = 10000.0) -> dict | None:
    """A monthly SIP over the last `years`, bought at the first NAV on or
    after each monthly date. None if the fund isn't old enough."""
    if s is None or len(s) < 2:
        return None
    end = s.index[-1]
    start = end - pd.DateOffset(years=years)
    if s.index[0] > start + pd.Timedelta(days=7):
        return None
    units, flows = 0.0, []
    for k in range(years * 12):
        d, nav = _value_on_or_after(s, start + pd.DateOffset(months=k))
        if d is None or d > end:
            break
        units += monthly / nav
        flows.append((d, -monthly))
    if not flows:
        return None
    value = units * float(s.iloc[-1])
    rate = xirr(flows + [(end, value)])
    return {"years": years, "monthly": monthly, "invested": monthly * len(flows),
            "value": value, "rate": rate}


def _window(s: pd.Series, years: float | None) -> pd.Series:
    if years is None or s is None or s.empty:
        return s
    return s[s.index >= s.index[-1] - pd.Timedelta(days=round(365.25 * years))]


def annual_volatility(s: pd.Series, years: float = 3) -> float | None:
    """How bumpy the NAV has been: yearly standard deviation (%) of daily moves."""
    w = _window(s, years)
    if w is None or len(w) < 60:
        return None
    r = np.log(w.astype(float)).diff().dropna()
    return float(r.std() * math.sqrt(252) * 100)


def max_drawdown(s: pd.Series, years: float | None = None) -> dict | None:
    """Worst fall from a previous high (%), when it happened and whether /
    how fast the NAV got back to that high."""
    w = _window(s, years)
    if w is None or len(w) < 20:
        return None
    peak = w.cummax()
    dd = w / peak - 1
    trough = dd.idxmin()
    depth = float(dd.min() * 100)
    peak_date = w.loc[:trough].idxmax()
    peak_val = float(w.loc[peak_date])
    after = w.loc[trough:]
    rec = after[after >= peak_val]
    rec_date = rec.index[0] if len(rec) and depth < 0 else (trough if depth == 0 else None)
    return {
        "depth": depth, "peak_date": peak_date, "trough_date": trough,
        "recovery_date": rec_date, "recovered": rec_date is not None,
        "days_to_recover": (rec_date - trough).days if rec_date is not None else None,
        "days_since_trough": (w.index[-1] - trough).days,
    }


def rolling_returns(s: pd.Series, window_years: int = 1, lookback_years: int = 5) -> pd.Series:
    """Return (% a year) for every `window_years` holding period ending at a
    month-end within the last `lookback_years`. Index is the month."""
    if s is None or len(s) < 30:
        return pd.Series(dtype=float)
    month_ends = s.groupby(s.index.to_period("M")).tail(1)
    end = s.index[-1]
    first_allowed = end - pd.DateOffset(years=lookback_years)
    win = pd.DateOffset(years=window_years)
    out = {}
    for d, v_end in month_ends.items():
        if d < first_allowed or d - win < s.index[0] - pd.Timedelta(days=7):
            continue
        _, v_start = _value_on_or_before(s, d - win)
        if not v_start:
            continue
        out[d.to_period("M")] = ((float(v_end) / v_start) ** (1 / window_years) - 1) * 100
    return pd.Series(out, dtype=float)


def share_positive(roll: pd.Series) -> float | None:
    return float((roll > 0).mean() * 100) if roll is not None and len(roll) >= 6 else None


def share_above(roll: pd.Series, bar: float) -> float | None:
    return float((roll >= bar).mean() * 100) if roll is not None and len(roll) >= 6 else None


def beat_share(fund_roll: pd.Series, bench_roll: pd.Series) -> float | None:
    """% of the same holding periods in which the fund did better than the benchmark."""
    if fund_roll is None or bench_roll is None or fund_roll.empty or bench_roll.empty:
        return None
    common = fund_roll.index.intersection(bench_roll.index)
    if len(common) < 6:
        return None
    return float((fund_roll[common] > bench_roll[common]).mean() * 100)


def return_per_risk(ret: float | None, vol: float | None, rf: float = MF_RISK_FREE_PCT) -> float | None:
    """Extra return over a safe ~6.5% for each unit of bumpiness (a Sharpe
    ratio; named in plain words in the report)."""
    if ret is None or not vol or vol <= 0:
        return None
    return (ret - rf) / vol


def series_stats(s: pd.Series) -> dict:
    vol3 = annual_volatility(s, 3)
    r3 = trailing_return(s, 3)
    mdd3 = max_drawdown(s, 3)
    return {
        "age": age_years(s),
        "r1": trailing_return(s, 1), "r3": r3, "r5": trailing_return(s, 5),
        "r10": trailing_return(s, 10), "since_launch": since_launch_return(s),
        "vol3": vol3, "mdd3": mdd3["depth"] if mdd3 else None,
        "rpr3": return_per_risk(r3, vol3),
    }


def calendar_year_returns(s: pd.Series, n_years: int = 6) -> dict:
    """{'2024': 18.2, ..., '2026 (so far)': 9.1} — each year's return from
    the last NAV of the previous year. Skips years the fund didn't exist for
    the whole of."""
    if s is None or len(s) < 30:
        return {}
    year_end = s.groupby(s.index.year).tail(1)
    out = {}
    years = sorted(set(s.index.year))
    for y in years[-n_years:]:
        prev = year_end[year_end.index.year == y - 1]
        cur = year_end[year_end.index.year == y]
        if prev.empty or cur.empty:
            continue
        unfinished = y == s.index[-1].year and s.index[-1] < pd.Timestamp(y, 12, 24)
        label = f"{y} (so far)" if unfinished else str(y)
        out[label] = (float(cur.iloc[0]) / float(prev.iloc[0]) - 1) * 100
    return out


def peer_position(value: float | None, peer_values, higher_is_better: bool = True) -> dict | None:
    """Where the fund sits among its peers: how many it beat, rank, median."""
    vals = [v for v in peer_values if v is not None]
    if value is None or len(vals) < MIN_PEERS:
        return None
    better = (lambda a, b: a > b) if higher_is_better else (lambda a, b: a < b)
    beaten = sum(1 for v in vals if better(value, v))
    ahead = sum(1 for v in vals if better(v, value))
    return {"beaten": beaten, "n": len(vals), "rank": ahead + 1, "out_of": len(vals) + 1,
            "pct_beaten": beaten / len(vals) * 100, "median": float(np.median(vals))}


# ---------------------------------------------------------------------------
# Checklists
# ---------------------------------------------------------------------------

def inr(amount: float) -> str:
    """₹ with Indian digit grouping: 1298753 -> '₹12,98,753'."""
    if amount is None:
        return "n/a"
    neg, n = amount < 0, int(round(abs(amount)))
    s = str(n)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return ("-₹" if neg else "₹") + s


def _pct(v, signed=False):
    return "n/a" if v is None else (f"{v:+.1f}%" if signed else f"{v:.1f}%")


def _years_text(y):
    return f"{y:.1f} years" if y < 10 else f"{y:.0f} years"


def returns_checks(st_: dict, cls: str, sip: dict | None) -> list:
    good = GOOD_RETURN[cls]
    kind = CLASS_LABEL[cls]
    checks = []
    r3, r5 = st_.get("r3"), st_.get("r5")
    if r3 is not None:
        checks.append(("Beat inflation over 3 years", r3 > MF_INFLATION_PCT,
                       f"Grew {_pct(r3)} a year, against roughly {MF_INFLATION_PCT:.0f}% inflation."))
    else:
        checks.append(("Beat inflation over 3 years", None, "Fund is less than 3 years old."))
    if r5 is not None:
        checks.append((f"Good 5-year growth (over {good:.0f}% a year)", r5 >= good,
                       f"Grew {_pct(r5)} a year over 5 years. We count {good:.0f}% a year as good for {kind} fund."))
    else:
        checks.append((f"Good 5-year growth (over {good:.0f}% a year)", None, "Fund is less than 5 years old."))
    if sip and sip.get("rate") is not None:
        checks.append((f"SIP investors did well ({sip['years']}-year SIP)", sip["rate"] >= good,
                       f"{inr(sip['monthly'])} a month for {sip['years']} years grew at {_pct(sip['rate'])} a year "
                       f"({inr(sip['invested'])} put in, worth {inr(sip['value'])} now)."))
    else:
        checks.append(("SIP investors did well", None, "Not enough history to test a 3-year SIP."))
    sl = st_.get("since_launch")
    if st_.get("age", 0) >= 3 and sl is not None:
        checks.append((f"Strong since launch (over {good:.0f}% a year)", sl >= good,
                       f"Grew {_pct(sl)} a year over its {_years_text(st_['age'])}."))
    return checks


def peer_checks(pos: dict, st_: dict, nifty: dict | None, equity: bool, n_peers: int) -> list:
    checks = []
    for key, label in (("r1", "1 year"), ("r3", "3 years"), ("r5", "5 years")):
        p = pos.get(key)
        title = f"Top half of similar funds over {label}"
        if p:
            checks.append((title, p["pct_beaten"] >= 50,
                           f"Did better than {p['beaten']} of {p['n']} similar funds (rank {p['rank']} of {p['out_of']}); "
                           f"the typical fund made {_pct(p['median'])}{' a year' if key != 'r1' else ''}, this one {_pct(st_.get(key))}."))
        elif n_peers < MIN_PEERS:
            checks.append((title, None, "Not enough similar funds with this much history to compare."))
        else:
            checks.append((title, None, f"Fund doesn't have {label} of history yet."))
    p3 = pos.get("r3")
    if p3:
        checks.append(("Top quarter over 3 years", p3["pct_beaten"] >= 75,
                       f"Beat {p3['pct_beaten']:.0f}% of similar funds over 3 years."))
    if equity and nifty is not None:
        r3, n3 = st_.get("r3"), nifty.get("r3")
        if r3 is not None and n3 is not None:
            checks.append(("Beat the Nifty 50 over 3 years", r3 > n3,
                           f"{_pct(r3)} a year vs {_pct(n3)} for the Nifty 50 (index price only, without dividends)."))
        else:
            checks.append(("Beat the Nifty 50 over 3 years", None, "Not enough history to compare with the Nifty 50."))
    return checks


def consistency_checks(st_: dict, cls: str, roll1: pd.Series, roll3: pd.Series,
                       nifty_roll1: pd.Series | None, equity: bool) -> list:
    checks = []
    bar = POSITIVE_SHARE_BAR[cls]
    pos_share = share_positive(roll1)
    title = f"Made money in most 1-year periods (at least {bar:.0f}%)"
    if pos_share is not None:
        checks.append((title, pos_share >= bar,
                       f"Someone who held for any 1 year in the last 5 years made money {pos_share:.0f}% of the time."))
    else:
        checks.append((title, None, "Needs at least about 18 months of history."))
    good = GOOD_RETURN[cls]
    good_share = share_above(roll3, good)
    title = f"Reliable 3-year results (over {good:.0f}% a year most of the time)"
    if good_share is not None:
        checks.append((title, good_share >= 60,
                       f"{good_share:.0f}% of 3-year holding periods returned {good:.0f}% a year or more."))
    else:
        checks.append((title, None, "Needs at least about 3.5 years of history."))
    if equity and nifty_roll1 is not None:
        b = beat_share(roll1, nifty_roll1)
        if b is not None:
            checks.append(("Beat the Nifty 50 in most 1-year periods", b > 50,
                           f"Did better than the Nifty 50 in {b:.0f}% of 1-year periods over the last 5 years."))
        else:
            checks.append(("Beat the Nifty 50 in most 1-year periods", None, "Not enough overlapping history."))
    age = st_.get("age", 0)
    checks.append(("Long track record (5+ years)", age >= 5, f"NAV history goes back {_years_text(age)}."))
    return checks


def safety_checks(st_: dict, pos: dict, mdd_all: dict | None) -> list:
    checks = []
    p = pos.get("vol3")
    if p:
        checks.append(("Less bumpy than similar funds", st_["vol3"] <= p["median"],
                       f"Its value swung about {st_['vol3']:.1f}% a year, vs {p['median']:.1f}% for the typical similar fund."))
    else:
        checks.append(("Less bumpy than similar funds", None, "Not enough comparable history."))
    p = pos.get("mdd3")
    if p:
        checks.append(("Smaller falls than similar funds (last 3 years)", st_["mdd3"] >= p["median"],
                       f"Its worst fall was {st_['mdd3']:.1f}%, vs {p['median']:.1f}% for the typical similar fund."))
    else:
        checks.append(("Smaller falls than similar funds (last 3 years)", None, "Not enough comparable history."))
    if mdd_all:
        depth = mdd_all["depth"]
        if depth > -1.0:
            checks.append(("Bounced back from its worst fall", True, "Has never fallen more than 1% from a previous high."))
        elif mdd_all["recovered"]:
            months = mdd_all["days_to_recover"] / 30.4
            checks.append(("Bounced back from its worst fall", months <= 24,
                           f"Worst fall ever was {depth:.1f}% (from {mdd_all['peak_date']:%b %Y}); it took "
                           f"{months:.0f} months to get back to its old high."))
        else:
            checks.append(("Bounced back from its worst fall", False,
                           f"Still below the high it reached before its {depth:.1f}% fall in {mdd_all['trough_date']:%b %Y}."))
    p = pos.get("rpr3")
    if p:
        checks.append(("Good return for the risk taken", st_["rpr3"] >= p["median"],
                       f"Earned more per unit of ups-and-downs than {p['beaten']} of {p['n']} similar funds "
                       f"(over 3 years, after a safe {MF_RISK_FREE_PCT:.1f}% return)."))
    else:
        checks.append(("Good return for the risk taken", None, "Not enough comparable history."))
    return checks


SMALL_FUND_CR = 500          # below this a fund is more likely to be merged or wound up
TOP_CREDIT_SHARE = 80        # % of a debt fund's bonds+cash that should be top-rated


def details_safety_checks(details: dict | None, cls: str) -> list:
    """Extra Safety checks from the fund's own disclosures (Tickertape):
    fund size for every fund, and bond credit quality for debt funds."""
    if not details:
        return []
    checks = []
    size = details.get("fund_size_cr")
    if size is not None:
        checks.append((f"Not a very small fund (₹{SMALL_FUND_CR} Cr or more)", size >= SMALL_FUND_CR,
                       f"Manages {inr(size)} Cr. Very small funds are more likely to be merged or closed."))
    credit = details.get("credit")
    if cls == "debt" and credit:
        top, low = credit["top"], credit["low"]
        checks.append(("Mostly top-rated bonds", top >= TOP_CREDIT_SHARE,
                       f"{top:.0f}% is in AAA-rated bonds, government securities or cash; "
                       f"{low:.0f}% is in lower-rated (A or below, or unrated) bonds."))
    return checks


def fee_check(details: dict | None, plan_kind: str | None) -> list:
    """Yearly fee against similar funds, Direct plan vs Direct plans on the
    same measure. Skipped for Regular plans: Tickertape's figure is the
    Direct plan's, which would flatter them."""
    if not details or plan_kind == "regular":
        return []
    fee, total = details.get("fee_base"), details.get("fee_total")
    peer_fees = [p["fee_base"] for p in details.get("peers") or [] if p.get("fee_base") is not None]
    if fee is None or len(peer_fees) < 3:
        return []
    med = float(np.median(peer_fees))
    all_in = f"All-in yearly fee {total:.2f}%. " if total is not None else ""
    return [("Lower fee than similar funds", fee <= med,
             f"{all_in}On a like-for-like basis it's {fee:.2f}% vs {med:.2f}% for {len(peer_fees)} similar funds (Direct plans).")]


def cost_checks(plan_kind: str | None, option_kind: str | None, twin_gap: float | None) -> list:
    checks = []
    if plan_kind == "direct":
        detail = "Direct plans skip the distributor's commission, so more of the return stays with you."
        if twin_gap is not None:
            detail += f" Over 3 years the Direct plan earned {abs(twin_gap):.2f}% a year more than this fund's Regular plan."
        checks.append(("Direct plan (lower fee)", True, detail))
    elif plan_kind == "regular":
        detail = "Regular plans pay a distributor commission out of your returns every year."
        if twin_gap is not None:
            detail += f" Over 3 years the Direct plan of this same fund earned {abs(twin_gap):.2f}% a year more."
        checks.append(("Direct plan (lower fee)", False, detail))
    else:
        checks.append(("Direct plan (lower fee)", None, "AMFI's list doesn't say which plan this is."))
    if option_kind == "growth":
        checks.append(("Growth option (returns stay invested)", True,
                       "Gains stay in the fund and keep compounding; tax is only due when you sell."))
    elif option_kind == "idcw":
        checks.append(("Growth option (returns stay invested)", False,
                       "This is an IDCW (payout) option: money paid out stops compounding and is taxed as income each year."))
    else:
        checks.append(("Growth option (returns stay invested)", None, "AMFI's list doesn't say which option this is."))
    return checks


# ---------------------------------------------------------------------------
# Scores and verdict
# ---------------------------------------------------------------------------

def composite_score(axis_scores: dict) -> float | None:
    num = den = 0.0
    for axis, w in AXIS_WEIGHTS.items():
        v = axis_scores.get(axis)
        if v is not None:
            num += v * w
            den += w
    return round(num / den) if den else None


# Equity categories where the Nifty 50 is a fair "could have just bought the
# index instead" yardstick. Mid/small-cap, sector/theme funds and index
# funds/ETFs are left out: they're meant to behave differently from it.
_INDEX_YARDSTICK_EXCLUDE = ("mid cap", "small cap", "sectoral", "thematic", "index", "etf")


def trails_nifty_both(st_: dict, nifty: dict | None, category: str) -> bool:
    """True when the fund did worse than the Nifty 50 *price* index (which
    already leaves out dividends) over both 3 and 5 years."""
    c = normalize_category(category)
    if not nifty or not is_equity_category(category) or any(k in c for k in _INDEX_YARDSTICK_EXCLUDE):
        return False
    pairs = [(st_.get(k), nifty.get(k)) for k in ("r3", "r5")]
    return all(f is not None and n is not None and f < n for f, n in pairs)


def fund_verdict(axis_scores: dict, st_: dict, pos: dict, checks: dict,
                 plan_kind: str | None, option_kind: str | None, n_peers: int,
                 trails_index: bool = False) -> dict:
    """The final call. Bands on the weighted score, plus two hard rules: a
    fund under 3 years old is never called worth investing (one market
    phase can flatter anyone), and a fund in the bottom quarter of its
    category over 3 years can't rank above Average however good its own
    numbers look — something similar did better."""
    comp = composite_score(axis_scores)
    p3 = pos.get("r3")
    age = st_.get("age", 0)
    if age < 3:
        label, tone = "TOO NEW TO JUDGE", "orange"
        headline = (f"Only {_years_text(age)} of history. That's too short to tell skill from a good market; "
                    "check back once it has a 3-year record.")
    elif comp is None:
        label, tone = "NOT ENOUGH DATA", "muted"
        headline = "There wasn't enough NAV history to score this fund."
    elif comp >= 65 and trails_index:
        label, tone = "AVERAGE", "orange"
        headline = ("Decent against similar funds, but it did worse than the plain Nifty 50 over both 3 and 5 years. "
                    "A low-cost Nifty 50 index fund would have done better.")
    elif comp >= 65 and not (p3 and p3["pct_beaten"] < 25):
        label, tone = "WORTH INVESTING", "green"
        headline = "Strong track record against similar funds, with returns that held up well across different periods."
    elif comp >= 45:
        label, tone = "AVERAGE", "orange"
        headline = "A middling record. Several funds in the same category have done better for a similar level of risk."
    else:
        label, tone = "NOT WORTH INVESTING", "red"
        headline = "Weak record compared with similar funds. You'd likely do better elsewhere in this category."
    if n_peers < MIN_PEERS and label == "WORTH INVESTING":
        headline += " (Few similar funds were available to compare against, so treat this with extra caution.)"

    order = ["Peers", "Returns", "Consistency", "Safety", "Cost"]
    strengths = [c for a in order for c in checks.get(a, []) if c[1] is True]
    weaknesses = [c for a in order for c in checks.get(a, []) if c[1] is False]

    actions = []
    if plan_kind == "regular":
        actions.append("If you invest, pick the Direct plan of this same fund: same portfolio, lower yearly fee.")
    if option_kind == "idcw":
        actions.append("Pick the Growth option instead of IDCW so returns keep compounding.")
    if trails_index and label != "TOO NEW TO JUDGE":
        actions.append("Compare it with a Nifty 50 index fund, which beat it over both 3 and 5 years at a lower fee.")
    return {"label": label, "tone": tone, "headline": headline, "composite": comp,
            "strengths": strengths[:4], "weaknesses": weaknesses[:4], "actions": actions}


# ---------------------------------------------------------------------------
# Chart data
# ---------------------------------------------------------------------------

def growth_of_10k(fund: pd.Series, nifty: pd.Series | None, peers: list, years: int = 5) -> pd.DataFrame:
    """Weekly value of ₹10,000 invested `years` ago (or at launch if newer)
    in the fund, the Nifty 50 and the typical (median) similar fund."""
    if fund is None or fund.empty:
        return pd.DataFrame()
    start = max(fund.index[0], fund.index[-1] - pd.DateOffset(years=years))
    idx = pd.date_range(start, fund.index[-1], freq="W-FRI")
    if len(idx) < 4:
        idx = pd.DatetimeIndex(fund.index[fund.index >= start])

    def rebase(s):
        if s is None or s.empty or s.index[0] > start + pd.Timedelta(days=7):
            return None
        vals = s.reindex(s.index.union(idx)).ffill().reindex(idx)
        _, base = _value_on_or_before(s, start)
        return vals / base * 10000 if base else None

    out = pd.DataFrame(index=idx)
    out["This fund"] = rebase(fund)
    peer_cols = [r for r in (rebase(s) for s in peers) if r is not None]
    if len(peer_cols) >= MIN_PEERS:
        out["Typical similar fund"] = pd.concat(peer_cols, axis=1).median(axis=1)
    nb = rebase(nifty) if nifty is not None else None
    if nb is not None:
        out["Nifty 50"] = nb
    return out.dropna(how="all")


# ---------------------------------------------------------------------------
# The whole report
# ---------------------------------------------------------------------------

def build_fund_report(fund: dict, meta: dict, series: pd.Series, peers: list,
                      nifty: pd.Series | None = None, twin: dict | None = None,
                      details: dict | None = None) -> dict:
    """fund: the AMFI row; meta: mfapi.in meta; series: NAV history;
    peers: [(code, name, NAV series)]; nifty: Nifty 50 closes;
    twin: {'plan_kind': 'direct'|'regular', 'series': NAV series} for the
    other plan of the same fund, if found; details: fund page data from
    data/tickertape.py (holdings, fee, size, ratings), or None."""
    name = fund.get("name") or meta.get("scheme_name")
    plan_kind = fund.get("plan_kind") or classify_plan(None, name)
    option_kind = fund.get("option_kind") or classify_option(None, name)
    category = fund.get("category") or meta.get("scheme_category") or ""

    st_ = series_stats(series)
    cls = asset_class(category, st_["vol3"])
    equity = is_equity_category(category)
    use_nifty = equity and nifty is not None and not nifty.empty
    nifty_stats = series_stats(nifty) if use_nifty else None

    peer_rows = []
    for code, pname, ps in peers:
        row = series_stats(ps)
        row.update({"code": code, "name": pname})
        peer_rows.append(row)
    pos = {k: peer_position(st_.get(k), [p.get(k) for p in peer_rows], higher_is_better=(k != "vol3"))
           for k in ("r1", "r3", "r5", "vol3", "mdd3", "rpr3")}
    n_peers = len(peer_rows)

    sip = sip_result(series, 5) or sip_result(series, 3)
    roll1 = rolling_returns(series, 1, 5)
    roll3 = rolling_returns(series, 3, 7)
    nifty_roll1 = rolling_returns(nifty, 1, 5) if use_nifty else None
    mdd_all = max_drawdown(series)

    twin_gap = None
    if twin and twin.get("series") is not None:
        tr3 = trailing_return(twin["series"], 3)
        if tr3 is not None and st_["r3"] is not None:
            # Positive = the Direct plan earned more than the Regular plan.
            twin_gap = (st_["r3"] - tr3) if plan_kind == "direct" else (tr3 - st_["r3"])

    checks = {
        "Returns": returns_checks(st_, cls, sip),
        "Peers": peer_checks(pos, st_, nifty_stats, use_nifty, n_peers),
        "Consistency": consistency_checks(st_, cls, roll1, roll3, nifty_roll1, use_nifty),
        "Safety": safety_checks(st_, pos, mdd_all) + details_safety_checks(details, cls),
        "Cost": cost_checks(plan_kind, option_kind, twin_gap) + fee_check(details, plan_kind),
    }
    axis_scores = {a: score_from_checks(checks[a])[0] for a in AXES}
    verdict = fund_verdict(axis_scores, st_, pos, checks, plan_kind, option_kind, n_peers,
                           trails_index=trails_nifty_both(st_, nifty_stats, category))

    better = sorted((p for p in peer_rows if p.get("r3") is not None and st_.get("r3") is not None
                     and p["r3"] > st_["r3"]), key=lambda p: -p["r3"])[:3]
    top_peers = sorted((p for p in peer_rows if p.get("r3") is not None), key=lambda p: -p["r3"])[:5]

    return {
        "name": name, "code": fund.get("code"), "fund_house": fund.get("fund_house") or meta.get("fund_house"),
        "category": category, "asset_class": cls, "is_equity": equity,
        "plan_kind": plan_kind, "option_kind": option_kind,
        "nav": float(series.iloc[-1]) if len(series) else fund.get("nav"),
        "nav_date": series.index[-1] if len(series) else fund.get("nav_date"),
        "launch_date": series.index[0] if len(series) else None,
        "stats": st_, "nifty": nifty_stats, "sip": sip, "sip3": sip_result(series, 3),
        "max_drawdown": mdd_all, "rolling1": roll1, "rolling3": roll3, "nifty_rolling1": nifty_roll1,
        "positions": pos, "n_peers": n_peers, "peer_rows": peer_rows, "details": details,
        "better_peers": better, "top_peers": top_peers, "twin_gap": twin_gap,
        "checks": checks, "axis_scores": axis_scores, "verdict": verdict,
        "growth_chart": growth_of_10k(series, nifty if use_nifty else None, [p[2] for p in peers]),
        "calendar_years": calendar_year_returns(series),
        "nifty_calendar_years": calendar_year_returns(nifty) if use_nifty else {},
        "drawdown_curve": (series / series.cummax() - 1) * 100,
    }
