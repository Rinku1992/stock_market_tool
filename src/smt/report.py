"""Stock report: run the engine once for a stock and write one readable page (Markdown and HTML).

    python -m smt.report TCS
    python -m smt.report TITAN --as-of 2026-11-23
    python -m smt.report --portfolio            (one page for all holdings)

Code only, no LLM, no tokens. No new maths: every number on the page is a feature stored by an analyst in
this run, or text from a report of this run. Missing figures print "not available" (with the reason when an
analyst gave one), never 0 and never blank. Analysts' labels ("rough", "not verified", "not material",
stale flags) are kept because their text is printed as written. Banned words never appear: the page is
checked before it is written.

Layout (both files): header, verdict, checks (review veto, re-checker and evidence auditor, analysts' "Check:"
lines, stale or missing data), key numbers (the five questions of docs/VALUATION.md), desks and analysts, not
checked, data (freshness table), sources, footer.
"""

import argparse
import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from smt.analysts.reverse_valuation import WHATIF_HEAD, whatif_tables
from smt.analysts.say_do import LABEL as LABEL_SD
from smt.router import LENDER, REAL_ESTATE
from smt.schema import Call

IST = timezone(timedelta(hours=5, minutes=30))
REPORTS_DIR = Path(__file__).resolve().parents[2] / "reports"
NA = "not available"
BANNED = re.compile(r"\bbuy\b|\bsell\b|\btarget|\bfair value\b|\brecommend", re.I)
FOOTER = "Facts and views from code. Not investment advice. Weights version {}."
GROUPS = ["Business mix", "Clean numbers", "Cash", "Where the cash went", "Financial health", "Returns", "Price",
          "Market breadth", "Price zones", "Compared to what", "What the price assumes", "Value range",
          "Governance and forensic", "Ownership", "Management say-do"]
INTRO = {"Value range": WHATIF_HEAD, "Price zones": "Price levels, not a forecast.",
         "Compared to what": "Past prices, not a forecast; dividend basis not verified (the stored prices may or may not take dividends out); today's index members (survivorship)."}
CW_HEAD = ["Measure", "Stock", "Nifty 50", "Sector basket"]
COMMITTEE_NOTE = ("Committees by horizon (code only): the call is the scoring engine's; reasons, risks and what would "
                  "change the view are the mapped analysts' own views, Check lines and limit tests "
                  "(assumptions/committee_map.json, starting values).")
# sentences of the reverse valuation text copied under the value range block (text only, no maths)
VR_NOTES = ("Value per share if", "Value per share =", "Each cell:", "The engine does not pick", "Stale price:",
            "Real estate: profit is lumpy (booked on handover), so this value range", "Growth adds no value here",
            "No positive value", "Not computed: cost of equity", "For comparison, implied growth from above",
            "Owner scenarios:", "Owner's scenarios, entered", "Margin of safety against the bear case",
            "The last 12 months' ROE", "Value range: not computed")
CHECK_PARTS = [("Review veto", "veto"), ("Re-checker and evidence auditor (fails first)", "results"),
               ("Checks written by analysts", "analysts"), ("Stale or missing data", "flags")]
NO_SOURCE = "no valid source"
CHECK_LINE = re.compile(r"Check: (?:“[^”]*”|[^“])*?\.(?= [A-Z]|$)")  # to the end of the sentence; a “quote” is kept whole
NA_LI = "<li class='na'>"
_DATE = r"(\d{4}-\d{2}-\d{2})"


# ---------------------------------------------------------------- formats (display only, no maths)

EX_DISC_LABEL = "core, excluding company-identified items and discontinued operations"
OLD_CORE_LABEL = "core (company-identified items removed; discontinued operations not filed, not removed)"


def _roe_core(core_names):
    """(label, exact, low, high) for the core ROE row."""
    ex, lo, hi, lab = core_names("val_roe_core", "val_roe_core_low", "val_roe_core_high", "ROE, " + EX_DISC_LABEL)
    return lab, ex, lo, hi

def _cr(v):
    return f"Rs {v / 1e7:,.0f} crore"


CORE_WORDS = "verified company-identified items removed; filed exceptional items as the line"

FMT = {
    "cr": _cr,
    "pct": lambda v: f"{v:.1%}",
    "pct2": lambda v: f"{v:.2%}",
    "spct": lambda v: f"{v:+.1%}",
    "x": lambda v: f"{v:.1f}x",
    "r2": lambda v: f"{v:.2f}",
    "pts": lambda v: f"{v * 100:+.1f} points",
    "days": lambda v: f"{v:.0f} days",
    "rs": lambda v: f"Rs {v:,.0f}",
    "n": lambda v: f"{v:.0f}",
}


@dataclass
class Row:
    group: str
    label: str
    value: str
    basis: str = ""
    features: tuple[str, ...] = ()  # one feature, or (low, base, high) for a range
    fmt: str = ""


@dataclass
class Page:
    symbol: str
    as_of: date
    header: list[tuple[str, str]]
    verdict: list[tuple[str, str, list[str]]]  # (horizon, headline, reasons)
    rows: list[Row]
    desks: list[dict]
    not_checked: list[str]
    sources: list[str]
    footer: str
    notes: dict[str, list[str]] = field(default_factory=dict)  # group -> notes copied from analyst text
    checks: dict[str, list[str]] = field(default_factory=dict)  # Checks section: veto, results, analyst checks, flags
    set_aside: dict[str, str] = field(default_factory=dict)  # analyst id -> why (no valid source)
    grade_reasons: list[str] = field(default_factory=list)
    data: list[tuple[str, str, str, str]] = field(default_factory=list)  # freshness table: dataset, detail, status, reason
    position: list[tuple[str, str]] = field(default_factory=list)  # portfolio desk findings, only when held
    tables: dict[str, list] = field(default_factory=dict)  # group -> [(header, rows)] read from analyst text
    case_against: object = None  # smt.review_llm.CaseAgainst: the three LLM reviewers (text only), or None
    committees: list = field(default_factory=list)  # smt.committees.Committee per horizon (not in the reviewers' input)


_SEG = re.compile(r"(?P<name>.+?) (?P<rev>Rs [\d,]+ crore)(?: \((?P<share>[\d.]+%)\))?, result (?P<res>Rs -?[\d,]+ crore|"
                  r"not filed)(?:, margin (?P<margin>-?[\d.]+%))?$")


def segment_table(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """The segment list read back out of the business_model text (display only, no maths)."""
    m = re.search(r"Segments, largest first: (.+?)\.(?= [A-Z]|$)", text or "")
    if not m:
        return []
    rows = []
    for e in m.group(1).split("; "):
        x = _SEG.match(e)
        rows.append([x["name"], x["rev"], x["share"] or "-", x["res"], x["margin"] or "-"] if x else [e, "-", "-", "-", "-"])
    return [(["Segment", "Revenue", "Share", "Result", "Margin"], rows)]


_REG = re.compile(r"(?P<name>.+?) (?P<rev>Rs [\d,]+ crore) \((?P<share>[\d.]+%)(?:, (?P<chg>[^)]*))?\)$")


def region_table(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """The region list read back out of the business_model text (display only, no maths)."""
    m = re.search(r"Revenue by region \((FY\d\d)[^)]*\), largest first: (.+?)\.(?= [A-Z]|$)", text or "")
    if not m:
        return []
    rows = []
    for e in m.group(2).split("; "):
        x = _REG.match(e)
        rows.append([x["name"], x["rev"], x["share"], x["chg"] or "-"] if x else [e, "-", "-", "-"])
    return [([f"Region ({m.group(1)})", "Revenue", "Share", "Change in share"], rows)]


_FLOW = re.compile(r"(?P<name>.+?) (?P<amt>Rs -?[\d,]+ crore|not filed)(?: \((?P<shares>[^)]*)\))?$")


def cash_table(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """The sources and uses read back out of the capital_allocation text, one table per window (display only)."""
    out = []
    for label in dict.fromkeys(re.findall(r"Sources, ((?:12 months|year) to \d{4}-\d{2}-\d{2}): ", text or "")):
        rows = []
        for side in ("Sources", "Uses"):
            m = re.search(re.escape(f"{side}, {label}: ") + r"(.+?)\.(?= [A-Z]|$)", text)
            for e in (m.group(1).split("; ") if m else []):
                x = _FLOW.match(e)
                if x is None:
                    rows.append([side, e, "-", "-", "-"])
                    continue
                sh = {k: v for v, k in re.findall(r"(-?[\d.]+%) of (operating cash|owners' profit)", x["shares"] or "")}
                rows.append([side, x["name"], x["amt"], sh.get("operating cash", "-"), sh.get("owners' profit", "-")])
        out.append(([f"Where the cash went ({label})", "Line", "Amount", "Share of operating cash",
                     "Share of owners' profit"], rows))
    return out


# ---------------------------------------------------------------- building the page from one run

_PROMISE = re.compile(r"Promise \d+, call (\d{4}-\d{2}-\d{2}), ([^:“]+): (“[^”]*”); claim: ([^;]*); result: ([^;]*); "
                      r"status: (met|missed|not due yet|not checked)\.(?= [A-Z]|$)")
SD_HEAD = ["Call", "Speaker", "Promise (first 25 words)", "Claim", "Result", "Status"]


def say_do_table(text: str) -> list[tuple[list[str], list[list[str]]]]:
    """One row per promise from the say_do analyst's text."""
    rows = [list(m.groups()) for m in _PROMISE.finditer(text)]
    return [(SD_HEAD, rows)] if rows else []


def _find(text: str, pattern: str) -> str | None:
    m = re.search(pattern, text or "")
    return m.group(1) if m else None



def cw_tables(feat) -> list[tuple[list[str], list[list[str]]]]:
    """Compared to what: one table per window (1 and 3 years) from the stored cw_ features; a window with no
    feature is left out (the note says why)."""
    out = []
    for w, title in (("1y", "1 year"), ("3y", "3 years, a year")):
        if all(feat(f"cw_{k}_ret_{w}") is None for k in ("nifty", "sector")):
            continue

        def cell(name, fmt="spct"):
            x = feat(name)
            return FMT[fmt](x) if x is not None else NA

        rows = [["Price return" + (" (annualised)" if w == "3y" else ""), cell(f"cw_ret_{w}"), cell(f"cw_nifty_ret_{w}"),
                 cell(f"cw_sector_ret_{w}")],
                ["Stock's excess return over it", "-", cell(f"cw_nifty_excess_{w}"), cell(f"cw_sector_excess_{w}")],
                ["Volatility (a year)", cell(f"cw_vol_{w}", "pct"), cell(f"cw_nifty_vol_{w}", "pct"),
                 cell(f"cw_sector_vol_{w}", "pct")],
                ["Worst fall (max drawdown)", cell(f"cw_mdd_{w}"), cell(f"cw_nifty_mdd_{w}"), cell(f"cw_sector_mdd_{w}")],
                ["Stock's beta to it", "-", cell(f"cw_nifty_beta_{w}", "r2"), cell(f"cw_sector_beta_{w}", "r2")],
                ["Stock's best rolling 1-year excess over it", "-", cell(f"cw_nifty_roll_best_{w}"), cell(f"cw_sector_roll_best_{w}")],
                ["Stock's worst rolling 1-year excess over it", "-", cell(f"cw_nifty_roll_worst_{w}"), cell(f"cw_sector_roll_worst_{w}")]]
        out.append(([f"{title}", "Stock (on Nifty 50 dates)"] + CW_HEAD[2:], rows))
    return out

def build_page(state: dict, store, version: str, facts: list[dict] | None = None) -> Page:
    """state: the graph's output for one run; store: the FeatureStore that run wrote to."""
    v = state["verdict"]
    iid, as_of = state.get("instrument_id"), state["as_of"]
    reports = {r.analyst_id: r for r in state.get("reports", [])}
    gaps = [g for r in reports.values() for g in r.could_not_check]
    text = {k: r.finding for k, r in reports.items()}
    st = v.stock_type or "unknown"

    def feat(name):
        got = store.get_feature_asof(iid, name, as_of) if iid else None
        return None if got is None else got["value"]

    def reason(keyword):
        if not keyword:
            return None
        return next((g for g in gaps if keyword in g), None)

    def missing(keyword=None):
        why = reason(keyword)
        return NA + (f" ({why})" if why else "")

    rv, cr, ep = text.get("relative_valuation", ""), text.get("capital_returns", ""), text.get("earnings_power", "")
    q_end = _find(ep, r"12 months to " + _DATE)
    bs_how = _find(cr, r"invested capital[^(]*\((average of [\d-]+ and [\d-]+|closing [\d-]+ only)")
    lease_date = _find(rv + cr, r"lease liabilities Rs [\d,]+ crore as of " + _DATE)
    gold_date = _find(rv, r"gold on loan Rs [\d,]+ crore as of " + _DATE)
    cf_how = _find(ep, r"Cash flow, ([^:]+):")
    px = re.search(r"close Rs ([\d,.]+) on " + _DATE, rv)
    pe_basis = _find(rv, r"P/E [\d.]+x on reported owners' profit Rs [\d,]+ crore \((12 months to [\d-]+)\)")
    pb_date = _find(rv, r"owners' equity Rs [\d,]+ crore on " + _DATE)
    ev_date = _find(rv, r"cash, bank balances and current investments Rs [\d,]+ crore on " + _DATE)
    m12 = f"12 months to {q_end}" if q_end else ""
    lender, realty = st == LENDER, st == REAL_ESTATE
    has_gold = "gold on loan" in (cr + rv).lower() or any("gold on loan" in g for g in gaps)

    rows: list[Row] = []

    def add(group, label, name, fmt, basis="", keyword=None):
        x = feat(name)
        rows.append(Row(group, label, FMT[fmt](x) if x is not None else missing(keyword), basis if x is not None else "",
                        (name,), fmt))

    def add_range(group, label, base, low, high, fmt, basis="", keyword=None):
        b, lo, hi = feat(base), feat(low), feat(high)
        if None in (b, lo, hi):
            rows.append(Row(group, label, missing(keyword), "", (low, base, high), fmt))
        else:
            f = FMT[fmt]
            rows.append(Row(group, label, f"{f(lo)} to {f(hi)} (base {f(b)})", basis, (low, base, high), fmt))

    def add_core(group, label, exact, low, high, fmt, basis):
        """Only when a feature exists (a stock with no one-off rows keeps its page as it was): a value, or a range."""
        x, lo, hi = feat(exact) if exact else None, feat(low), feat(high)
        f = FMT[fmt]
        if x is not None:
            rows.append(Row(group, label, f(x), basis, (exact,), fmt))
        elif lo is not None and hi is not None:
            one = f(lo) == f(hi)
            rows.append(Row(group, label, f(lo) if one else f"{f(lo)} to {f(hi)}",
                            basis + ("" if one else "; range: after-tax amount not stated"), (low, high), fmt))

    def core_names(exact, low, high, label):
        """The _ex_disc features when stored; else (discontinued line not filed) the old ones, labelled as such."""
        def ex(n):
            if n is None:
                return None
            return n.replace("ep_core_profit", "ep_core_profit_ex_disc") if n.startswith("ep_") else \
                n.replace("_core", "_core_ex_disc", 1)
        new = [ex(n) for n in (exact, low, high)]
        if any(n and feat(n) is not None for n in new):
            return (*new, label)
        return exact, low, high, label.replace(EX_DISC_LABEL, OLD_CORE_LABEL)

    def add_direction(group, label, reported, exact, low, high, fmt):
        """Reported and core side by side with the sign of the change."""
        r = feat(reported)
        lo, hi = (feat(exact), feat(exact)) if exact and feat(exact) is not None else (feat(low), feat(high))
        if None in (r, lo, hi):
            return
        f = FMT[fmt]
        tol = 0.5e7 if fmt == "cr" else 0.0005 if fmt == "pct" else 0.05
        sign = lambda v: "up" if v - r > tol else "down" if v - r < -tol else "unchanged"  # noqa: E731
        way = sign(lo) if sign(lo) == sign(hi) else f"{sign(lo)} to {sign(hi)}"
        core = f(lo) if f(lo) == f(hi) else f"{f(lo)} to {f(hi)}"
        rows.append(Row(group, label, f"{f(r)} -> {core}: {way}", "reported -> core", (reported, low, high), fmt))

    core_basis = f"{m12}, {CORE_WORDS}" if q_end else CORE_WORDS

    # 0. business mix (segments from the results filings; reconciled quarters only)
    bm = text.get("business_model", "")
    bm_span = _find(bm, r"latest 4 quarters to (" + _DATE + r"): \d of 4")
    bm_used = _find(bm, r": (\d) of 4 reconciled and used")
    bm_basis = (f"{bm_used} of 4 quarters to {bm_span}, reconciled" if bm_used and bm_span else "")
    add("Business mix", "Reportable segments", "bm_segment_count", "n", bm_basis, "segments")
    add("Business mix", "Largest segment, share of segment revenue", "bm_top_segment_share", "pct", bm_basis, "segments")
    add("Business mix", "Top two segments, share of segment revenue", "bm_top2_segment_share", "pct", bm_basis,
        "segments")
    add("Business mix", "Largest profit contributor, share of segment result", "bm_top_profit_share", "pct", bm_basis,
        "segments")
    add("Business mix", "Revenue from India, share of revenue by region", "bm_home_revenue_share", "pct",
        _find(bm, r"Revenue by region \((FY\d\d), annual report") or "", "revenue by region")
    add("Business mix", "Largest region, share of revenue by region", "bm_top_region_share", "pct",
        _find(bm, r"Revenue by region \((FY\d\d), annual report") or "", "revenue by region")
    bm_notes = []
    for x in re.findall(r"(?:Total segment revenue|Not computed|Figures cover|Lender: no segment margin|Unallocated line|Year on year "
                        r"by segment)[^.]*(?:\.\d[^.]*)*\.", bm):
        bm_notes.append(x)
    bm_notes += re.findall(r"Region table basis \(FY\d\d\): [^.]*\.", bm)
    for pat in (r"(Revenue by region: not found[^.]*(?:\.\d[^.]*)*\.)", r"(Change in share against FY\d\d: not computed[^.]*\.)",
                r"(India [\d.]+% of revenue by region; outside India [\d.]+%\.)", r"(India share: not shown apart in the note\.)",
                r"(Large customers[^“.]*(?:“[^”]*”|\.))"):
        x = _find(bm, pat)
        if x:
            bm_notes.append(x)

    # 1. clean numbers
    if not lender:
        add("Clean numbers", "Lease liabilities", "val_lease_liabilities", "cr",
            f"as of {lease_date}, from the annual report" if lease_date else "", "leases:")
        if has_gold:
            add("Clean numbers", "Gold on loan", "val_gold_on_loan", "cr", f"as of {gold_date}" if gold_date else "",
                "gold on loan")
        add("Clean numbers", "R&D asset (rough)", "val_rd_asset_rough", "cr", "", "R&D")
        add("Clean numbers", "ROIC with R&D capitalised, R&D only (rough)", "val_roic_rd_rough", "pct", m12, "R&D")
        add("Clean numbers", "ROIC with R&D capitalised, R&D and innovation (rough)", "val_roic_rd_wide_rough", "pct",
            m12, "R&D")
    # 2. cash
    add("Cash", "Reported profit", "val_profit_ttm", "cr", m12, "reported profit")
    own_ttm = feat("val_owners_profit_ttm")
    ex, lo, hi, lab = core_names("ep_core_profit", "ep_core_profit_low", "ep_core_profit_high",
                                 "Owners' profit, " + EX_DISC_LABEL)
    add_core("Cash", lab, ex, lo, hi, "cr", core_basis + (f", from owners' profit {_cr(own_ttm)}" if own_ttm is not None
                                                        else ""))
    add_direction("Cash", "Direction: owners' profit, reported -> core", "val_owners_profit_ttm", ex, lo, hi, "cr")
    if feat("val_core_profit_ex_disc_ttm") is not None:
        add("Cash", "Core profit (before exceptional items; core excludes profit from discontinued operations)",
            "val_core_profit_ex_disc_ttm", "cr", m12, "core profit")
    else:  # the discontinued operations line is not filed for all 4 quarters: nothing removed, said so
        add("Cash", "Core profit (before exceptional items; discontinued operations not filed, not removed)",
            "val_core_profit_ttm", "cr", m12, "core profit")
    if not lender:
        add("Cash", "Free cash flow", "val_fcf_ttm", "cr", cf_how or "", "cash flow")
        add("Cash", "Cash conversion (operating cash / profit)", "val_cash_conversion", "r2", cf_how or "", "cash flow")
        add("Cash", "Accruals (share of total assets)", "val_accruals", "spct", cf_how or "", "cash flow")
    eq = f"12 months to {q_end}" if q_end else ""
    add("Cash", "Exceptional items / profit before tax", "eq_exceptional_share", "spct", eq, "exceptional items:")
    add("Cash", "Other income / profit before tax", "eq_other_income_share", "pct", eq, "other income:")
    if feat("eq_other_income_share_adj") is not None:
        add("Cash", "Other income / profit before tax, non-operating items filed inside it left out",
            "eq_other_income_share_adj", "pct", eq)
    add("Cash", "Effective tax rate (standard company rate about 25%, not verified)", "eq_tax_rate", "pct", eq,
        "tax rate:")
    if not lender:
        add("Cash", "Receivable days", "eq_receivable_days", "days", "on 12-month revenue", "receivable days")
        add("Cash", "Inventory days (on revenue, not cost of goods)", "eq_inventory_days", "days", "on 12-month revenue",
            "inventory days")
        add("Cash", "Payable days (on revenue, not cost of goods)", "eq_payable_days", "days", "on 12-month revenue",
            "payable days")
    # 2b. where the cash went (capital_allocation; cash flow statements that add up only)
    ca = text.get("capital_allocation", "")
    ca_win = _find(ca, r"Sources, ((?:12 months|year) to \d{4}-\d{2}-\d{2}):") or _find(
        ca, r"Dividends and buybacks, ((?:12 months|year) to \d{4}-\d{2}-\d{2}):") or ""
    W = "Where the cash went"
    if not lender:
        add(W, "Payout: (dividends + buybacks) / owners' profit", "ca_payout_to_profit", "pct", ca_win, "owners' profit,")
        add(W, "Payout: (dividends + buybacks) / free cash flow", "ca_payout_to_fcf", "pct", ca_win, "cash flow,")
        add(W, "Free cash flow after lease payments", "ca_fcf_after_leases", "cr", ca_win, "cash flow,")
        add(W, "Net new borrowing / operating cash", "ca_net_borrowing_to_ocf", "spct", ca_win, "cash flow,")
    add(W, "Share count, change over a year", "ca_share_count_change", "spct", ca_win, "share count change")
    ca_notes = re.findall(r"(?:Statement check|Not itemised|Part not filed|Free cash flow, |Payout, |Net new borrowing, |Odd numbers|"
                          r"Shares, |Interest paid inside|Net debt change|Before leases: net debt|Including leases[^:]*: "
                          r"net debt|Lender: |Sources and uses, free cash flow|Dividends and buybacks, |Share count, |"
                          r"Real estate: cash flows|Not done yet: return|(?:12 months|Year) to [\d-]+: not computed)"
                          r"[^.]*(?:\.\d[^.]*)*\.", ca)
    # 2c. financial health (credit; existing debt, cash, EBIT and EBITDA definitions)
    crd = text.get("credit", "")
    H = "Financial health"
    cr_q = _find(crd, r"balance sheet and 12 months to " + _DATE)
    cr_m12 = f"12 months to {cr_q}" if cr_q else ""
    cr_lead = _find(crd, r"Lead view: ([^.]+)\.") or ""
    def add_cr(label, name, fmt, basis, pattern):
        """A credit row; when the feature is missing, the analyst's own reason (net cash, no borrowings, not filed)."""
        x = feat(name)
        if x is not None:
            rows.append(Row(H, label, FMT[fmt](x), basis, (name,), fmt))
        else:
            why = _find(crd, pattern + r": ((?:not applicable|not computed|cannot)[^.]*(?:\.\d[^.]*)*)\.")
            rows.append(Row(H, label, f"{NA} ({why})" if why else missing("credit:"), "", (name,), fmt))

    if not lender:
        lead_label = re.escape(cr_lead[:1].upper() + cr_lead[1:]) if cr_lead else "Lead"
        add_cr("Net debt / EBITDA (lead debt view)", "cr_net_debt_ebitda", "x",
               f"{cr_lead}, {cr_m12}" if cr_lead else cr_m12,
               lead_label + r": net (?:cash|debt) [^;]*(?:; [^;.]*)??; net debt / EBITDA(?: and net debt / equity)?")
        add_cr("Interest cover (EBIT / finance costs)", "cr_interest_cover", "x", cr_m12, r"Interest cover")
        if feat("cr_interest_cover_clean") is not None:
            add(H, "Interest cover, items excluded by management removed", "cr_interest_cover_clean", "x", cr_m12)
        add_cr("Fixed charge cover (EBITDA / (finance costs + lease payments))", "cr_fixed_charge_cover", "x", cr_m12,
               r"Fixed charge cover")
        add_cr("Cash / borrowings due within a year", "cr_cash_to_short_debt", "r2", "",
               r"Cash / borrowings due within a year")
        add_cr("Current ratio", "cr_current_ratio", "r2", "", r"Current ratio")
        add_cr("Share of borrowings due within a year", "cr_short_debt_share", "pct", "",
               r"Share of borrowings due within a year")
        add_cr("Stress case 1: interest cover (EBITDA and EBIT down 20%)", "cr_stress_cover_20", "x", cr_m12, r"Stress")
        add_cr("Stress case 2: interest cover (down 30%, finance costs up 2 points)", "cr_stress_cover_30", "x", cr_m12,
               r"Stress")
    cr_notes = re.findall(r"(?:Credit: not applicable|Before leases: net|Including leases[^:]*: net|Lead view|Lease "
                          r"liabilities Rs|Gold on loan Rs|Share of borrowings|Interest cover|With items excluded|Fixed "
                          r"charge|Cash / borrowings|Current ratio|Years of operating cash|Jeweller: |Stress|Change "
                          r"against|Net debt / EBITDA and interest cover a year|A year ago|Contingent|Real estate: profit "
                          r"and cash|Not done yet: credit)(?:“[^”]*”|[^.“])*(?:\.\d(?:“[^”]*”|[^.“])*)*\.", crd)
    # 3. returns
    if lender:
        add("Returns", "ROE", "val_roe", "pct", m12, "ROE")
        add_core("Returns", *_roe_core(core_names), "pct", core_basis)
        add("Returns", "Return on assets", "val_roa", "pct", m12)
        add("Returns", "Credit cost", "val_credit_cost_ttm", "cr", m12, "credit cost")
        add_range("Returns", "Cost of equity", "val_cost_of_equity", "val_cost_of_equity_low", "val_cost_of_equity_high",
                  "pct", "", "cost of capital")
        add_range("Returns", "ROE minus cost of equity", "val_roe_spread", "val_roe_spread_low", "val_roe_spread_high",
                  "pts", "", "ROE")
    else:
        if has_gold:
            add("Returns", "ROIC including leases and gold on loan", "val_roic_incl_leases_gold", "pct",
                f"{m12}; {bs_how}" if bs_how else m12, "gold on loan")
        add("Returns", "ROIC including leases", "val_roic_incl_leases", "pct", f"{m12}; {bs_how}" if bs_how else m12,
            "leases:")
        add("Returns", "ROIC before leases", "val_roic", "pct", f"{m12}; {bs_how}" if bs_how else m12, "invested capital")
        if feat("val_ebit_ex_items") is not None:
            add("Returns", "EBIT", "val_ebit_ttm", "cr", m12)
            add("Returns", "EBIT, items excluded by management removed", "val_ebit_ex_items", "cr",
                f"{m12}, management_excluded items inside operating profit taken out")
            add("Returns", "Lead ROIC, items excluded by management removed", "val_roic_ex_items", "pct",
                f"{m12}; same invested capital and tax rate as the lead ROIC")
        if realty:
            add("Returns", "EBIT excluding other income", "val_ebit_ex_oi_ttm", "cr", m12)
        add("Returns", "ROE", "val_roe", "pct", m12)
        add_core("Returns", *_roe_core(core_names), "pct", core_basis)
        add_range("Returns", "Cost of equity", "val_cost_of_equity", "val_cost_of_equity_low", "val_cost_of_equity_high",
                  "pct", "", "cost of capital")
        add("Returns", "Cost of debt (before tax)", "val_cost_of_debt", "pct", m12, "cost of debt")
        add_range("Returns", "WACC", "val_wacc", "val_wacc_low", "val_wacc_high", "pct", "",
                  "cost of debt")
        add_range("Returns", "Lead ROIC minus WACC", "val_roic_spread", "val_roic_spread_low", "val_roic_spread_high",
                  "pts", "", "cost of debt")
    # 4. price
    add("Price", "Market value", "val_market_cap", "cr", f"close on {px.group(2)}" if px else "", "market value")
    if not lender:
        for name, view in (("val_ev_incl_leases_gold", "including leases and gold on loan"),
                           ("val_ev_incl_leases", "including leases"), ("val_ev", "before leases")):
            if feat(name) is not None:
                add("Price", f"Enterprise value ({view}, lead)", name, "cr", f"on {ev_date}" if ev_date else "")
                break
        else:
            rows.append(Row("Price", "Enterprise value", missing("EV"), "", ("val_ev",)))
    add("Price", "P/E", "val_pe", "x", pe_basis or "", "owners' profit")
    _, lo, hi, lab = core_names(None, "val_pe_core_low", "val_pe_core_high", "P/E, " + EX_DISC_LABEL)
    add_core("Price", lab, None, lo, hi, "x",
             core_basis)
    add_direction("Price", "Direction: P/E, reported -> core", "val_pe", None, lo, hi, "x")
    add("Price", "P/B", "val_pb", "x", f"owners' equity on {pb_date}" if pb_date else "", "owners' equity")
    if not lender:
        for name, view in (("val_ev_ebitda_incl_leases_gold", "including leases and gold on loan"),
                           ("val_ev_ebitda_incl_leases", "including leases"), ("val_ev_ebitda", "before leases")):
            if feat(name) is not None:
                add("Price", f"EV/EBITDA ({view}, lead)", name, "x", m12)
                break
        else:
            rows.append(Row("Price", "EV/EBITDA", missing("EBITDA"), "", ("val_ev_ebitda",)))
    add("Price", "Dividend yield", "val_dividend_yield", "pct", "", "dividend yield")
    if not lender:
        add("Price", "FCF yield", "val_fcf_yield", "pct", cf_how or "", "cash flow")
    # market breadth (market context, the same for every stock on the date) and price zones
    br = text.get("breadth", "")
    p200 = feat("br_pct_above_200d")
    if p200 is not None:
        when = _find(br, r"Market breadth on " + _DATE)
        before = _find(br, r"above their 200-day average \(\d+% on " + _DATE)
        ago = feat("br_pct_above_200d_20d_ago")
        extra = [f"{ago:.0%} on {before}" if before and ago is not None else "20 trading days earlier not available",
                 f"{feat('br_pct_above_50d'):.0%} above their 50-day average",
                 f"advance-decline over 20 trading days {feat('br_ad_change_20d'):+.0f}",
                 f"new 52-week highs minus lows {feat('br_new_highs_minus_lows'):+.0f}"]
        if feat("br_sector_pct_above_200d") is not None:
            extra.append(f"this stock's sector {feat('br_sector_pct_above_200d'):.0%}")
        rows.append(Row("Market breadth", "Nifty 100 members above their 200-day average", f"{p200:.0%}",
                        f"on {when}; " + "; ".join(x for x in extra if x) + " (today's member list)",
                        ("br_pct_above_200d",), "pct"))
    elif "breadth" in reports:
        rows.append(Row("Market breadth", "Nifty 100 members above their 200-day average", missing("market breadth"),
                        "", ("br_pct_above_200d",)))
    if "price_zones" in reports:
        pz = text["price_zones"]
        for side, sign in (("support", "below"), ("resistance", "above")):
            lvl, t, dist = feat(f"pz_{side}"), feat(f"pz_{side}_touches"), feat(f"pz_{side}_dist")
            if lvl is None:
                rows.append(Row("Price zones", f"Nearest {side}", NA, f"no {side} zone in the last 500 closes",
                                (f"pz_{side}",)))
                continue
            rows.append(Row("Price zones", f"Nearest {side}", f"Rs {lvl:,.2f}",
                            f"{t:.0f} touch{'es' if t != 1 else ''}; {dist:.1%} {sign} the close; swing closes, "
                            f"last 500 trading days to {_find(pz, r'trading days to ' + _DATE)}", (f"pz_{side}",)))
    # 5. what the price assumes
    if lender:
        add_range("What the price assumes", "Lasting ROE the price assumes (growth = risk-free)", "val_implied_roe",
                  "val_implied_roe_low", "val_implied_roe_high", "pct", "cost of equity low to high", "implied ROE")
    else:
        add("What the price assumes", "Share of EV explained by today's profit with no growth", "val_no_growth_share",
            "pct", "base WACC", "implied growth")
        add_range("What the price assumes", "Growth a year the price assumes, 10 years (lead ROIC)",
                  "val_implied_growth_10y", "val_implied_growth_10y_low", "val_implied_growth_10y_high", "pct",
                  "WACC low to high", "implied growth")
        add("What the price assumes", "Growth a year the price assumes, 15 years (lead ROIC)", "val_implied_growth_15y",
            "pct", "base WACC", "implied growth")

    # 6. value range
    if lender:
        for name, roe in (("val_whatif_value_roe14", "14%"), ("val_whatif_value_roe18", "18%")):
            add("Value range", f"Value per share if lasting ROE is {roe}", name, "rs",
                "base cost of equity, growth = risk-free", "value range")
    else:
        for name, g in (("val_whatif_value_g0", "0%"), ("val_whatif_value_g10", "10%"), ("val_whatif_value_g20", "20%")):
            add("Value range", f"Value per share at {g} growth a year for 10 years", name, "rs",
                "base WACC, return on new capital = lead ROIC", "value range")
        if feat("val_scenario_base") is not None:
            for c in ("bear", "base", "bull"):
                add("Value range", f"Owner's {c} case, value per share", f"val_scenario_{c}", "rs", "base WACC")
            add("Value range", "Margin of safety against the bear case", "val_margin_vs_bear", "spct",
                "1 - price / bear value", "margin of safety")

    # 7. governance and forensic (annual report notes; verified rows only)
    fn = text.get("forensic_notes", "")
    fn_fy = _find(fn, r"Annual report notes for (FY\d\d)")
    fn_basis = f"{fn_fy}, annual report" if fn_fy else ""
    G = "Governance and forensic"
    add(G, "Contingent liabilities / net worth" + (" (no check for lenders)" if lender else ""), "fn_contingent_share",
        "pct", fn_basis, "contingent liabilities")
    add(G, "Related-party loans outstanding / net worth", "fn_rp_loans_share", "pct", fn_basis, "related party loans")
    add(G, "Related-party purchases / total expenses", "fn_rp_purchases_share", "pct", fn_basis, "related party purchases")
    add(G, "Related-party sales / revenue", "fn_rp_sales_share", "pct", fn_basis, "related party sales")
    add(G, "Borrowing costs capitalised / finance costs", "fn_borrowing_costs_capitalised_share", "pct", fn_basis,
        "borrowing costs capitalised")
    for label, pattern, keyword in (
            ("Auditor's opinion (consolidated)", r"Auditor's opinion on the consolidated statements: (\w+) \(page (\d+)\)",
             "auditor opinion"),
            ("Emphasis of matter", r"Emphasis of matter: (yes|no)\b(?: \(page (\d+)\))?", "emphasis of matter"),
            ("Auditor's Other Matter paragraph", r"Auditor's Other Matter paragraph: (yes|no)\b(?: \(page (\d+)\))?",
             "auditor other matter"),
            ("Contingent matter with no amount", r"Contingent matter with no amount: (yes|no)\b(?: \(page (\d+)\))?",
             "contingent unquantified matter"),
            ("Audit firm", r"Audit firm: (.+?) \(page (\d+)\)", "auditor firm")):
        m = re.search(pattern, fn)
        if m is None:
            rows.append(Row(G, label, missing(keyword), "", ()))
            continue
        page = f"page {m.group(2)}" if m.group(2) else ""
        quoted = m.group(1) == "yes"
        rows.append(Row(G, label, m.group(1), ", ".join(x for x in (fn_basis, page, "quote under Checks" if quoted else "")
                                                         if x), ()))

    notes = {"Business mix": bm_notes} if bm_notes else {}
    if ca_notes:
        notes[W] = ca_notes
    if cr_notes:
        notes[H] = cr_notes
    rd_line = next((s for s in re.split(r"(?<=\.) (?=[A-Z])", cr) if "R&D" in s and "not material" in s), None)
    if rd_line:
        notes["Clean numbers"] = [rd_line]
    if realty:
        notes["What the price assumes"] = ["Real estate: profit is lumpy (booked on handover), so this result is not "
                                           "reliable."]
    rvt = text.get("reverse_valuation", "")
    if "no growth rate up to 60%" in rvt:
        notes.setdefault("What the price assumes", []).append(
            "In some cases no growth rate up to 60% a year explains the price under these assumptions (see the reverse "
            "valuation text).")

    vr = [x for x in re.split(r"(?<=\.) (?=[A-Z])", rvt) if x.startswith(VR_NOTES)]
    if vr:
        notes.setdefault("Value range", []).extend(dict.fromkeys(vr))
    # 7b. ownership (shareholding pattern; facts, not signals)
    ow = text.get("ownership", "")
    O = "Ownership"
    ow_q = _find(ow, r"Quarter to " + _DATE)
    ow_ya = _find(ow, r"Change against the quarter to " + _DATE + r" \(a year earlier\)")
    add(O, "Promoter and promoter group", "own_promoter_pct", "pct", f"quarter to {ow_q}" if ow_q else "", "shareholding")
    add(O, "Promoter holding, change over a year", "own_promoter_chg_1y", "pts",
        f"{ow_ya} to {ow_q}" if ow_ya else "", "shareholding")
    add(O, "Pledged or encumbered, % of promoter holding", "own_pledge_pct", "pct2", f"quarter to {ow_q}" if ow_q else "",
        "shareholding")
    add(O, "FPI holding, change over a year", "own_fpi_chg_1y", "pts", f"{ow_ya} to {ow_q}" if ow_ya else "", "shareholding")
    add(O, "Mutual fund holding, change over a year", "own_mf_chg_1y", "pts", f"{ow_ya} to {ow_q}" if ow_ya else "",
        "shareholding")
    if "Widely held" in ow:
        rows[:] = [r for r in rows if not (r.group == O and "romoter" in r.label)]
    ow_notes = [x for x in re.split(r"(?<=\.) (?=[A-Z])", ow) if x.startswith(
        ("Ownership: facts", "Quarter to", "Widely held", "Pledged or encumbered", "Total shares", "Change against",
         "Change not available", "Pledge change", "No usable"))]
    if ow_notes:
        notes[O] = ow_notes
    # 8. management say-do (promises from earnings call transcripts against filed figures)
    sd = text.get("say_do", "")
    SD = "Management say-do"
    sd_counts = _find(sd, r"Say-do counts: ([^(]+) \(")
    sd_from = _find(sd, r"Say-do counts: [^(]+ \(([^)]+)\)")
    rows.append(Row(SD, "Promises by status", sd_counts or missing("earnings call transcripts"), sd_from or "", ()))
    x = feat("md_promises_met_share")
    sd_few = _find(sd, r"Say-do score: (too few checkable promises \([^)]*\))")
    rows.append(Row(SD, "Promises met / (met + missed)", FMT["pct"](x) if x is not None else
                    f"{NA} ({sd_few})" if sd_few else missing("earnings call transcripts"),
                    _find(sd, r"Say-do score: met / \(met \+ missed\) = (\d+ / \d+)") or "" if x is not None else "",
                    ("md_promises_met_share",), "pct"))
    if sd and "Promise 1," in sd:
        notes[SD] = [LABEL_SD]
    tables = {"Value range": whatif_tables(rvt), "Business mix": segment_table(bm) + region_table(bm),
              W: cash_table(ca), SD: say_do_table(sd), "Compared to what": cw_tables(feat)}
    cw = text.get("compared_to_what", "")
    cw_notes = [x for x in re.split(r"(?<=\.) (?=[A-Z0-9])", cw)
                if x.startswith(("No sector basket", "1-year closes used")) or "not enough history" in x
                or "no benchmark close" in x]
    basket = _find(cw, r"Against the ((?:(?!Against the ).)+? basket \(\d+ Nifty 100 members)")
    if basket:
        cw_notes.insert(0, f"Sector basket: {basket}, equal weight, this stock left out).")
    if cw_notes:
        notes["Compared to what"] = cw_notes

    header = [("Symbol", state["symbol"]), ("Stock type", st), ("As of", str(as_of)),
              ("Latest price", f"Rs {px.group(1)} on {px.group(2)}" if px else missing("price")),
              ("Data grade", f"{v.data_grade.value} (prices {v.price_grade.value if v.price_grade else NA}, fundamentals "
                             f"{v.fundamentals_grade.value if v.fundamentals_grade else NA})"), ("Engine commit", version)]
    adj = state["grades"].adjusted if state.get("grades") is not None else []
    if adj:
        header.append(("Prices adjusted for", "; ".join(adj)))
    verdict = []
    for h in v.horizons:
        head = (f"No call (confidence {h.confidence:.2f})." if h.call == Call.NO_CALL
                else f"Call: {h.call.value}, confidence {h.confidence:.2f}.")
        verdict.append((h.horizon.value, head, list(h.reasons)))
    if v.refused_reason:
        verdict = [("all", f"No call. Refused: {v.refused_reason}", [])]

    from smt.analysts import DESKS

    order = {u: i for i, u in enumerate(DESKS)}
    desks = []
    position = [(r.analyst_id, r.finding) for r in state.get("reports", []) if r.unit == "portfolio"
                and r.finding != "not held"]
    for d in sorted(state.get("desk_reports", []), key=lambda d: order.get(d.unit, len(order))):
        if d.unit == "portfolio":
            continue  # shown in "Your position" when held, else not at all
        desks.append({"unit": d.unit, "views": d.views, "notes": d.notes, "conflicts": d.conflicts,
                      "analysts": [r for r in state.get("reports", []) if r.unit == d.unit]})

    sources, seen = [], set()
    for r in state.get("reports", []):
        for e in r.evidence:
            if e.id not in seen:
                seen.add(e.id)
                sources.append(f"{e.source_type}: {e.ref} (as of {e.as_of})")
    for f in facts or []:
        sources.append(f"annual report fact: {f['item']} {_cr(f['value'])} for {f['fiscal_year_end']}, page {f['page']}, "
                       f"published {f['published_at']:%Y-%m-%d}" + (f", {f['extractor']}" if f.get("extractor") else ""))
    rvw = state.get("review")
    checks = {"veto": [], "results": [], "analysts": [], "flags": []}
    first = v.horizons[0].reasons[0] if v.horizons and v.horizons[0].reasons else ""
    if first.startswith("review veto:"):
        checks["veto"].append(first)
    if rvw is not None:
        checks["results"] = [f"{c.status.upper()}: {c.text}" for c in rvw.lines()]
    for r in state.get("reports", []):
        for m in CHECK_LINE.finditer(r.finding):
            checks["analysts"].append(f"{r.analyst_id}: {m.group(0)}")
    flag = re.compile(r"stale|more than \d+ days|not loaded|not filed|missing|not found|no price", re.I)
    for g in dict.fromkeys(g for r in state.get("reports", []) for g in r.could_not_check):
        if flag.search(g):
            checks["flags"].append(g)
    page = Page(state["symbol"], as_of, header, verdict, rows, desks, list(v.not_checked) or ["nothing listed"],
                sources or ["none"], FOOTER.format(v.weights_version or "none"), notes, checks,
                dict(rvw.set_aside) if rvw is not None else {}, list(v.grade_reasons),
                [(r.dataset, r.detail, r.status, r.reason) for r in (state["grades"].table if state.get("grades") else [])],
                position, tables)
    if v.horizons and not v.refused_reason:
        from smt.committees import committees
        page.committees = committees(state)
    return page


# ---------------------------------------------------------------- rendering

def _views(views) -> str:
    return "; ".join(f"{x.horizon.value} {x.direction.value}" + (f" (strength {x.strength:.2f}, confidence "
                                                                   f"{x.confidence:.2f})" if x.direction.value != "neutral"
                                                                   else "") for x in views)


def to_markdown(p: Page) -> str:
    n = iter(range(1, 20))
    out = [f"# {p.symbol}: stock report, {p.as_of}", "", f"## {next(n)}. Header", ""]
    for k, v in p.header:
        out.append(f"- **{k}:** {v}")
        if k == "Data grade":
            out += [f"  - {x}" for x in p.grade_reasons]
    out += ["", f"## {next(n)}. Verdict", ""]
    if p.committees:
        from smt.committees import call_text, lines as c_lines
        out += ["### Verdict by horizon", "", f"_{COMMITTEE_NOTE}_", ""]
        for c in p.committees:
            out += [f"#### {c.horizon.capitalize()} ({c.span}): {call_text(c)}", ""]
            for head, items in c_lines(c):
                out += [f"**{head}:**"] + [f"- {x}" for x in items] + [""]
    else:
        for h, head, reasons in p.verdict:
            out.append(f"**{h}:** {head}")
            out += [f"- {r}" for r in reasons]
            out.append("")
    out += [f"## {next(n)}. Checks", ""]
    for title, key in CHECK_PARTS:
        items = p.checks.get(key, [])
        if key == "veto" and not items:
            items = ["no review veto"]
        out += [f"**{title}**", ""] + ([f"- {x}" for x in items] or ["- none"]) + [""]
    if p.position:
        out += [f"## {next(n)}. Your position", ""]
        for aid, text in p.position:
            out += [f"**{aid}:** {text}", ""]
    out += [f"## {next(n)}. Key numbers", ""]
    for g in GROUPS:
        rows = [r for r in p.rows if r.group == g]
        out += [f"### {g}", ""]
        if g in INTRO:
            out += [f"**{INTRO[g]}**", ""]
        if rows:
            out += ["| Figure | Value | Basis |", "|---|---|---|"]
            out += [f"| {r.label} | {r.value} | {r.basis or '-'} |" for r in rows]
        elif not p.tables.get(g):
            out.append("None for this stock type.")
        for head, trs in p.tables.get(g, []):
            out += ["", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
            out += ["| " + " | ".join(r) + " |" for r in trs]
        out += [f"\n_{n}_" for n in p.notes.get(g, [])]
        out.append("")
    out += [f"## {next(n)}. Desks and analysts", ""]
    for d in p.desks:
        out += [f"### Desk: {d['unit']}", "", f"Desk views: {_views(d['views'])}", ""] + [f"- {n}" for n in d["notes"]]
        out.append("")
        for c in d["conflicts"]:
            out.append(f"- Conflict ({c.horizon.value}): positive {', '.join(c.positive)}; negative {', '.join(c.negative)}")
        for a in d["analysts"]:
            mark = f" ({NO_SOURCE}: {p.set_aside[a.analyst_id]}; views set aside)" if a.analyst_id in p.set_aside else ""
            out += [f"#### {a.analyst_id}{mark}", "", a.finding, "", f"Views: {_views(a.views)}", ""]
    out += [f"## {next(n)}. Not checked", ""] + [f"- {x}" for x in p.not_checked]
    out += ["", f"## {next(n)}. Data", ""]
    if p.data:
        out += ["| Dataset | What is loaded | Status | Why |", "|---|---|---|---|"]
        out += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in p.data]
    else:
        out.append("No freshness table (no data lake).")
    out += ["", f"## {next(n)}. Sources", ""] + [f"- {x}" for x in p.sources]
    from smt.review_llm import TITLE, lines as ca_lines  # last, so the section numbers above stay as they were
    out += ["", f"## {next(n)}. {TITLE}", ""] + ca_lines(p.case_against)
    out += ["", "---", "", p.footer, ""]
    return "\n".join(out)


CSS = """body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;max-width:960px;margin:0 auto;padding:16px;
color:#1d1d1f;background:#fff;line-height:1.5}h1{font-size:1.6em}h2{border-bottom:1px solid #ddd;padding-bottom:4px;
margin-top:1.6em}table{border-collapse:collapse;width:100%;margin:8px 0}td,th{border:1px solid #ddd;padding:6px 8px;
text-align:left;vertical-align:top}th{background:#f4f4f6}.na{color:#9a4b00}.call{font-weight:600}.muted{color:#666}
p.finding{white-space:pre-wrap}@media (prefers-color-scheme:dark){body{background:#151517;color:#e8e8ea}
th{background:#26262a}td,th{border-color:#3a3a40}h2{border-color:#3a3a40}.muted{color:#aaa}}"""


def to_html(p: Page) -> str:
    e = html.escape
    n = iter(range(1, 20))
    out = ["<!doctype html><html lang='en'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width, initial-scale=1'>",
           f"<title>{e(p.symbol)} stock report {p.as_of}</title><style>{CSS}</style></head><body>",
           f"<h1>{e(p.symbol)}: stock report, {p.as_of}</h1>", f"<h2>{next(n)}. Header</h2><table>"]
    for k, v in p.header:
        extra = ("<ul>" + "".join(f"<li>{e(x)}</li>" for x in p.grade_reasons) + "</ul>") if k == "Data grade" else ""
        out.append(f"<tr><th>{e(k)}</th><td>{e(v)}{extra}</td></tr>")
    out += ["</table>", f"<h2>{next(n)}. Verdict</h2>"]
    if p.committees:
        from smt.committees import call_text, lines as c_lines
        out += ["<h3>Verdict by horizon</h3>", f"<p class='muted'><em>{e(COMMITTEE_NOTE)}</em></p>"]
        for c in p.committees:
            out.append(f"<h4 class='call'>{e(c.horizon.capitalize())} ({e(c.span)}): {e(call_text(c))}</h4>")
            for head, items in c_lines(c):
                out.append(f"<p><strong>{e(head)}:</strong></p><ul>" + "".join(f"<li>{e(x)}</li>" for x in items)
                           + "</ul>")
    else:
        for h, head, reasons in p.verdict:
            out.append(f"<p class='call'>{e(h)}: {e(head)}</p><ul>" + "".join(f"<li>{e(r)}</li>" for r in reasons)
                       + "</ul>")
    out.append(f"<h2>{next(n)}. Checks</h2>")
    for title, key in CHECK_PARTS:
        items = p.checks.get(key, [])
        if key == "veto" and not items:
            items = ["no review veto"]
        lis = "".join((NA_LI if x.startswith(("FAIL", "review veto")) else "<li>") + e(x) + "</li>" for x in items)
        out.append(f"<h3>{e(title)}</h3><ul>" + (lis or "<li>none</li>") + "</ul>")
    if p.position:
        out.append(f"<h2>{next(n)}. Your position</h2>")
        out += [f"<p><strong>{e(aid)}:</strong> {e(text)}</p>" for aid, text in p.position]
    out.append(f"<h2>{next(n)}. Key numbers</h2>")
    for g in GROUPS:
        rows = [r for r in p.rows if r.group == g]
        out.append(f"<h3>{e(g)}</h3>")
        if g in INTRO:
            out.append(f"<p><strong>{e(INTRO[g])}</strong></p>")
        if rows:
            out.append("<table><tr><th>Figure</th><th>Value</th><th>Basis</th></tr>")
            for r in rows:
                cls = " class='na'" if r.value.startswith(NA) else ""
                out.append(f"<tr><td>{e(r.label)}</td><td{cls}>{e(r.value)}</td><td>{e(r.basis or '-')}</td></tr>")
            out.append("</table>")
        elif not p.tables.get(g):
            out.append("<p class='muted'>None for this stock type.</p>")
        for head, trs in p.tables.get(g, []):
            out.append("<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>" + "".join(
                "<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in trs) + "</table>")
        out += [f"<p class='muted'><em>{e(n)}</em></p>" for n in p.notes.get(g, [])]
    out.append(f"<h2>{next(n)}. Desks and analysts</h2>")
    for d in p.desks:
        out += [f"<h3>Desk: {e(d['unit'])}</h3>", f"<p>Desk views: {e(_views(d['views']))}</p>"]
        out += [f"<p class='muted'>{e(n)}</p>" for n in d["notes"]]
        for c in d["conflicts"]:
            out.append(f"<p>Conflict ({e(c.horizon.value)}): positive {e(', '.join(c.positive))}; negative "
                       f"{e(', '.join(c.negative))}</p>")
        for a in d["analysts"]:
            mark = f" ({NO_SOURCE}: {p.set_aside[a.analyst_id]}; views set aside)" if a.analyst_id in p.set_aside else ""
            out += [f"<h4>{e(a.analyst_id + mark)}</h4>", f"<p class='finding'>{e(a.finding)}</p>",
                    f"<p class='muted'>Views: {e(_views(a.views))}</p>"]
    out += [f"<h2>{next(n)}. Not checked</h2><ul>"] + [f"<li>{e(x)}</li>" for x in p.not_checked] + ["</ul>"]
    out.append(f"<h2>{next(n)}. Data</h2>")
    if p.data:
        out.append("<table><tr><th>Dataset</th><th>What is loaded</th><th>Status</th><th>Why</th></tr>" + "".join(
            f"<tr><td>{e(a)}</td><td>{e(b)}</td><td{' class=' + chr(39) + 'na' + chr(39) if c != 'fresh' else ''}>"
            f"{e(c)}</td><td>{e(d)}</td></tr>" for a, b, c, d in p.data) + "</table>")
    else:
        out.append("<p class='muted'>No freshness table (no data lake).</p>")
    out += [f"<h2>{next(n)}. Sources</h2><ul>"] + [f"<li>{e(x)}</li>" for x in p.sources] + ["</ul>"]
    from smt.review_llm import TITLE, lines as ca_lines
    out.append(f"<h2>{next(n)}. {e(TITLE)}</h2>")
    out += [f"<li>{e(x[2:])}</li>" if x.startswith("- ") else f"<p>{e(x)}</p>" for x in ca_lines(p.case_against)]
    out += [f"<hr><p class='muted'>{e(p.footer)}</p></body></html>"]
    return "\n".join(out)


FILING_QUOTE = re.compile(r"“[^”]*”")  # a company's own words from a filing, checked word for word (one_offs.short_quote)
# fixed disclaimers that name a banned word only to deny it (owner's wording, 16 Dec 2026); matched exactly
DISCLAIMERS = ("Screen, not a recommendation.",)


def check_words(text: str) -> None:
    """Verdict words never appear in the engine's own text. A filing quote in curly quotes is left out of the check:
    it is the company's wording (e.g. a P&L line "Fair value change of put option liability"), not ours."""
    text = FILING_QUOTE.sub(lambda m: "“" + "x" * (len(m.group(0)) - 2) + "”", text)
    for d in DISCLAIMERS:
        text = text.replace(d, "x" * len(d))
    m = BANNED.search(text)
    if m:
        raise ValueError(f"banned word on the page: {m.group(0)!r} near {text[max(0, m.start() - 60):m.end() + 60]!r}")


def write(p: Page, folder: Path = REPORTS_DIR) -> tuple[Path, Path, str]:
    md, ht = to_markdown(p), to_html(p)
    check_words(md)
    check_words(ht)
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{p.symbol}_{p.as_of}"
    pm, ph = folder / f"{stem}.md", folder / f"{stem}.html"
    _atomic(pm, md)
    _atomic(ph, ht)
    return pm, ph, md


def _atomic(path: Path, text: str) -> None:
    """Write to a temporary file and rename it: a reader never sees a half-written page."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


# ---------------------------------------------------------------- portfolio page

@dataclass
class PortfolioPage:
    as_of: date
    header: list[tuple[str, str]]
    rows: list[list[str]]  # holding, weight, risk share, sector, gain, data grade, short, mid, long
    sectors: list[tuple[str, str]]
    risk: list[tuple[str, str]]
    limits: list[str]
    not_covered: list[str]
    footer: str
    by_horizon: list[list[str]] = field(default_factory=list)  # holding, horizon, call, top risk (committees)


PF_COLS = ["Holding", "Weight", "Risk share", "Sector", "Gain", "1-year excess vs Nifty 50", "Data grade", "Short",
           "Mid", "Long"]


def build_portfolio_page(book, runs: list[tuple], version: str) -> PortfolioPage:
    """runs: (holding, state, store) for every holding, one engine run each. Numbers come only from the features
    and reports of those runs."""
    def feat(store, iid, as_of, name, text=False):
        got = store.get_feature_asof(iid, name, as_of)
        return None if got is None else (got["text_value"] if text else got["value"])

    as_of = runs[0][1]["as_of"] if runs else book.holdings_date
    rows, level, weights_version, by_horizon = [], None, "none", []
    for h, state, store in runs:
        v = state["verdict"]
        weights_version = v.weights_version or weights_version
        w, rs = feat(store, h.iid, as_of, "pf_weight"), feat(store, h.iid, as_of, "pf_risk_share")
        g, sec = feat(store, h.iid, as_of, "pf_gain_pct"), feat(store, h.iid, as_of, "pf_sector", text=True)
        grade = (f"{v.data_grade.value} (prices {v.price_grade.value if v.price_grade else NA}, fundamentals "
                 f"{v.fundamentals_grade.value if v.fundamentals_grade else NA})")
        calls = ([x.call.value.replace("_", " ") for x in v.horizons] if v.horizons
                 else ["refused: data grade C"] * 3)
        ex = feat(store, h.iid, as_of, "cw_nifty_excess_1y")  # compared_to_what: past prices, dividend basis not verified
        rows.append([h.symbol, FMT["pct"](w) if w is not None else NA, FMT["pct"](rs) if rs is not None else NA,
                     sec or NA, FMT["spct"](g) if g is not None else NA, FMT["spct"](ex) if ex is not None else NA,
                     grade] + calls)
        if level is None and w is not None:
            level = (h, state, store)
        if v.horizons and not v.refused_reason:
            from smt.committees import call_text, committees
            for c in committees(state):
                by_horizon.append([h.symbol, f"{c.horizon} ({c.span})", call_text(c),
                                   c.risks[0] if c.risks else "none"])
        else:
            by_horizon.append([h.symbol, "all", "refused: " + (v.refused_reason or "no verdict"), "not checked"])
    sectors, risk, limits, not_covered = [], [], [], []
    if level is not None:
        h, state, store = level
        names = dict.fromkeys(x.sector or "sector not known" for x in book.covered)
        sectors = [(k, FMT["pct"](x)) for k in names if (x := feat(store, h.iid, as_of, f"pf_sector_w:{k}")) is not None]
        sectors.sort(key=lambda kv: -float(kv[1].rstrip("%")))
        for label, name, fmt in (("Portfolio volatility (a year)", "pf_port_vol", "pct"),
                                 ("Nifty 50 volatility (a year)", "pf_nifty_vol", "pct"),
                                 ("Portfolio beta to the Nifty 50", "pf_port_beta", "r2"),
                                 ("Top five holdings together", "pf_top5_share", "pct")):
            x = feat(store, h.iid, as_of, name)
            risk.append((label, FMT[fmt](x) if x is not None else NA))
        reps = {r.analyst_id: r for r in state["reports"]}
        ps, ov = reps.get("position_size"), reps.get("overlap")
        for sent in re.split(r"(?<=\.) (?=[A-Z])", ps.finding if ps else ""):
            if sent.startswith(("Limit breached", "No limit breached", "Sector limit check covers")):
                limits.append(sent)
            if sent.startswith("Not covered"):
                not_covered.append(sent)
        if ov is not None and "not computed" in ov.finding.lower():
            risk.append(("Note", ov.finding))
    header = [("Account", book.account), ("As of", str(as_of)), ("Holdings date", str(book.holdings_date)),
              ("Prices", (f"latest closes {min(x.close_date for x in book.covered)} to "
                          f"{max(x.close_date for x in book.covered)}") if book.covered else NA),
              ("Holdings", str(len(book.covered) + len(book.not_covered))), ("Covered by stored prices",
                                                                            str(len(book.covered))),
              ("Engine commit", version)]
    return PortfolioPage(as_of, header, rows, sectors or [("all", NA)], risk or [("Risk", NA)],
                         limits or [NA], not_covered or ["none"], FOOTER.format(weights_version), by_horizon)


PF_SECTIONS = ["Header", "Holdings", "Sector weights", "Risk", "Limits", "Not covered", "Verdict by horizon"]
PF_HCOLS = ["Holding", "Horizon", "Call", "Top risk"]


def portfolio_markdown(p: PortfolioPage) -> str:
    out = [f"# Portfolio report, {p.as_of}", "", "## 1. Header", ""] + [f"- **{k}:** {v}" for k, v in p.header]
    out += ["", "## 2. Holdings", "", "| " + " | ".join(PF_COLS) + " |", "|" + "---|" * len(PF_COLS)]
    out += ["| " + " | ".join(r) + " |" for r in p.rows]
    out += ["", "## 3. Sector weights", "", "| Sector | Weight |", "|---|---|"] + [f"| {a} | {b} |" for a, b in p.sectors]
    out += ["", "## 4. Risk", ""] + [f"- **{a}:** {b}" for a, b in p.risk]
    out += ["", "## 5. Limits", "", "Limits are owner settings, starting values (single stock 10%, single sector 30%, "
            "top five 50%)."] + [f"- {x}" for x in p.limits]
    out += ["", "## 6. Not covered", ""] + [f"- {x}" for x in p.not_covered]
    out += ["", "## 7. Verdict by horizon", "", f"_{COMMITTEE_NOTE}_", "", "| " + " | ".join(PF_HCOLS) + " |",
            "|" + "---|" * len(PF_HCOLS)] + ["| " + " | ".join(r) + " |" for r in p.by_horizon]
    out += ["", "---", "", p.footer, ""]
    return "\n".join(out)


def portfolio_html(p: PortfolioPage) -> str:
    e = html.escape
    out = ["<!doctype html><html lang='en'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width, initial-scale=1'>",
           f"<title>Portfolio report {p.as_of}</title><style>{CSS}</style></head><body>",
           f"<h1>Portfolio report, {p.as_of}</h1>", "<h2>1. Header</h2><table>"]
    out += [f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in p.header] + ["</table>"]
    out += ["<h2>2. Holdings</h2><table><tr>" + "".join(f"<th>{e(c)}</th>" for c in PF_COLS) + "</tr>"]
    out += ["<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in p.rows] + ["</table>"]
    out += ["<h2>3. Sector weights</h2><table><tr><th>Sector</th><th>Weight</th></tr>"]
    out += [f"<tr><td>{e(a)}</td><td>{e(b)}</td></tr>" for a, b in p.sectors] + ["</table>"]
    out += ["<h2>4. Risk</h2><table>"] + [f"<tr><th>{e(a)}</th><td>{e(b)}</td></tr>" for a, b in p.risk] + ["</table>"]
    out += ["<h2>5. Limits</h2><p class='muted'>Limits are owner settings, starting values (single stock 10%, single "
            "sector 30%, top five 50%).</p><ul>"] + [f"<li>{e(x)}</li>" for x in p.limits] + ["</ul>"]
    out += ["<h2>6. Not covered</h2><ul>"] + [f"<li>{e(x)}</li>" for x in p.not_covered] + ["</ul>"]
    out += ["<h2>7. Verdict by horizon</h2>", f"<p class='muted'><em>{e(COMMITTEE_NOTE)}</em></p><table><tr>"
            + "".join(f"<th>{e(c)}</th>" for c in PF_HCOLS) + "</tr>"]
    out += ["<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in p.by_horizon] + ["</table>"]
    out += [f"<hr><p class='muted'>{e(p.footer)}</p></body></html>"]
    return "\n".join(out)


def write_portfolio(p: PortfolioPage, folder: Path = REPORTS_DIR) -> tuple[Path, Path, str]:
    md, ht = portfolio_markdown(p), portfolio_html(p)
    check_words(md)
    check_words(ht)
    folder.mkdir(parents=True, exist_ok=True)
    pm, ph = folder / f"portfolio_{p.as_of}.md", folder / f"portfolio_{p.as_of}.html"
    _atomic(pm, md)
    _atomic(ph, ht)
    return pm, ph, md


def make_portfolio_report(as_of: date, lake_path: str = "data/lake", folder: Path = REPORTS_DIR):
    from smt.analysts.portfolio import get_book
    from smt.calls import code_version
    from smt.data.lake import Lake
    from smt.graph import run
    from smt.store import FeatureStore

    lake = Lake(lake_path)
    book = get_book(lake, as_of)
    if book is None:
        raise SystemExit("no stored holdings for the account in the settings file")
    runs = []
    for h in book.covered + book.not_covered:
        store = FeatureStore()
        runs.append((h, run(h.symbol, as_of, store, lake=lake, instrument_id=h.iid), store))
    return write_portfolio(build_portfolio_page(book, runs, code_version()), folder)


# ---------------------------------------------------------------- command

NOT_ASKED = "not asked for on this run (python -m smt.report SYMBOL --case-against runs the three LLM reviewers)"


def fact_order(r: dict) -> tuple:
    """A full order for the Sources lines: item, year, then page, value and every other field (several regions of one
    year used to tie, so the same page came out in a different order run to run)."""
    return (r["item"], r["fiscal_year_end"], str(r.get("page")), str(r.get("value")),
            tuple((k, str(r[k])) for k in sorted(r)))


def source_facts(lake, iid: str, as_of: date) -> list[dict]:
    """Every usable annual report row known at as_of, in a fixed order, for the Sources list. (facts_asof keeps one row
    per item and year, which dropped all but one region or one-off item, a different one each run.)"""
    from smt.analysts import adjustments as adj
    from smt.data.financials import market_close_utc
    from smt.sources.owner_review import current_facts

    rows = current_facts(lake, iid, market_close_utc(as_of)) if lake.has("report_facts") else []
    return sorted((r for r in rows if adj.usable(r)), key=fact_order)


def make_report(symbol: str, as_of: date, lake_path: str = "data/lake", folder: Path = REPORTS_DIR, llm=None):
    return write(build_report(symbol, as_of, lake_path, llm), folder)


def build_report(symbol: str, as_of: date, lake_path: str = "data/lake", llm=None) -> Page:
    """The engine run and the page, nothing written (make_report writes it; the web app's dry run only builds it)."""
    from smt.calls import code_version
    from smt.data.lake import Lake
    from smt.data.members import symbol_to_isin
    from smt.graph import run
    from smt.store import FeatureStore

    lake = Lake(lake_path)
    iid = symbol_to_isin(lake).get(symbol.upper())
    if iid is None:
        raise SystemExit(f"{symbol}: not in the loaded member lists, so no instrument id")
    store = FeatureStore()
    state = run(symbol, as_of, store, lake=lake, instrument_id=iid)
    facts = source_facts(lake, iid, as_of)
    page = build_page(state, store, code_version(), facts)
    from smt.review import case_against
    page.case_against = case_against(page, state.get("review"), llm, NOT_ASKED)
    return page


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="smt.report", description="Run the engine for one stock and write a report page.")
    p.add_argument("symbol", nargs="?")
    p.add_argument("--portfolio", action="store_true", help="one page for all holdings instead of one stock")
    p.add_argument("--as-of", type=date.fromisoformat, default=None, help="default: today (India time)")
    p.add_argument("--case-against", action="store_true",
                   help="also run the three LLM reviewers (bear advocate, contradiction finder, pre-mortem); "
                        "SMT_LLM_DRY_RUN=1 prints the token estimate only")
    a = p.parse_args(argv)
    as_of = a.as_of or datetime.now(IST).date()
    if a.portfolio == bool(a.symbol):
        p.error("give a SYMBOL or --portfolio")
    llm = None
    if a.case_against:
        import os

        from dotenv import load_dotenv

        from smt.llm import ClaudeClient
        from smt.store import FeatureStore
        load_dotenv(".env")
        llm = ClaudeClient(FeatureStore(os.environ.get("SMT_DB_PATH", "data/smt.duckdb")))
    pm, ph, md = make_portfolio_report(as_of) if a.portfolio else make_report(a.symbol, as_of, llm=llm)
    print(md)
    print(f"Wrote {pm} and {ph}")
    if llm is not None:
        print(f"LLM reviewers: tokens used this run {llm.run_tokens:,}; cache hits {llm.cache_hits}; dry run estimate "
              f"{llm.dry_run_tokens:,}")


if __name__ == "__main__":
    main()
