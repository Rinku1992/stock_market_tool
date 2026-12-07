"""Quarterly results files (XBRL) that the owner downloads BY HAND from NSE.

Handles both formats seen so far (checked on Reliance files, Nov 2026):
- older "Financial Results" filings (BSE taxonomy, up to quarter ended Dec 2024): P&L only.
- newer "Integrated Filing - Financials" (SEBI taxonomy): P&L, balance sheet and cash flow.

Values in these files are already absolute rupees (the "decimals" attribute only says they
were rounded to crores), which matches our data contract.

Trap in the older format: year-to-date contexts (ids starting "Four") carry the QUARTER's dates
although the values are year-to-date. We set their start to the financial year start.

The financials dataset keeps only plain (non-segment) facts. Segment names go to filing_segments (for the stock type
router). Segment VALUES (revenue, result, assets, liabilities per reportable segment) go to their own dataset,
segment_values, read by parse_segment_values (7 Dec 2026); the plain reader is not changed by it.
"""

import re

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
UTC = timezone.utc


class ResultsFileError(ValueError):
    pass


# Our canonical names for the line items analysts use. Everything else is stored as "xbrl:<Tag>".
CANONICAL = {
    # P&L
    "RevenueFromOperations": ("pl", "revenue"),
    "OtherIncome": ("pl", "other_income"),
    "Income": ("pl", "total_income"),
    "Expenses": ("pl", "total_expenses"),
    "EmployeeBenefitExpense": ("pl", "employee_cost"),
    "FinanceCosts": ("pl", "finance_costs"),
    "InterestEarned": ("pl", "interest_income"),  # lenders
    "ImpairmentOnFinancialInstruments": ("pl", "credit_cost"),  # lenders
    "DepreciationDepletionAndAmortisationExpense": ("pl", "depreciation"),
    "ProfitBeforeExceptionalItemsAndTax": ("pl", "pbt_before_exceptional"),
    "ExceptionalItemsBeforeTax": ("pl", "exceptional_items"),
    "ProfitBeforeTax": ("pl", "pbt"),
    "TaxExpense": ("pl", "tax"),
    "ProfitLossForPeriod": ("pl", "net_profit"),
    "ProfitOrLossAttributableToOwnersOfParent": ("pl", "net_profit_owners"),
    "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations": ("pl", "eps_basic"),
    "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations": ("pl", "eps_diluted"),
    "PaidUpValueOfEquityShareCapital": ("pl", "paid_up_capital"),
    "FaceValueOfEquityShareCapital": ("pl", "face_value"),
    # Balance sheet
    "Assets": ("bs", "total_assets"),
    "CurrentAssets": ("bs", "current_assets"),
    "CurrentLiabilities": ("bs", "current_liabilities"),
    "Inventories": ("bs", "inventories"),
    "TradeReceivablesCurrent": ("bs", "trade_receivables"),
    "TradePayablesCurrent": ("bs", "trade_payables"),
    "CashAndCashEquivalents": ("bs", "cash"),
    "CurrentInvestments": ("bs", "current_investments"),
    "PropertyPlantAndEquipment": ("bs", "ppe"),
    "CapitalWorkInProgress": ("bs", "cwip"),
    "Equity": ("bs", "equity"),
    "EquityShareCapital": ("bs", "share_capital"),
    "BankBalanceOtherThanCashAndCashEquivalents": ("bs", "other_bank_balances"),
    "EquityAttributableToOwnersOfParent": ("bs", "equity_owners"),
    "NonControllingInterest": ("bs", "minority_interest"),
    "BorrowingsNoncurrent": ("bs", "borrowings_noncurrent"),
    "BorrowingsCurrent": ("bs", "borrowings_current"),
    # Lenders (NBFC results taxonomy, checked on M&MFIN files, Nov 2026)
    "Loans": ("bs", "loans"),
    "Borrowings": ("bs", "borrowings_other_than_debt_securities"),
    "DebtSecurities": ("bs", "debt_securities"),
    "Deposits": ("bs", "deposits"),
    "SubordinatedLiabilities": ("bs", "subordinated_liabilities"),
    # Cash flow
    "CashFlowsFromUsedInOperatingActivities": ("cf", "cfo"),
    "CashFlowsFromUsedInInvestingActivities": ("cf", "cfi"),
    "CashFlowsFromUsedInFinancingActivities": ("cf", "cff"),
    "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities": ("cf", "capex"),
    "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities": ("cf", "capex_intangibles"),
    "DividendsPaidClassifiedAsFinancingActivities": ("cf", "dividends_paid"),
    "InterestPaidClassifiedAsFinancingActivities": ("cf", "interest_paid"),
}
_CF_HINTS = ("CashFlow", "ClassifiedAs", "AdjustmentsFor", "Proceeds", "Payments", "Repayments")


@dataclass
class Fact:
    tag: str
    start: date | None  # None for a balance-sheet (instant) value
    end: date
    value: float


@dataclass
class ResultsFile:
    symbol: str
    isin: str | None
    consolidated: bool
    fy_start: date
    period_end: date
    board_end_ist: datetime | None
    facts: list[Fact] = field(default_factory=list)
    segments: list[str] = field(default_factory=list)  # names of reportable segments


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_results_xbrl(payload: bytes) -> ResultsFile:
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as e:
        raise ResultsFileError(f"not a valid XML file: {e}") from e
    if _local(root.tag) != "xbrl":
        raise ResultsFileError("not an XBRL file")

    contexts: dict[str, tuple[date | None, date, bool]] = {}  # id -> (start, end, has_dimensions)
    for e in root:
        if _local(e.tag) != "context":
            continue
        per = e.find(".//{*}period")
        s, en, inst = per.find("{*}startDate"), per.find("{*}endDate"), per.find("{*}instant")
        # a breakdown (segment, or a split of "other" lines) has a segment or scenario part: skip those facts
        dims = any(_local(m.tag) in ("segment", "scenario", "explicitMember", "typedMember") for m in e.iter())
        start = date.fromisoformat(s.text.strip()) if s is not None else None
        end = date.fromisoformat((en if en is not None else inst).text.strip())
        contexts[e.get("id")] = (start, end, dims)

    text: dict[str, str] = {}
    raw: list[tuple[str, str, str]] = []  # (tag, context id, text)
    segments: set[str] = set()
    for e in root:
        c = e.get("contextRef")
        if _local(e.tag) == "DescriptionOfReportableSegment" and (e.text or "").strip():
            segments.add(" ".join(e.text.split()))  # a name: kept even though its context is a breakdown
        if not c or c not in contexts or contexts[c][2]:
            continue
        tag, val = _local(e.tag), (e.text or "").strip()
        if e.get("unitRef"):
            raw.append((tag, c, val))
        else:
            text.setdefault(tag, val)

    for need in ("Symbol", "NatureOfReportStandaloneConsolidated", "DateOfStartOfFinancialYear", "DateOfEndOfReportingPeriod"):
        if need not in text:
            raise ResultsFileError(f"missing {need}: this does not look like an NSE results file")
    fy_start = date.fromisoformat(text["DateOfStartOfFinancialYear"])
    board_end = None
    if text.get("DateOfEndOfBoardMeeting") and text.get("EndTimeOfBoardMeeting"):
        board_end = datetime.fromisoformat(f"{text['DateOfEndOfBoardMeeting']}T{text['EndTimeOfBoardMeeting']}").replace(tzinfo=IST)

    facts: dict[tuple[str, date | None, date], float] = {}
    for tag, c, val in raw:
        start, end, _ = contexts[c]
        if start is not None and c.startswith("Four") and start != fy_start:
            start = fy_start  # older format: year-to-date context carries the quarter's dates
        try:
            v = float(val)
        except ValueError:
            continue
        key = (tag, start, end)
        if key in facts and facts[key] != v:
            raise ResultsFileError(f"{tag} has two different values for the same period {start} to {end}")
        facts[key] = v
    return ResultsFile(
        symbol=text["Symbol"].strip().upper(), isin=(text.get("ISIN") or "").strip().upper() or None,
        consolidated=text["NatureOfReportStandaloneConsolidated"].strip().lower() == "consolidated",
        fy_start=fy_start, period_end=date.fromisoformat(text["DateOfEndOfReportingPeriod"]),
        board_end_ist=board_end, facts=[Fact(t, s, e, v) for (t, s, e), v in facts.items()],
        segments=sorted(segments),
    )


def period_type(start: date | None, end: date) -> str:
    if start is None:
        return "I"
    days = (end - start).days + 1
    return "Q" if days <= 100 else "H" if days <= 200 else "N" if days <= 290 else "A"


def statement_and_item(tag: str, instant: bool) -> tuple[str, str]:
    if tag in CANONICAL:
        return CANONICAL[tag]
    if instant:
        return "bs", f"xbrl:{tag}"
    return ("cf" if any(h in tag for h in _CF_HINTS) else "pl"), f"xbrl:{tag}"


class NseResultsXbrlFile:
    """A results XBRL file saved by hand, stored in the financials dataset."""

    name = "nse_manual_file"
    dataset = "financials"
    raw_ext = "xml"

    def __init__(self, path, isin: str | None = None, broadcast_ist: datetime | None = None) -> None:
        self.path = path
        self.isin = isin.upper() if isin else None
        self.broadcast_ist = broadcast_ist

    @property
    def context(self) -> dict:
        return {"file": str(self.path).rsplit("/", 1)[-1], "isin": self.isin,
                "broadcast_ist": self.broadcast_ist.isoformat() if self.broadcast_ist else None}

    def fetch(self) -> bytes:
        with open(self.path, "rb") as f:
            return f.read()

    def published_at(self, rf: ResultsFile) -> datetime:
        """When the market could first see these numbers: NSE broadcast time if given, else board meeting end."""
        times = [t for t in (self.broadcast_ist, rf.board_end_ist) if t is not None]
        if not times:
            raise ResultsFileError("no board meeting time in the file; pass the NSE broadcast time")
        return max(times).astimezone(UTC)

    def parse(self, payload: bytes) -> list[dict]:
        rf = parse_results_xbrl(payload)
        isin = rf.isin or self.isin
        if not isin:
            raise ResultsFileError(f"the file has no ISIN for {rf.symbol}; pass it with --isin")
        if rf.isin and self.isin and rf.isin != self.isin:
            raise ResultsFileError(f"ISIN in the file ({rf.isin}) differs from the one given ({self.isin})")
        published = self.published_at(rf)
        rows, seen = [], set()
        for f in rf.facts:
            statement, item = statement_and_item(f.tag, f.start is None)
            row = {"instrument_id": isin, "period_end": f.end, "period_type": period_type(f.start, f.end),
                   "statement": statement, "consolidated": rf.consolidated, "line_item": item, "value": f.value,
                   "published_at": published, "source_ref": f.tag}
            key = (row["period_end"], row["period_type"], statement, item)
            if key not in seen:  # a quarter-one year-to-date equals the quarter: keep one
                seen.add(key)
                rows.append(row)
        return rows


class NseResultsSegmentsFile(NseResultsXbrlFile):
    """The same results file, read for its segment names only (filing_segments dataset)."""

    dataset = "filing_segments"

    def parse(self, payload: bytes) -> list[dict]:
        rf = parse_results_xbrl(payload)
        isin = rf.isin or self.isin
        if not isin:
            raise ResultsFileError(f"the file has no ISIN for {rf.symbol}; pass it with --isin")
        published = self.published_at(rf)
        return [{"instrument_id": isin, "period_end": rf.period_end, "consolidated": rf.consolidated,
                 "segment_name": name, "published_at": published, "source_ref": None} for name in rf.segments]


# ---------------------------------------------------------------- segment values (segment_values dataset)

# The tags seen in TCS, TITAN and M&MFIN files (Nov 2026 to Sep 2026 quarters, checked 7 Dec 2026). A fact with one of
# these tags AND a segment member is one segment's value; the same tag with no member is the filed total.
SEGMENT_TAGS = {"SegmentRevenue": "revenue", "SegmentProfitLossBeforeTaxAndFinanceCosts": "result",
                "SegmentAssets": "assets", "SegmentLiabilities": "liabilities"}
INTER_SEGMENT_TAG = "InterSegmentRevenue"  # no member; filed by TITAN (0) and M&MFIN
UNALLOCATED = re.compile(r"un-?allocat|unallocable", re.I)  # a member with this name is not a reportable segment
RECONCILE_TOLERANCE = 0.005  # segment revenue less inter-segment within 0.5% of revenue from operations


@dataclass
class SegmentValue:
    segment: str
    line_kind: str  # segment / unallocated / inter_segment
    item: str
    start: date | None
    end: date
    value: float


def _segment_contexts(root, fy_start: date) -> dict[str, tuple[date | None, date, str | None]]:
    """context id -> (start, end, member) for contexts with exactly one explicit member on a segment axis, or none."""
    out = {}
    for e in root:
        if _local(e.tag) != "context":
            continue
        per = e.find(".//{*}period")
        s, en, inst = per.find("{*}startDate"), per.find("{*}endDate"), per.find("{*}instant")
        start = date.fromisoformat(s.text.strip()) if s is not None else None
        end = date.fromisoformat((en if en is not None else inst).text.strip())
        cid = e.get("id")
        if start is not None and cid.startswith("Four") and start != fy_start:
            start = fy_start  # older format: year-to-date context carries the quarter's dates (as for plain facts)
        mems = [m for m in e.iter() if _local(m.tag) in ("explicitMember", "typedMember")]
        if not mems:
            out[cid] = (start, end, None)
        elif len(mems) == 1 and "segment" in (mems[0].get("dimension") or "").lower():
            out[cid] = (start, end, (mems[0].text or "").strip().rsplit(":", 1)[-1])
    return out


UNALLOCATED_SUFFIX = re.compile(r"^(?P<base>.+?)\s*\((?:un-?allocated|unallocable)\)\s*$", re.I)


def unallocated_bases(names) -> frozenset[str]:
    """Base names of members filed as "<Name> (unallocated)", e.g. "corporate" from "Corporate (unallocated)"."""
    return frozenset(m["base"].strip().lower() for n in names if (m := UNALLOCATED_SUFFIX.match(n or "")))


def parse_segment_values(payload: bytes, known_unallocated: frozenset[str] = frozenset()
                         ) -> tuple[ResultsFile, list[SegmentValue], dict]:
    """(the plain results file, the segment values, reconciliation per period {(start, end): (ok, note)}).

    Unallocated rule (owner's decision, 7 Dec 2026): a member is the unallocated line if its name says "unallocated"
    (or "unallocable"), or if its name is "<Name>", the same company files "<Name> (unallocated)" in other periods
    (known_unallocated holds those base names, lower case), and the period only reconciles within 0.5% when "<Name>"
    is left out. Decided per period; balance sheet rows follow the quarter with the same end date.

    Assets or liabilities filed as 0 for every segment in a period are read as not reported (TCS files zeros there):
    they are not stored. A missing figure is missing, never zero."""
    rf = parse_results_xbrl(payload)
    root = ET.fromstring(payload)
    ctx = _segment_contexts(root, rf.fy_start)
    names: dict[str, str] = {}
    for e in root:
        c = e.get("contextRef")
        if _local(e.tag) == "DescriptionOfReportableSegment" and c in ctx and ctx[c][2] and (e.text or "").strip():
            name = " ".join(e.text.split())
            if names.setdefault(ctx[c][2], name) != name:
                raise ResultsFileError(f"segment member {ctx[c][2]} has two names: {names[ctx[c][2]]!r} and {name!r}")
    dup = {n for n in names.values() if list(names.values()).count(n) > 1}
    names = {m: (f"{n} ({m})" if n in dup else n) for m, n in names.items()}  # two members, one name: keep both apart
    vals: dict[tuple, SegmentValue] = {}
    for e in root:
        c, tag = e.get("contextRef"), _local(e.tag)
        if c not in ctx or not e.get("unitRef") or tag not in SEGMENT_TAGS and tag != INTER_SEGMENT_TAG:
            continue
        start, end, member = ctx[c]
        try:
            v = float((e.text or "").strip())
        except ValueError:
            continue
        if tag == INTER_SEGMENT_TAG:
            if member is None:
                sv = SegmentValue("(inter-segment)", "inter_segment", "revenue", start, end, v)
            else:
                continue
        elif member is None:
            continue  # the filed total: not stored, the reconciliation uses revenue from operations
        else:
            if member not in names:
                raise ResultsFileError(f"segment member {member} has no name in the file")
            name = names[member]
            sv = SegmentValue(name, "unallocated" if UNALLOCATED.search(name) else "segment", SEGMENT_TAGS[tag],
                              start, end, v)
        key = (sv.segment, sv.item, sv.start, sv.end)
        if key in vals and vals[key].value != v:
            raise ResultsFileError(f"{sv.item} of {sv.segment} has two values for {start} to {end}")
        vals[key] = sv
    out = list(vals.values())
    for item in ("assets", "liabilities"):  # all zero in a period = not reported
        for end in {x.end for x in out if x.item == item}:
            group = [x for x in out if x.item == item and x.end == end and x.line_kind != "inter_segment"]
            if group and all(x.value == 0 for x in group):
                out = [x for x in out if x not in group]
    revenue = {(f.start, f.end): f.value for f in rf.facts if f.tag == "RevenueFromOperations"}

    def check(per):
        segs = [x.value for x in out if (x.start, x.end) == per and x.item == "revenue" and x.line_kind == "segment"]
        inter = next((x.value for x in out if (x.start, x.end) == per and x.line_kind == "inter_segment"), None)
        return reconcile(sum(segs) if segs else None, inter, revenue.get(per),
                         sum(x.value for x in out if (x.start, x.end) == per and x.item == "revenue"
                             and x.line_kind == "unallocated") or None)

    recon, moved = {}, {}
    for per in sorted({(x.start, x.end) for x in out if x.item == "revenue"}, key=lambda k: (k[1], k[0])):
        recon[per] = check(per)
        cands = [x for x in out if (x.start, x.end) == per and x.line_kind == "segment"
                 and x.segment.strip().lower() in known_unallocated]
        if recon[per][0] or not cands:
            continue
        for x in cands:
            x.line_kind = "unallocated"
        ok, note = check(per)
        if not ok:  # leaving it out does not fix the sum: it stays a segment
            for x in cands:
                x.line_kind = "segment"
            continue
        names = sorted({x.segment for x in cands})
        recon[per] = (ok, note + f"; {', '.join(repr(n) for n in names)} read as the unallocated line (filed as "
                                 f"'<name> (unallocated)' in other periods; the period reconciles only without it)")
        moved[per] = set(names)
    q_moved = {end: n for (start, end), n in moved.items() if period_type(start, end) == "Q"}
    for x in out:  # result rows share the revenue period; balance sheet rows follow the quarter
        names = moved.get((x.start, x.end)) if x.start is not None else q_moved.get(x.end)
        if names and x.segment in names:
            x.line_kind = "unallocated"
    return rf, out, recon


def reconcile(seg_sum: float | None, inter: float | None, revenue: float | None,
              unallocated: float | None = None) -> tuple[bool, str]:
    """Sum of segment revenue, less the inter-segment line if filed, against revenue from operations (0.5%)."""
    cr = lambda v: f"Rs {v / 1e7:,.2f} crore"  # noqa: E731
    if seg_sum is None:
        return False, "not reconciled: no segment revenue filed"
    if not revenue:
        return False, f"not reconciled: no revenue from operations filed for this period (segments {cr(seg_sum)})"
    net = seg_sum - (inter or 0)
    gap = net / revenue - 1
    how = (f"segments {cr(seg_sum)}" + (f" less inter-segment {cr(inter)}" if inter is not None else
                                         ", no inter-segment line filed") + f" = {cr(net)}; revenue from operations "
           f"{cr(revenue)}; gap {gap:+.2%}" + (f"; unallocated line {cr(unallocated)} left out" if unallocated else ""))
    ok = abs(gap) <= RECONCILE_TOLERANCE
    return ok, ("reconciled: " if ok else "not reconciled: ") + how


class NseResultsSegmentValuesFile(NseResultsXbrlFile):
    """The same results file, read for its segment values (segment_values dataset)."""

    dataset = "segment_values"

    def __init__(self, path, isin: str | None = None, broadcast_ist: datetime | None = None,
                 known_unallocated=()) -> None:
        super().__init__(path, isin, broadcast_ist)
        self.known_unallocated = frozenset(n.lower() for n in known_unallocated)

    @property
    def context(self) -> dict:
        ctx = super().context
        if self.known_unallocated:  # kept in the manifest, so a re-parse gives the same answer
            ctx["known_unallocated"] = sorted(self.known_unallocated)
        return ctx

    def parse(self, payload: bytes) -> list[dict]:
        rf, vals, recon = parse_segment_values(payload, self.known_unallocated)
        isin = rf.isin or self.isin
        if not isin:
            raise ResultsFileError(f"the file has no ISIN for {rf.symbol}; pass it with --isin")
        published = self.published_at(rf)
        by_end_q = {end: r for (start, end), r in recon.items() if period_type(start, end) == "Q"}
        rows, seen = [], set()
        for x in vals:
            pt = period_type(x.start, x.end)
            ok, note = recon.get((x.start, x.end)) or by_end_q.get(x.end) or (False, "not reconciled: no revenue period")
            row = {"instrument_id": isin, "period_end": x.end, "period_type": pt, "consolidated": rf.consolidated,
                   "segment_name": x.segment, "line_kind": x.line_kind, "item": x.item, "value": x.value,
                   "reconciled": ok, "check_note": note, "published_at": published, "source_ref": None}
            key = (x.end, pt, x.segment, x.item)
            if key not in seen:  # a quarter-one year-to-date equals the quarter: keep one
                seen.add(key)
                rows.append(row)
        return rows
