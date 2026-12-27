"""The data contract: our own schema for each dataset, independent of any vendor.

Conventions (apply to every dataset):
- instrument_id: ISIN for equities, "IDX:<NAME>" for indices. Symbols change, ISINs rarely do.
- Dates are calendar dates. Timestamps are UTC.
- Money is in INR, absolute rupees. Never lakhs or crores.
- Rows are append-only. A restatement is a new row with a later published_at.
- Every row carries lineage: where it came from and when the world could first see it.
"""

from dataclasses import dataclass

import pyarrow as pa

TS = pa.timestamp("us", tz="UTC")


def _f(name: str, typ: pa.DataType, required: bool = True) -> pa.Field:
    return pa.field(name, typ, nullable=not required)


LINEAGE = [
    _f("source", pa.string()),  # adapter name, e.g. "kite"
    _f("source_ref", pa.string(), required=False),  # vendor record id or URL
    _f("published_at", TS),  # when the world could first see this value
    _f("ingested_at", TS),  # when we stored it
    _f("raw_sha256", pa.string()),  # the raw payload this row was parsed from
    _f("schema_version", pa.int32()),
]


@dataclass(frozen=True)
class Dataset:
    name: str
    version: int
    fields: tuple[pa.Field, ...]
    key: tuple[str, ...]
    partition_by: str | None = None  # a date column; files are split by its year
    enums: tuple[tuple[str, frozenset[str]], ...] = ()
    # nullable columns added in a later version: an adapter row without one gets it empty (None), so old
    # adapters and stored raw payloads parse unchanged. Every other column must be given.
    added_nullable: tuple[str, ...] = ()

    @property
    def schema(self) -> pa.Schema:
        return pa.schema(list(self.fields) + LINEAGE)


INSTRUMENT_TYPES = frozenset({"equity", "index"})
# "adjusted": the source rewrote past prices for splits/bonus (good for returns, but old values
# change after each new corporate action). "as_traded": the price that was really printed that day.
PRICE_BASES = frozenset({"adjusted", "as_traded"})
ACTION_TYPES = frozenset({"split", "bonus", "dividend", "buyback", "rights", "demerger", "merger", "other"})
# Q quarter, H half year to date, N nine months to date, A full year, I balance-sheet date (an instant)
PERIOD_TYPES = frozenset({"Q", "H", "N", "A", "I"})
STATEMENTS = frozenset({"pl", "bs", "cf"})
# v2 (12 Dec 2026): the shareholding pattern's groups (SEBI LODR Reg 31). promoter = promoter and promoter group;
# fpi = foreign portfolio investors; mf = mutual funds; other_dii = other domestic institutions (banks, insurance,
# others); retail_other = everyone else (individuals, bodies corporate, non-promoter non-public, ...); total = all shares
HOLDER_CATEGORIES = frozenset({"promoter", "fpi", "mf", "other_dii", "retail_other", "total"})
DOC_TYPES = frozenset(
    {"annual_report", "quarterly_result", "concall_transcript", "investor_presentation", "rating_note", "announcement", "other"}
)

INSTRUMENTS = Dataset(
    name="instruments",
    version=1,
    fields=(
        _f("instrument_id", pa.string()),
        _f("symbol", pa.string()),
        _f("exchange", pa.string()),
        _f("name", pa.string()),
        _f("instrument_type", pa.string()),
        _f("valid_from", pa.date32()),
        _f("valid_to", pa.date32(), required=False),  # null = still valid
    ),
    key=("instrument_id", "exchange", "valid_from"),
    enums=(("instrument_type", INSTRUMENT_TYPES),),
)

PRICES_DAILY = Dataset(
    name="prices_daily",
    version=2,
    fields=(
        _f("instrument_id", pa.string()),
        _f("exchange", pa.string()),
        _f("trade_date", pa.date32()),
        # Whether these prices were adjusted by the source for splits/bonus. See PRICE_BASES.
        _f("price_basis", pa.string()),
        _f("open", pa.float64()),
        _f("high", pa.float64()),
        _f("low", pa.float64()),
        _f("close", pa.float64()),
        _f("volume", pa.int64()),
    ),
    key=("instrument_id", "exchange", "trade_date"),
    partition_by="trade_date",
    enums=(("price_basis", PRICE_BASES),),
)

# Version 2 (25 Dec 2026; no v1 rows were ever written): prev_close (the last close before the event, as traded),
# ref_price (the discovered or reference price on the ex-date, same basis), added_on (the day the entry was added to
# the owner's registry). Loaded from src/smt/assumptions/corporate_actions.json (smt.sources.corporate_actions).
# Version 3 (27 Dec 2026): event_close (the real close on the ex-date, as traded; optional).
CORPORATE_ACTIONS = Dataset(
    name="corporate_actions",
    version=3,
    fields=(
        _f("instrument_id", pa.string()),
        _f("ex_date", pa.date32()),
        _f("action_type", pa.string()),
        _f("ratio_num", pa.float64(), required=False),  # split 1:5 -> num=5, den=1 (new:old)
        _f("ratio_den", pa.float64(), required=False),
        _f("amount", pa.float64(), required=False),  # INR per share, for dividends
        _f("details", pa.string(), required=False),
        _f("prev_close", pa.float64(), required=False),
        _f("ref_price", pa.float64(), required=False),
        _f("added_on", pa.date32(), required=False),
        _f("event_close", pa.float64(), required=False),
    ),
    key=("instrument_id", "ex_date", "action_type"),
    partition_by="ex_date",
    enums=(("action_type", ACTION_TYPES),),
    added_nullable=("prev_close", "ref_price", "added_on", "event_close"),
)

# Tall format on purpose: one row per line item. New line items never change the schema.
FINANCIALS = Dataset(
    name="financials",
    version=1,
    fields=(
        _f("instrument_id", pa.string()),
        _f("period_end", pa.date32()),
        _f("period_type", pa.string()),
        _f("statement", pa.string()),
        _f("consolidated", pa.bool_()),
        _f("line_item", pa.string()),  # our canonical name, see docs/DATA_CONTRACT.md
        _f("value", pa.float64()),  # INR, absolute
    ),
    # published_at is in the key so first-reported and restated values both stay.
    key=("instrument_id", "period_end", "period_type", "statement", "consolidated", "line_item", "published_at"),
    partition_by="period_end",
    enums=(("period_type", PERIOD_TYPES), ("statement", STATEMENTS)),
)

SHAREHOLDING = Dataset(
    name="shareholding",
    version=2,  # v2 (12 Dec 2026): share counts, the filing's own %, pledged shares and the quarter's sum check; no
    # v1 rows were ever stored
    fields=(
        _f("instrument_id", pa.string()),
        _f("period_end", pa.date32()),  # the quarter end of the pattern
        _f("holder_category", pa.string()),
        _f("shares", pa.float64()),  # number of shares held by the group (total: all shares)
        _f("pct", pa.float64()),  # 0-100, shares / total shares x 100, computed by code
        _f("filed_pct", pa.float64(), required=False),  # the filing's own % for the group, as filed (not used)
        _f("pledged_shares", pa.float64(), required=False),  # promoter row only: pledged or otherwise encumbered
        _f("quarter_ok", pa.bool_()),  # the groups add up to 100% +/- 0.1 point; else the quarter is not used
        _f("check_note", pa.string(), required=False),  # the sum check, either way
        _f("doc_id", pa.string()),  # sha256 of the filed XBRL file
    ),
    key=("instrument_id", "period_end", "holder_category", "published_at"),
    partition_by="period_end",
    enums=(("holder_category", HOLDER_CATEGORIES),),
)

INDEX_MEMBERS = Dataset(
    name="index_members",
    version=2,  # v2: industry (as the index provider labels it, e.g. "Realty"); rebuilt from raw
    fields=(
        _f("index_id", pa.string()),
        _f("instrument_id", pa.string()),
        _f("valid_from", pa.date32()),
        _f("valid_to", pa.date32(), required=False),
        _f("industry", pa.string(), required=False),
    ),
    key=("index_id", "instrument_id", "valid_from"),
)

HOLDINGS = Dataset(
    name="holdings",
    version=1,
    fields=(
        _f("account", pa.string()),  # an alias you choose, never the broker client id
        _f("instrument_id", pa.string()),
        _f("as_of", pa.date32()),
        _f("quantity", pa.float64()),
        _f("avg_price", pa.float64()),
    ),
    key=("account", "instrument_id", "as_of"),
    partition_by="as_of",
)

DOCUMENTS = Dataset(
    name="documents",
    version=2,  # v2 (12 Dec 2026): event_date, fetched_on, fetched_by (earnings call transcripts)
    fields=(
        _f("doc_id", pa.string()),  # sha256 of the file
        _f("instrument_id", pa.string()),
        _f("doc_type", pa.string()),
        _f("title", pa.string(), required=False),
        _f("url", pa.string(), required=False),
        _f("file_path", pa.string()),  # where the original was read from; the bytes are kept in the lake's raw layer
        _f("mime", pa.string()),
        _f("event_date", pa.date32(), required=False),  # v2: the day of the event (an earnings call: the call date)
        _f("fetched_on", pa.date32(), required=False),  # v2: the day the file was obtained
        _f("fetched_by", pa.string(), required=False),  # v2: "owner" (downloaded by hand) or "code" (site register)
    ),
    key=("doc_id",),
    enums=(("doc_type", DOC_TYPES),),
    added_nullable=("event_date", "fetched_on", "fetched_by"),
)

# Management promises read from earnings call transcripts by the LLM (12 Dec 2026). One row per promise; code checks
# every row (the quote is in the transcript word for word, whitespace aside; the speaker matches; every number in the
# fields is in the quote) and only verified = true may be used. published_at = the call date's market close (as-of =
# call date, owner's decision 12 Dec 2026). figure_low / figure_high as said (a band, or one side); kind says which.
PROMISE_KINDS = frozenset({"band", "at_least", "at_most", "about"})
PROMISES = Dataset(
    name="promises",
    version=1,
    fields=(
        _f("instrument_id", pa.string()),
        _f("call_date", pa.date32()),
        _f("doc_id", pa.string()),  # the transcript (documents.doc_id)
        _f("entry_ref", pa.string()),  # promise number within the call, "p01", "p02", ...
        _f("quote", pa.string()),  # exact words from the transcript
        _f("speaker", pa.string(), required=False),
        _f("metric", pa.string(), required=False),  # one of the code's metric names (smt.sources.transcripts.METRICS)
        _f("metric_as_said", pa.string(), required=False),
        _f("kind", pa.string(), required=False),
        _f("figure_low", pa.float64(), required=False),
        _f("figure_high", pa.float64(), required=False),
        _f("unit", pa.string(), required=False),
        _f("period_text", pa.string(), required=False),  # the period as said ("FY27", "next year", ...)
        _f("basis", pa.string(), required=False),  # consolidated / standalone / a segment name, when said
        _f("extractor", pa.string()),  # model id
        _f("verified", pa.bool_()),
        _f("check_note", pa.string(), required=False),  # why a row failed the checks
    ),
    key=("instrument_id", "call_date", "entry_ref", "published_at"),
    partition_by="call_date",
    enums=(("kind", PROMISE_KINDS),),
)

# Names of the reportable segments a results filing lists. Names only, no segment values.
FILING_SEGMENTS = Dataset(
    name="filing_segments",
    version=1,
    fields=(
        _f("instrument_id", pa.string()),
        _f("period_end", pa.date32()),
        _f("consolidated", pa.bool_()),
        _f("segment_name", pa.string()),
    ),
    key=("instrument_id", "period_end", "consolidated", "segment_name", "published_at"),
    partition_by="period_end",
)

# Segment values from results filings (7 Dec 2026): one row per segment, item and period. A new dataset, so the stored
# financials do not change. line_kind: a reportable segment, an unallocated line (a member named "unallocated" or
# "unallocable") or the inter-segment line. reconciled: the period's segment revenue (less inter-segment) is within 0.5%
# of revenue from operations; check_note gives the figures either way.
SEGMENT_ITEMS = frozenset({"revenue", "result", "assets", "liabilities"})
SEGMENT_LINE_KINDS = frozenset({"segment", "unallocated", "inter_segment"})
SEGMENT_VALUES = Dataset(
    name="segment_values",
    version=1,
    fields=(
        _f("instrument_id", pa.string()),
        _f("period_end", pa.date32()),
        _f("period_type", pa.string()),
        _f("consolidated", pa.bool_()),
        _f("segment_name", pa.string()),
        _f("line_kind", pa.string()),
        _f("item", pa.string()),
        _f("value", pa.float64()),  # INR, absolute
        _f("reconciled", pa.bool_()),
        _f("check_note", pa.string(), required=False),
    ),
    key=("instrument_id", "period_end", "period_type", "consolidated", "segment_name", "item", "published_at"),
    partition_by="period_end",
    enums=(("period_type", PERIOD_TYPES), ("item", SEGMENT_ITEMS), ("line_kind", SEGMENT_LINE_KINDS)),
)

REPORT_FACT_ITEMS = frozenset({
    "rnd_expenditure", "lease_liabilities_current", "lease_liabilities_noncurrent", "interest_on_lease_liabilities",
    "depreciation_right_of_use", "share_based_payment_expense",
    "lease_liabilities_total",  # year-end total from the lease note; used by the lease sum check
    "rd_expense_standalone", "rd_and_innovation_total",  # entered by the owner (report_facts add), quote checked by code
    "gold_on_loan",  # owner entry; fiscal_year_end holds the balance sheet date (may be a half-year end)
    # forensic notes (v2): numbers in value; auditor_opinion and emphasis_of_matter are categories and auditor_firm a
    # name, in value_text (value empty)
    "contingent_liabilities_total", "related_party_loans_outstanding", "related_party_purchases", "related_party_sales",
    "borrowing_costs_capitalised", "auditor_opinion", "emphasis_of_matter", "auditor_firm",
    # v3 (7 Dec 2026): a one-off item from a results filing note, owner-entered (fiscal_year_end holds the quarter end;
    # value = amount before tax, + gain, - loss; after_tax_value only when stated; booked_in; entry_ref per row)
    "one_off_item",
    # found by code search, no LLM (yes|no in value_text, quote = first sentence of the matter or section)
    "contingent_unquantified_matter", "auditor_other_matter",
    # business model part 2 (9 Dec 2026): one row per region and year (entry_ref = the region as printed, without
    # footnote marks; value = revenue, INR); major_customer: yes|no in value_text, found by code (quote = the sentence)
    "geography_revenue", "major_customer",
})

# Clean-up items read from annual reports by the LLM, each with the exact quote and page it came from.
# Code checks every row; only verified = true may be used. published_at = the day the report was filed
# (given by the owner, never guessed). value is absolute INR, converted by code from the stated unit.
REPORT_FACTS = Dataset(
    name="report_facts",
    version=4,  # v2 (1 Dec 2026): value_text added; v3 (7 Dec 2026): entry_ref, after_tax_value, booked_in (one-offs);
    # v4 (8 Dec 2026): one_off_class, document, xbrl_line (one-offs)
    fields=(
        _f("instrument_id", pa.string()),
        _f("fiscal_year_end", pa.date32()),
        _f("item", pa.string()),
        _f("value", pa.float64(), required=False),  # INR, absolute; empty when the extraction was unusable
        _f("unit", pa.string(), required=False),  # the unit the report states (crore, lakh, million)
        _f("page", pa.int32(), required=False),  # PDF page number, counted from 1 (not the printed number)
        _f("quote", pa.string(), required=False),  # exact text from that page
        _f("extractor", pa.string()),  # model id
        _f("verified", pa.bool_()),
        _f("check_note", pa.string(), required=False),  # why a row failed the checks
        _f("value_text", pa.string(), required=False),  # v2: a category or a name as printed (value then empty)
        # v3: several rows of one item for one date (one_off_item): entry_ref tells them apart (empty on other items)
        _f("entry_ref", pa.string(), required=False),
        _f("after_tax_value", pa.float64(), required=False),  # v3: one_off_item, INR, only when the filing states it
        _f("booked_in", pa.string(), required=False),  # v3: one_off_item, the P&L line it is booked in
        _f("one_off_class", pa.string(), required=False),  # v4: one_off_item, one of ONE_OFF_CLASSES
        _f("document", pa.string(), required=False),  # v4: one_off_item, where the quote is (ONE_OFF_DOCUMENTS)
        _f("xbrl_line", pa.string(), required=False),  # v4: one_off_item, the line the filed XBRL puts it in, if known
    ),
    key=("instrument_id", "fiscal_year_end", "item", "entry_ref", "published_at"),
    partition_by="fiscal_year_end",
    enums=(("item", REPORT_FACT_ITEMS),),
    added_nullable=("value_text", "entry_ref", "after_tax_value", "booked_in", "one_off_class", "document", "xbrl_line"),
)
# where a one_off_item is booked. own_line = its own P&L line outside operating profit; operating_profit = inside
# operating profit, the line not named by the filing. Operating lines (not in NON_OPERATING_BOOKED_IN) are inside EBIT.
BOOKED_IN = frozenset({"other_income", "exceptional_items", "own_line", "other_expenses", "cost_of_materials",
                       "employee_cost", "revenue", "operating_profit"})
NON_OPERATING_BOOKED_IN = frozenset({"other_income", "exceptional_items", "own_line"})
# v4 (8 Dec 2026), owner's three classes; the engine stores the class with the company's own words, it does not judge.
#   one_time: the filing calls it one-time, non-recurring or exceptional
#   non_operating: the company calls it non-operational, or a fair value / remeasurement gain or loss on its own line
#   management_excluded: the company's results release removes it from operating profit or EBIT; booked inside an
#     operating line; confirmed only when a reconciliation in the filing proves the amount
ONE_OFF_CLASSES = frozenset({"one_time", "non_operating", "management_excluded"})
ONE_OFF_DOCUMENTS = frozenset({"results_notes", "press_release"})

CALL_SOURCE_KINDS = frozenset({"analyst", "desk", "verdict"})
HORIZONS = frozenset({"short", "mid", "long"})
DIRECTIONS = frozenset({"positive", "negative", "neutral"})
VERDICT_CALLS = frozenset({"consider", "avoid", "no_call"})

# What the engine said, recorded on the day it said it (after market close, never backfilled),
# so it can be scored later against what really happened. published_at = when it was recorded.
CALLS = Dataset(
    name="calls",
    version=1,
    fields=(
        _f("as_of", pa.date32()),  # the IST trading day the call was made on
        _f("instrument_id", pa.string()),
        _f("symbol", pa.string()),
        _f("source_kind", pa.string()),  # analyst / desk / verdict
        _f("source_id", pa.string()),  # analyst id, desk unit, or "verdict"
        _f("horizon", pa.string()),
        _f("direction", pa.string()),  # for a verdict: consider -> positive, avoid -> negative, no_call -> neutral
        _f("call", pa.string(), required=False),  # verdict only: the exact call
        _f("strength", pa.float64(), required=False),  # verdicts have none
        _f("confidence", pa.float64()),
        _f("close_price", pa.float64()),  # the stock's close on as_of, INR
        _f("weights_version", pa.string(), required=False),  # desk rows only
        _f("code_version", pa.string()),  # git commit, "-dirty" if the code had uncommitted changes
        _f("report_json", pa.string()),  # the full report the row came from
    ),
    key=("as_of", "instrument_id", "source_kind", "source_id", "horizon"),
    partition_by="as_of",
    enums=(("source_kind", CALL_SOURCE_KINDS), ("horizon", HORIZONS), ("direction", DIRECTIONS), ("call", VERDICT_CALLS)),
)

# Owner's written reason for holding a stock. Append-only: a new entry never overwrites an old one.
THESES = Dataset(
    name="theses",
    version=1,
    fields=(
        _f("instrument_id", pa.string()),
        _f("symbol", pa.string()),
        _f("text", pa.string()),
    ),
    key=("instrument_id", "published_at"),
)

# Sentinel runs (14 Dec 2026 design; added 16 Dec 2026): what the engine said about a holding on one run of
# python -m smt.sentinel, at any time of day (calls only takes runs after the close). snapshot_json holds the calls by
# horizon, the Check lines, the limit tests and the committee blocks; refused_reason is set when the data office refused.
# published_at = when the run was made. Nothing in "calls" changes.
SENTINEL_RUNS = Dataset(
    name="sentinel_runs",
    version=1,
    fields=(
        _f("as_of", pa.date32()),  # the date the engine ran as of
        _f("instrument_id", pa.string()),
        _f("symbol", pa.string()),
        _f("code_version", pa.string()),  # git commit, "-dirty" if the code had uncommitted changes
        _f("refused_reason", pa.string(), required=False),  # the data office's refusal, if any
        _f("snapshot_json", pa.string()),
    ),
    key=("as_of", "instrument_id", "published_at"),
    partition_by="as_of",
)

DATASETS: dict[str, Dataset] = {
    d.name: d
    for d in (INSTRUMENTS, PRICES_DAILY, CORPORATE_ACTIONS, FINANCIALS, SHAREHOLDING, INDEX_MEMBERS, HOLDINGS, DOCUMENTS, CALLS,
              FILING_SEGMENTS, SEGMENT_VALUES, REPORT_FACTS, THESES, PROMISES, SENTINEL_RUNS)
}
