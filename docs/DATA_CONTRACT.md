# Data contract

Our own schema for every dataset. Vendors change; this does not.
Code: `src/smt/data/contract.py`. This page explains the choices.

## Flow

    source --fetch--> raw/ (untouched, gzip) --parse--> validate --> canonical/ (Parquet) --> feature store

## Format choices and why

| Choice | Why it avoids trouble later |
|---|---|
| Raw payload kept forever, unchanged | A parser bug or schema change is fixed by re-parsing. No re-buying or re-fetching data |
| Canonical data in Parquet (zstd) | Typed, compressed, and read as-is by DuckDB, BigQuery, pandas, Spark. Moving to cloud is a file copy |
| One folder per dataset / schema version / year | Old and new schema versions can sit side by side. Loads stay fast as history grows |
| Append-only rows | Nothing is overwritten. Restated figures are new rows, so history is never lost |
| `published_at` on every row | Backtests only see what was known on that date |
| ISIN as the id, not the symbol | Symbols get renamed. `IDX:<NAME>` is used for indices |
| INR in absolute rupees, timestamps in UTC | No lakh/crore or time zone mix-ups between vendors |
| Every price row says if it is `adjusted` or `as_traded` | Vendors differ. Kite sends adjusted prices (checked on live data). Mixing the two silently would corrupt returns and valuation |
| Financials in tall format (one row per line item) | A new line item is a new row, not a schema change |
| fetch and parse are separate steps | Parsing can be re-run offline and unit tested without a network |
| Validation gate before storage | Bad vendor data is rejected and never mixes with good data |

## Lineage columns (on every row)

| Column | Meaning |
|---|---|
| `source` | Adapter name |
| `source_ref` | Vendor record id or URL, if known |
| `published_at` | When the world could first see this value |
| `ingested_at` | When we stored it |
| `raw_sha256` | The raw payload this row came from |
| `schema_version` | Version of this dataset's schema |

## Datasets in the contract today

| Dataset | Key | Notes |
|---|---|---|
| `instruments` | instrument_id, exchange, valid_from | Symbol history |
| `prices_daily` | instrument_id, exchange, trade_date | Equities and indices. `price_basis` column: adjusted or as_traded. Schema v2 |
| `corporate_actions` | instrument_id, ex_date, action_type | Split, bonus, dividend, buyback, rights, demerger, merger |
| `financials` | instrument_id, period_end, period_type, statement, consolidated, line_item, published_at | Tall format. period_type: Q quarter, H half year to date, N nine months to date, A year, I balance-sheet date. Canonical item names in `src/smt/sources/nse_results.py`; other items kept as `xbrl:<Tag>`. Cash flow (checked 9 Dec 2026 on TCS, TITAN and M&MFIN integrated filings): every filed cash flow fact is already stored (half year and full year only; the template files every line, a line not applicable as 0). Canonical: cfo, cfi, cff, capex (PPE), capex_intangibles, dividends_paid, interest_paid (financing); the rest as `xbrl:<Tag>` (e.g. buybacks `xbrl:PaymentsToAcquireOrRedeemEntitysShares`, acquisitions `xbrl:CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvestingActivities`, lease payments `xbrl:PaymentsOfLeaseLiabilitiesClassifiedAsFinancingActivities`). Payments are filed as positive amounts. Two cash flow lines sit under statement `pl` because their tag names carry none of the cash flow hints: `xbrl:IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchangeRateChanges` (net change in cash, used for the statement check) and `xbrl:EffectOfExchangeRateChangesOnCashAndCashEquivalents`; readers match on line_item, so they are left as stored (re-tagging would change stored rows) |
| `shareholding` | instrument_id, period_end, holder_category, published_at | Includes pledge |
| `index_members` | index_id, instrument_id, valid_from | Membership over time. Schema v2: `industry` from the index list (may be empty). Rebuild from stored raw files: `python -m smt.data_cli rebuild index_members` |
| `filing_segments` | instrument_id, period_end, consolidated, segment_name, published_at | Names of reportable segments from results filings. Names only, no segment values. Used by the router (real estate) |
| `segment_values` | instrument_id, period_end, period_type, consolidated, segment_name, item, published_at | Segment values from results filings (7 Dec 2026), read from the same stored XBRL files; a separate dataset, so `financials` does not change. `item`: revenue (`SegmentRevenue`), result (`SegmentProfitLossBeforeTaxAndFinanceCosts`, profit before tax and finance costs), assets (`SegmentAssets`), liabilities (`SegmentLiabilities`); one row per segment member. `period_type` as in financials (Q quarter, H/N/A year to date, I instant); older-format year-to-date contexts get the financial year start, as for plain facts. `line_kind`: segment; unallocated (a member whose name says unallocated or unallocable, or a member "<Name>" when the same company files "<Name> (unallocated)" in other periods and the period reconciles only without it (7 Dec 2026); not a reportable segment); inter_segment (`InterSegmentRevenue`, no member, segment_name "(inter-segment)"). The filed totals (no member) are not stored. Assets or liabilities filed as 0 for every segment of a period are read as not reported and not stored. Two members with one name are kept apart as "name (member)". `reconciled` (per period): segment revenue (line_kind segment) less the inter-segment line if filed, within 0.5% of revenue from operations of the same period; `check_note` gives the figures. Only reconciled rows may be used. `published_at` as in financials. Rebuilt from the stored raw files with `python -m smt.data_cli rebuild segment_values` |
| `holdings` | account, instrument_id, as_of | `account` is an alias, never the broker client id |
| `documents` | doc_id | Index of stored PDFs and transcripts. doc_id = sha256 of the file; the bytes are kept in the lake's raw layer (find them by sha256 in `raw/manifest.jsonl`); `file_path` = where the original was read from. **Version 2 (12 Dec 2026):** nullable `event_date` (an earnings call: the call date), `fetched_on`, `fetched_by` (owner: downloaded by hand; code: fetched through the site register). Earnings call transcripts (doc_type concall_transcript) are stored with `python -m smt.say_do_cli add`, source concall_transcript, `published_at` = the call date's market close (as-of = call date, owner's decision 12 Dec 2026). No v1 rows existed |
| `promises` | instrument_id, call_date, entry_ref, published_at | Management promises read from a transcript by the LLM, checked by code (`src/smt/sources/transcripts.py`, 12 Dec 2026). One row per promise: `quote` (exact words), `speaker`, `metric` (one of the code's list), `metric_as_said`, `kind` (band, at_least, at_most, about), `figure_low` / `figure_high` (as said; empty on failed rows), `unit`, `period_text` and `basis` as said, `extractor` (model id), `verified`, `check_note` (the failed check). Only verified = true rows may be used. `published_at` = the call date's market close. The raw payload keeps the transcript text and the LLM answer, so the checks re-run offline. Read the latest row per instrument, call and entry_ref (`smt.analysts.say_do.load_promises`) |
| `calls` | as_of, instrument_id, source_kind, source_id, horizon | What the engine said: one row per stock, per source (each analyst, each desk lead, the verdict), per horizon. Direction, strength, confidence, the verdict's call, close price on the day, weights version (desk rows), code version (git commit) and the full report as JSON. `published_at` = when it was recorded. Only for today's date (IST) after the 15:30 close: never backfilled |
| `report_facts` | instrument_id, fiscal_year_end, item, published_at | Clean-up items read from annual reports by the LLM, checked by code (`src/smt/sources/annual_report.py`). Items: lease liabilities current / non-current / total (from the lease note), interest on lease liabilities, depreciation on right-of-use assets, share-based payment expense, R&D. Consolidated only. `value` in absolute INR, null when not found or not checked (never zero). `page` = PDF page from 1. `quote` = exact text from that page. `extractor` = model id. Only `verified = true` rows may be used; `check_note` gives the reason otherwise ("needs review: ...", "not found ...", or the failed check). `published_at` = end of the filing day (IST), given by the owner, never guessed. Raw payload keeps the page texts and LLM answers, so checks re-run offline. Owner review appends rows, never edits: `confirm` (source owner_review, verified = true, check_note "confirmed by owner review: ...", published_at = time of confirmation) `correct` (source owner_correction: the owner's value in the row's unit, original quote kept, verified = true, check_note "corrected by owner review: ...") and `add` for owner-entered items `rd_expense_standalone`, `rd_and_innovation_total` and `gold_on_loan` (gold or metal on loan shown as its own balance sheet line outside borrowings, consolidated; for it `fiscal_year_end` holds the balance sheet date, which may be a half-year end, and the PDF may be a results PDF) (source owner_entry, quote still checked against the PDF page). Read the latest row per instrument, fiscal year, item and entry_ref by published_at (`smt.sources.owner_review.current_facts`). **Version 4 (8 Dec 2026):** nullable `one_off_class` (one_time, non_operating, management_excluded), `document` (results_notes, press_release) and `xbrl_line` (the line the filed XBRL puts the item in, when known), for `one_off_item`; `booked_in` gains own_line (its own P&L line outside operating profit) and operating_profit (inside operating profit, line not named). A row with no class (v3) counts as one_time. `oneoff --ties` takes a reconciliation (needed for management_excluded) and an after-tax tie; `confirm --raw` confirms one stored proposal by its raw payload. v3 rows were rebuilt from raw into v4 (103 rows, 0 differences); v1 to v3 folders kept. **Version 3 (7 Dec 2026):** nullable `entry_ref` (in the key: several rows of one item for one date; empty on every other item), `after_tax_value` (INR, only when the filing states it) and `booked_in` (other_income, exceptional_items, other_expenses, cost_of_materials, employee_cost, revenue; v4 adds own_line and operating_profit), for item `one_off_item`: a one-off from a results filing note, `fiscal_year_end` holds the quarter end, `value` the amount before tax (+ gain, - loss). Entered with `smt.report_facts oneoff` (source owner_one_off, verified = false, check_note gives the checks), confirmed with `confirm --entry`. v2 rows were rebuilt from raw into v3 (101 rows, 0 differences); v1 and v2 folders kept. **Version 2 (1 Dec 2026):** nullable `value_text` (a category or a name as printed, for forensic note items; `value` is then empty). Empty on every row written before v2. Forensic items (1 Dec 2026): numbers contingent_liabilities_total, related_party_loans_outstanding, related_party_purchases, related_party_sales, borrowing_costs_capitalised; categories auditor_opinion, emphasis_of_matter; name auditor_firm (LLM, quote checked); categories contingent_unquantified_matter and auditor_other_matter (found by code search, extractor "code: forensic text search", no LLM). A category "no" is decided by code and waits for the owner; not found is never "no". `contingent_liabilities_total` is the printed total; when the note prints none, it may instead be a code sum of the listed items (`smt.report_facts items`), always marked "sum of N listed items, added by code" in check_note (kept in source_ref after a confirm) and shown as a code sum by the analyst (checks per item: quote on the page, number in the quote, year; no count rule, owner's decision 7 Dec 2026). Business model part 2 (9 Dec 2026): items `geography_revenue` (one row per region and year, entry_ref = region; `value_text` = "basis <basis>; <how reconciled>" on rows proposed from 9 Dec 2026: reconciled to filed revenue from operations, to filed revenue from operations plus other income (a table headed revenue including other income), or to the printed total only (filed revenue not loaded; regions equal the printed total exactly); empty on rows confirmed before, read as revenue from operations reconciled to filed revenue) and `major_customer` (yes or no in value_text, code only). `notfound` (source owner_not_found, 7 Dec 2026): the owner's decision that an item stays not found; value and value_text empty, verified = false, extractor "owner", check_note "not found: <reason>" (printed on the page), published_at = time of the decision; never written over a row with a value or a verified row |
| `theses` | instrument_id, published_at | The owner's written reason for holding a stock (`python -m smt.thesis set SYMBOL "..."`, source owner_thesis). Append-only: a new entry never overwrites an old one; the latest by published_at is the current thesis. Personal data: stays in data/ (not in git) |

Still to add, each when its desk is built: news, announcements, insider and bulk/block deals,
F&O, credit ratings, surveillance lists, macro series, event calendar, peer mapping.

## Rules for changing a schema

1. Adding a nullable column: allowed, bump `version`.
2. Renaming, removing or retyping a column: new `version`, written to a new `v<N>` folder.
   Old data is rebuilt from raw with `reparse`.
   A nullable column also moves the folder (`v<N>`), since reads use one folder per dataset: rebuild with
   `python -m smt.data.migrate <dataset> --from-version <old> --into <copy>`, compare (it prints rows before,
   rows after and every difference), and only then into the real lake. The old folder is never changed.
   A column added this way is listed in the dataset's `added_nullable`, so older adapters leave it empty.
   Done once: report_facts v1 -> v2 (1 Dec 2026, see DECISIONS.md).
3. New enum value (for example a new action type): add it to the set in `contract.py`.
4. Line item names in `financials` are our own canonical names. Each adapter maps the
   vendor's names to ours. The canonical list is set when the first fundamentals vendor is chosen.

## Adding a source

Write one class with `name`, `dataset`, `raw_ext`, `fetch()` and `parse()`.
`ingest(adapter, lake)` does the rest. See `tests/test_data_contract.py` for an example.
