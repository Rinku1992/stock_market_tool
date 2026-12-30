# Decisions log

Newest at the bottom. One entry per choice, with the reason.

## 2026-11-12

- **LangGraph for the orchestrator only.** It gives parallel runs, retries, timeouts and
  resume, so we do not write that glue. Analysts stay plain functions so they are easy to
  test and we are not locked in.
- **Fixed graph, no free-roaming agents.** Repeatable output is the reliability benchmark.
- **Own thin Claude wrapper, no LangChain chains.** Prompts stay visible, every call is
  recorded, and a second LLM can be added later for cross-checks.
- **DuckDB first, BigQuery later.** Free and fast on a laptop. SQL carries over.
- **Point-in-time feature store from day one.** Each feature stores when it became known.
  Without this, backtests leak the future.
- **`origin` tag on every feature (code or llm).** LLM features on dates before the model
  cutoff can leak the future, so backtests must be able to exclude them.
- **Report schema rejects directional views without evidence, and evidence dated after
  `as_of`.** The rule is enforced in code, not left to prompts.
- **Data grade C stops the run.** No verdict on bad data.
- **Defaults:** laptop, Nifty 100.
- **Two storage layers: raw (untouched) and canonical (Parquet).** Raw lets us re-parse
  after any parser or schema change. Parquet is portable to BigQuery and cloud storage.
- **Our own data contract with a validation gate.** Vendors map into our schema through
  adapters, so changing vendor changes one file. Details in docs/DATA_CONTRACT.md.
- **ISIN as instrument id, prices stored unadjusted, financials in tall format, rows
  append-only.** Each choice removes a known cause of data rework.
- **prices_daily v2: added `price_basis` (adjusted / as_traded).** Live check on RELIANCE
  showed Kite day candles are already adjusted for bonus, so the first idea (store as-traded
  and adjust ourselves) does not fit Kite. Adjusted prices are right for returns and trend
  work. Known cost: Kite rewrites past prices after each new split or bonus, so that stock's
  full history must be re-pulled then. Valuation at a past date must use per-share numbers
  on the same basis.
- **Price analysts give views from simple written rules, with confidence capped at 0.3.**
  The rules (moving averages plus return versus Nifty 50) are not backtested yet. The cap
  and a note on every report keep them from being over-trusted. The verdict stays
  "no call" until the scoring engine and backtest exist.
- **Liquidity and market beta report facts only, with neutral views.** They are context
  and constraints, not buy or sell signals.
- **Price trend gives no view for the 2-year horizon.** Trend alone says little that far out.
- **Data policy widened (owner's call).** Allowed: paid licensed APIs, official public sources,
  and other sites whose terms allow automated access. Not allowed: getting around logins or
  anti-bot blocks, unofficial API wrappers. This replaces the earlier "paid only" rule.
- **Backtest scores a view by return versus Nifty 50**, after 84 / 189 / 500 trading days for the
  short / mid / long horizon. Evaluated monthly. Raw return would reward any view in a rising
  market, so excess return is the fair test.
- **Backtest shows an ALL row as the baseline, and flags cells with fewer than 30 cases.**
  A view is only useful if it beats the baseline, and small samples must not be trusted.
- **Known gaps in the backtest:** no dividends, no trading costs, and the stock list is chosen
  today (survivorship bias) until index membership history is loaded.
- **Parquet file names include what the request was for, not only the raw payload hash.**
  Bug found by a test: two instruments that returned byte-identical payloads overwrote each
  other's file. Real data loaded so far was not affected (RELIANCE and NIFTY 50 payloads differ).
- **Move from single-stock rules to ranked factors.** Professional systems rank many stocks
  on factors (momentum, value, quality, volatility) rather than forecast one price. Price
  forecasting models (ARIMA, LSTM and similar) are not used for direction: on price alone they
  tend to fit noise. SMA rule stays as a baseline the factors must beat.
- **Momentum = 12-month return skipping the last month, divided by 1-year volatility.** The skip
  avoids short-term reversal. Dividing by volatility favours steady risers. One fixed definition,
  chosen before seeing results, to avoid tuning on the past.
- **Momentum views by tercile:** top third positive, bottom third negative. Needs at least 10
  stocks to rank. Stocks with under 13 months of history, or no price in the last 10 days, are
  left out of the ranking.
- **Backtest now shows the median as well as the mean**, so a few big moves cannot hide.
- **No automated access to nseindia.com.** Whether NSE allows it is not verified (robots.txt
  could not be read; a forum answer says the site generally does not allow scraping). Files from
  NSE are downloaded by hand by the owner and loaded through adapters that read local files.
- **Index member lists are matched by column name (symbol, ISIN, series).** The exact NSE file
  layout is not verified, so the parser fails loudly if the columns are missing.
- **Backtest on today's index list has survivorship bias.** Stocks that left the index are
  missing. The output says so until membership history is loaded.
- **Backtest benchmark defaults to the median of all stocks in the run (10+ stocks).** On the
  Nifty 100, the whole list beat the Nifty 50 (survivorship bias, strong Next 50), so beating the
  Nifty 50 said little about a rule. Against the same-date median, a rule must pick better than
  its own universe. `--vs nifty` keeps the old test.
- **Price signals are context, not verdict inputs (13 Nov 2026).** Against the median Nifty 100
  stock, neither the SMA rule nor momentum separates winners from losers at the median (gaps of
  0.2 to 1.2 points, hit rates about 50%). Momentum's higher mean comes from a few big winners.
  Both analysts still run and report facts, with confidence capped, but the scoring engine will
  not use them until a test shows an edge.
- **Desk lead = code decides, LLM explains, code checks the LLM (13 Nov 2026).** The desk view
  per horizon is a weighted mix of its analysts' views. The LLM only writes a summary; code
  rejects it if it holds a number not in the analyst reports, a bullet without an analyst
  citation, or advice words, and then uses a plain summary built by code.
- **The desk learns through versioned weights, not through LLM judgement.** Weights live in
  `src/smt/desks/weights/<unit>.json`, each version naming the test it came from. Market activity
  starts at weight 0 for all four analysts, because none has shown an edge. The planned
  calibration step will re-score analysts on new outcomes (and by market regime) and write new
  versions. An LLM may later propose new rules, but each must pass a backtest and the owner's OK.
- **Company financials come from NSE results XBRL files, downloaded by hand.** Both the older
  "Financial Results" format and the newer "Integrated Filing" format are read. Plain facts are
  stored; segment facts are skipped for now.
- **Older-format trap handled:** year-to-date contexts (ids starting "Four") carry the quarter's
  dates. Their start is set to the financial year start, and two different values for one tag
  and period make the load fail.
- **A filing is "known" from the later of board meeting end and NSE broadcast time, and analysts
  read financials as of that day's market close (15:30 IST).** Results released in the evening
  can only be acted on the next day. Reading as of midnight would leak them into that day's close.
- **financials period_type gains H, N and I** (half year to date, nine months to date, balance-sheet
  date). Allowed contract change: new enum values.
- **financial_trend gives facts only, no direction,** until enough filed history is loaded to test a rule.
- **A missing line item is never treated as zero (13 Nov 2026).** Bug found on M&MFIN: the NBFC
  filing has no "BorrowingsNoncurrent/Current" tags, and the analyst reported debt of Rs 0 crore.
  Now it says the borrowings were not found and lists it as a data gap.
- **Verified against news on 13 Nov 2026:** TITAN Q2 FY27 net profit Rs 2,393 crore vs Rs 1,120 crore
  and M&MFIN consolidated profit Rs 911 crore vs Rs 566 crore match our parsed filings. TITAN's
  jump includes a non-operating fair-value gain that is not tagged as an exceptional item, so
  "exceptional items" alone cannot catch every one-off.
- **Earlier rule, now replaced: paid, licensed data only (owner's call).** No free scrapers or unofficial wrappers.
  Scraped data breaks without notice and has no point-in-time history, which goes against
  the reliability benchmark. Vendor not chosen yet.
- **Stock type router is plain code reading filing tags, decided per stock (13 Nov 2026).** A stock is a
  "lender" if any loaded filing has Loans above zero, or has both InterestEarned above zero and
  ImpairmentOnFinancialInstruments (June and December filings carry no balance sheet, so no Loans).
  The report lists the tags that made the call. No filings means "unknown", not a guess. These tags
  are from the NBFC results taxonomy (checked on M&MFIN); none of the 33 general filings loaded has
  them. Known gap: no bank filing is loaded, so bank tag names are not verified and a bank could
  come out as "general".
- **Lender playbook in financial_trend.** Lenders report total income, net margin (net profit / total
  income), net interest income (interest earned minus finance costs), credit cost and credit cost as a
  share of loans a year (quarter x 4 / loans), loans (total assets if loans are not tagged), each
  borrowing line under its filed name, debt to net worth, and growth versus last year. Ratios we
  compute are labelled "computed by us". EBITDA and the negative operating cash check are skipped:
  they mean nothing for a lender, whose loans count as operating cash outflow.
- **Lender total borrowings = Borrowings (other than debt securities) + DebtSecurities + Deposits +
  SubordinatedLiabilities.** If any of the four is not filed, the found pieces are shown and no total or
  debt to net worth is given. Subordinated debt is included because it is borrowed money.
- **Debt to net worth uses total equity (Equity, including minority interest)**, the same as debt to
  equity for general companies, so the two are comparable (owner's call). Stored as the same
  feature, fin_debt_to_equity.
- **The filing's own DebtEquityRatio and EPS tags are not used; we compute our own.** CORRECTED 13 Nov 2026:
  this entry first said they were 0.0 and looked unfilled. That was wrong: our listing divided every value
  by 1 crore for display, which rounded per-share values and ratios to 0.0. The M&MFIN Sep 2026 filing
  really has basic EPS Rs 6.54 (quarter) and DebtEquityRatio 0.0544. The 0.0544 looks like 5.44 shifted
  two places (we compute 5.43); not verified. Lesson: per-share values and ratios are not in rupees and
  must never be scaled by crore.
- **New canonical items:** loans, borrowings_other_than_debt_securities, debt_securities, deposits,
  subordinated_liabilities, interest_income (InterestEarned), credit_cost (ImpairmentOnFinancialInstruments).
  Files loaded before this change were re-loaded with data_cli so the lake uses the new names.
- **Calibration officer rules, fixed BEFORE running on real data (13 Nov 2026).** Code only, no LLM.
  For each analyst in a desk and each horizon, the existing backtest (scored against the median stock
  on the same date) gives scored views. Then:
  - Edge = median excess return of positive views minus median excess return of negative views.
  - A weight above 0 needs ALL three:
    a. at least 300 positive and 300 negative cases;
    b. stable: the dates are split into 3 periods with equal numbers of dates, in time order, and the
       edge is above 0 in each one (a period with no positive or no negative case fails);
    c. shuffle test: within each date, the views are shuffled among that date's stocks 500 times
       (fixed seed 0, so the result repeats). The real edge must be above at least 95% of the
       shuffled edges. Shuffling within a date keeps each date's mix of views and its market, so
       only the link between view and stock is tested.
  - If all hold: weight = edge / (edge + 0.02), capped at 1. Otherwise weight 0. The 0.02 means a
    2-point edge gets weight 0.5.
  - Market regime (Nifty 50 above or below its 200-day average on the view date) is reported only.
    It does not change weights yet. Dates with under 200 days of index history have no regime.
  - Weights are written only with --write, as a new dated version; the old file is kept in
    desks/weights/history/. Known limit: monthly views overlap in time, so cases are not fully
    independent. The 3-period check is there partly for this.
- **First calibration run, market_activity on the Nifty 100 (13 Nov 2026), not written.** Monthly views
  Feb 2022 to Jun 2026, scored against the median stock. No analyst passes, so every weight stays 0,
  the same as the current file. Momentum 6-12 months: edge +1.2 points overall, but +18.1, -5.2 and
  -1.6 points in the three periods, and it beats only 92% of shuffles, so the whole edge came from one
  early period. Price structure: edge -0.9 points (3-5 months) and 0.0 (6-12 months). Liquidity and
  market beta give no direction. Regime (report only): price structure 3-5 months was +0.3 points
  with the Nifty above its 200-day average and -3.4 points below it. Weights are not written until the
  owner says so.
- **Calibration header and source show scored dates per horizon, from positive and negative views only.**
  The first header said "2022-02-28 to 2026-06-30": the start came from liquidity's neutral views and
  the end was right only for the short horizon. Real spans: short 2022-09-30 to 2026-06-30, mid
  2022-09-30 to 2026-01-30, long none (no directional 2-year views).
- **A second weights version on the same day gets ".2", ".3" ...** so every version name is unique and
  reports can say which weights they used.
- **First calibration run written (owner's OK, 13 Nov 2026):** market_activity weights version
  2026-11-13.2, all 0, with the reasons. The earlier hand-set version is kept in desks/weights/history/.
- **Process slip, 13 Nov 2026:** merge 4b2f82f was pushed with 2 failing tests in test_desk_lead.py (they
  expected the weights version to be exactly "2026-11-13"). The push command did not stop on a pytest
  failure. Fixed in the next commit: the tests now follow the version in the weights file. From now on
  the push runs only after pytest exits cleanly.
- **Call logger: no backfill, ever (13 Nov 2026).** Calls are recorded only for today's date in India and
  only after the 15:30 IST close; any other date is refused. A call written after the fact could use
  knowledge of the outcome, and the track record would be worthless.
- **"Today was a trading day" comes from the Nifty 50 bar.** There is no holiday calendar in the repo.
  After update-prices, the Nifty 50 has a bar for today only if the market was open. No bar for today
  means "closed today or prices not updated", and nothing is recorded. Every stock must also have
  today's bar; if any is stale, the whole run stops and names them.
- **Not verified:** that Kite's day candle fetched just after 15:30 equals NSE's official close. NSE sets
  the close from the last half hour's trades, so a candle pulled a few minutes after 15:30 may differ
  slightly. The close stored with each call is what Kite gave at that time.
- **Same day twice adds nothing:** a stock already recorded that day is skipped. The first record of the
  day stands, so nothing can be quietly replaced after more is known.
- **calls dataset (v1):** one row per stock, source (analyst / desk / verdict) and horizon. Verdict rows
  map consider/avoid/no_call to positive/negative/neutral in `direction` and keep the exact value in a
  `call` column (added beyond the requested columns, so "no call" is not confused with "neutral").
  `strength` is empty for verdicts, `weights_version` is set on desk rows only. Rows go through an
  adapter (raw JSON kept) and the contract like every other dataset.
- **Contract gate: an empty value in an optional enum column is allowed.** Needed for `call`, which is
  empty on analyst and desk rows. Required columns are still checked for empty values first.
- **code_version = git commit, with "-dirty" if tracked files had uncommitted changes.** The first day
  (13 Nov 2026) was recorded as "2e089a5-dirty" because the logger was not committed yet. The analyst,
  desk and graph code was unchanged from 2e089a5; only the logger, contract and update-prices files were new.
- **update-prices pulls the last 10 calendar days** for the Nifty 100 members, your holdings and the
  Nifty 50, up to today if it is after 15:30 IST, else up to yesterday. Ten days covers long weekends
  and holidays. Re-pulled days replace older rows for the same key (newest ingestion wins).
- **record refuses to run with uncommitted changes to tracked files (13 Nov 2026).** Every recorded call
  must point at a commit that can be checked later. Untracked files (data/ and the like) do not count.
  The first day (13 Nov 2026, "2e089a5-dirty") is the only day recorded without this check.
- **close_price in calls is the price seen at record time, not the official close.** The future scorer
  must use prices re-pulled on a later day, not this column, so it gets NSE's official close (see the
  "not verified" note on Kite candles just after 15:30). The column stays as a record of what the
  engine saw.
- **Valuation stage A (13 Nov 2026, owner's spec): docs/VALUATION.md.** Five questions (clean numbers, cash
  earnings, returns on capital, what the price assumes, value range with margin of safety), built in stages
  A-D. Stage A: earnings power, capital returns, relative valuation. Code only, no LLM, all views neutral
  until a backtest supports a rule.
- **12-month figures = the last 4 quarters (month-end quarters).** A missing quarter is named and the
  figure is not computed; it is never filled with zero.
- **12-month cash flow = half year to this September + full year to March - half year to last September.**
  Cash flow is only filed half-yearly. If the latest is a March filing, the full year is used as is.
- **Averages use the balance sheet one year before the closing one (365 days, +/- 10).** If there is none,
  the closing figure is used alone and the report says so.
- **Share count = paid-up capital / face value, checked against share capital on the balance sheet (2%).**
  A June or December filing whose paid-up capital differs by more than 2% from the nearest balance sheet
  is flagged in the report, and the balance sheet figure is used. Real case: GODREJPROP Sep 2026 files
  paid-up capital Rs 5 crore against share capital Rs 151 crore.
- **A share-count jump above 20% is taken as a split or bonus;** only counts from that filing on are used.
  Known gap: Kite prices are split-adjusted while counts come from filings, so a split after the latest
  filing would distort market value until the next filing.
- **Zero means missing for shares, face value, equity, revenue and total assets.** A filed 0 is real for
  dividends and minority interest (the report says "filed as 0").
- **Cash = cash, bank balances and current investments,** labelled that way in every report.
- **EBIT = profit before tax and exceptional items + finance costs - other income** (operating EBIT).
  EBITDA adds depreciation. Negative EBITDA: EV/EBITDA "not meaningful". A loss: no P/E.
- **Real estate: EBIT and EBITDA lead WITH other income, and are also shown without (owner's call,
  13 Nov 2026).** ROIC uses the version with other income. Reason: GODREJPROP's operating EBIT without
  other income is Rs -547 crore while reported profit is positive; other income may include interest from
  joint ventures and project partners (not verified). With it: ROIC 5.4%, EV/EBITDA 32.9x.
- **Lease liabilities are left out** of debt, EV and invested capital: they are not in quarterly filings.
  Stated in each report. Lease-heavy companies (offices, stores) look better on ROIC than they are.
- **Real estate rule:** the Nifty 100 list's industry "Realty", or a filing segment named "Real Estate" or
  "Realty". Inventory share was rejected: TITAN's jewellery stock is 71% of assets, like GODREJPROP's.
  index_members moved to schema v2 with an `industry` column, rebuilt from the stored raw list. Filings
  now also store segment NAMES (dataset filing_segments), not segment values.
- **Lenders skip ROIC, EV, EV/EBITDA, EV/Sales, FCF yield, owner earnings, cash conversion and accruals.**
  Borrowed money is a lender's raw material and lending is operating cash outflow, so these mean nothing.
  P/B leads, next to ROE.
- **Checked against published figures (owner, 13 Nov 2026):** P/B and EV/EBITDA for TCS, M&MFIN and TITAN
  match public sites. TITAN's P/E differs because public sites have not yet rolled in the Sep 2026 quarter;
  ours includes it, so it is more current.
- **LLM budget guard in llm.py, before any real LLM use (14 Nov 2026).** Every client (Claude and FakeLLM)
  goes through one guard: cache, then estimate, then dry run or caps, then the call, then the tokens from
  the API's usage field are recorded in llm_calls (new columns input_tokens, output_tokens, cache_hit,
  run_id; added to the existing table, older rows keep empty values).
- **Caps count input + output tokens of real calls:** SMT_LLM_MAX_TOKENS_PER_RUN (default 100,000; one
  client = one engine run) and SMT_LLM_MAX_TOKENS_PER_DAY (default 300,000; India day, summed from
  llm_calls so it covers every run). A call that would pass either cap raises LLMBudgetExceeded with the
  tokens used so far; nothing is sent. Never silent.
- **The estimate is deliberately high:** input = characters / 3 + 10 (English is about 4 characters a
  token), output = max_tokens, the most the API can return (thinking counts inside it). So a call is
  stopped before it could pass a cap, not after. Input tokens recorded include any prompt-cache tokens.
- **Cache key = model + system prompt + prompt** (as asked; max_tokens is not part of it). A hit returns
  the stored answer with no API call and is recorded as a row with cache_hit = true and 0 tokens, so hits
  are counted separately and do not use the caps. Only real answers are served from the cache.
- **Dry run (SMT_LLM_DRY_RUN=1)** prints task, model and estimated tokens per call, warns if the run cap
  would be passed, returns an empty answer and records nothing.
- **Model per task:** SMT_CLAUDE_MODEL_<TASK> (task upper-cased, other characters as "_") overrides
  SMT_CLAUDE_MODEL for that task only. No task uses an override yet; the model in use is unchanged.
- **First real call, 14 Nov 2026:** task key_check, one-line prompt, max_tokens 20, model
  claude-sonnet-5-5 (SMT_CLAUDE_MODEL). Answer "ready"; 18 input + 4 output = 22 tokens recorded.

## Valuation stage B, step 1: annual report facts (15 Nov 2026)

- **New dataset report_facts (v1).** The owner's columns plus two: `unit` (as stated: crore, lakh,
  million) and `check_note` (why a row is not verified). Key: instrument_id, fiscal_year_end, item,
  published_at. Values in absolute INR. Not found or failed rows keep value null, never zero.
- **pypdf reads the PDFs** (pure Python, BSD licence). The rupee sign comes out as "H" or "`"; harmless.
- **Candidate pages are picked by code** from keywords. Lease, interest, right-of-use and ESOP items only
  from pages whose running header says consolidated statements (standalone pages are never sent). R&D sits
  in the Board's report, so it may come from any page that also says "consolidated". At most 3 pages and
  12,000 characters per call; items that share pages share one call (one call per report here), and the
  consolidated balance sheet is sent first for current / non-current lease liabilities.
- **The LLM only copies:** item, value as printed, unit, PDF page and an exact quote, as JSON. Code checks:
  quote on that page word for word (spaces and line breaks ignored), printed value is a number in the
  quote, unit stated and on the page, page was sent, year was asked for. Code converts to rupees. Two
  different checked values for one item and year: both rejected.
- **Needs review (owner, 15 Nov 2026):** a quote with more than one number (year or standalone /
  consolidated columns), or a lease liability quote naming both current and non-current, is stored with
  verified = false and "needs review: ..." and the value kept, for the owner to confirm the column. Reason:
  code cannot prove which column a number came from. On the first run this held every figure (all 20),
  because annual report tables print two years side by side.
- **Not found rows (owner, 15 Nov 2026):** an item with no figure gets a row with value null. If a sentence
  in the report says the item does not exist (searched by code, e.g. "does not have any employee stock
  option scheme"), that sentence and page are the quote. Otherwise the note lists the pages that mention
  the item. Asked but not answered: "not found on the pages sent".
- **TITAN R&D is NOT stored as "not tracked (per BRSR)",** although first asked that way. Checking the
  page showed the BRSR line ("R&D - - Not being tracked as per BRSR requirement", PDF page 231) answers a
  different question (share of R&D spent on sustainability technologies). TITAN does print R&D for the
  company alone: Rs 32.28 crore FY26 in the Board's report (PDF page 141) and Rs 12.99 crore in the
  integrated report KPIs (PDF page 65); these two differ and neither is consolidated. Stored as "not found:
  no consolidated figure", with the pages that mention R&D. My earlier "not tracked" summary was wrong.
- **`page` is the PDF page number from 1,** not the printed page number (TCS PDF page 167 is printed 196).
- **published_at = end of the filing day, India time.** Filing dates given by the owner: TCS FY26
  2026-05-15, TITAN FY26 2026-07-03. The NSE annual reports page could not be read by an automated request
  (timed out); it was not worked around, so no later date was checked (not verified).
- **The raw payload keeps the page texts sent and the LLM's answers,** so the checks re-run offline with
  reparse and no new LLM call.
- **Values arriving as text** ("1,820", "(77)") are read without commas and brackets. Found on the first
  real run: TCS values came back as strings and were wrongly rejected; fixed, and the stored answer was
  re-checked from the cache (0 tokens).
- **Known limits:** the check cannot tell which column a number came from (hence needs review); pypdf can
  break table text (TCS non-current lease line reads "Lease liabilities 9 453 7,838" and the LLM took 453,
  which looks wrong); a thinking model's thinking counts inside max_tokens (4,000).
- **First real run, 15 Nov 2026 (claude-sonnet-5-5):** 2 API calls, 7,703 input + 2,139 output = 9,842
  tokens (dry-run ceiling 14,206), plus 1 cache hit.

## Report facts: owner review (15 Nov 2026)

- **Confirm appends, never edits:** `python -m smt.report_facts confirm SYMBOL:item:YYYY-MM-DD --note "why"`
  copies the current row through an adapter (owner_review) with verified = true and check_note "confirmed by
  owner review: <note>". The confirmation payload is kept as raw.
- **A confirmation's published_at = the time of confirmation,** not the filing day. Reason: the lake keeps
  the newest ingestion per key, so a same-key confirmation would be undone by any later reparse of the LLM
  extraction. A new key avoids that, and a backtest before the review correctly sees the unconfirmed row.
  Readers take the latest row per instrument, fiscal year and item by published_at
  (owner_review.current_facts).
- **Confirmed 15 Nov 2026:** TITAN's 5 items for FY26 and FY25 (10 rows: right-of-use depreciation, lease
  interest, current and non-current lease liabilities, ESOP expense; 17.3 and 14.2 are note numbers; the
  ESOP jump from 13 to 78 is noted, Titan has a 2023 performance stock unit scheme) and TCS lease interest
  778 / 631 (2 rows). The first TITAN confirmations doubled the note prefix; corrected by appending a second
  confirmation with the owner's exact words (both kept, the newer one wins).
- **Owner-entered figures (`add`):** for items the LLM is not asked for. Code still checks the quote is on
  that PDF page word for word, the unit is stated there and the value is in the quote; the several-numbers
  rule does not apply (the owner has chosen the column). published_at = end of the filing day. First one:
  TITAN rd_expense_standalone FY26 Rs 32.28 crore, PDF page 141, quote "c) Total 32.28 26.35", note "does not
  match Rs 12.99 crore on page 65; standalone only". New enum value rd_expense_standalone (contract rule 3).
- **Lease interest rate check, future runs:** interest on lease liabilities (latest year) / average of total
  lease liabilities (current + non-current, both years) must be 3% to 15%; otherwise every lease row
  (interest, current, non-current) is flagged "needs review: implied lease interest rate X% is outside 3% to
  15%". Not worked out when a figure is missing. Runs on reparse too, but never touches confirmed rows.
  Limit: it would not have caught TCS's 453 (778 / average of 2,283 and 9,392 = 13.3%, inside the range).
- **TCS non-current lease FY26 is very likely 9,453, not 453 (not yet confirmed):** the lease note (PDF page
  201) gives total lease liabilities at year end 11,283 (FY26) and 9,392 (FY25); less current 1,830 and 1,554
  gives 9,453 and 7,838. The balance sheet line extracts as "Lease liabilities  9 453 7,838".

## Report facts: corrections and the lease sum check (20 Nov 2026)

- **Correct appends, never edits:** `python -m smt.report_facts correct SYMBOL:item:YYYY-MM-DD --value N
  --note "why"`. N is in the row's stated unit (9453 for Rs 9,453 crore). The new row keeps the original quote
  and page, has verified = true and check_note "corrected by owner review: <note>", source owner_correction,
  published_at = time of correction. The wrong row stays stored and is never used (older, not verified).
  The quote no longer contains the value on a corrected row; the note says why.
- **TCS decisions (owner, 20 Nov 2026):** confirmed R&D 421 / 420, right-of-use depreciation 1,866 / 1,820,
  current lease liabilities 1,830 / 1,554, non-current FY25 7,838. Corrected non-current FY26 453 -> 9,453
  crore ("PDF text split 9,453 as '9 453'; note total 11,283 minus current 1,830 = 9,453").
- **New owner item rd_and_innovation_total** (TCS consolidated 2,900 FY26, 2,630 FY25; page 47, quote checked
  by code). Kept apart from rnd_expenditure: TCS's innovation centre spend (2,479) is about six times its R&D.
- **New LLM item lease_liabilities_total** (year-end total from the lease note), asked for in future runs so
  the sum check has a total. Adds one item to the lease call; no extra call when it shares the lease pages.
- **Lease sum check, future runs:** current + non-current lease liabilities must equal the note total within
  1 crore, for each year the note gives a total; otherwise both rows get "needs review: lease sum mismatch
  (...)". No total, no check. On the TCS case it flags FY26 (1,830 + 453 vs 11,283) and passes FY25.
  It catches what the interest rate check missed (TCS's 453 gave 13.3%, inside 3% to 15%).
- **Existing TCS and TITAN rows were not re-extracted** (no new LLM call); the new item and check apply to
  future runs and to reparse.

## Valuation stage B step 2: leases and R&D in the numbers (20 Nov 2026)

- **Maths in src/smt/analysts/adjustments.py (pure functions); valuation.py calls them.** Facts only through
  owner_review.current_facts at the as_of market close (15:30 IST, same as load_financials), only rows with
  verified = true and a value. Missing is never zero: no figure, and the reason in could_not_check.
  Existing features are unchanged; new ones: val_lease_liabilities, val_ev_incl_leases,
  val_ev_ebitda_incl_leases, val_ev_sales_incl_leases, val_roic_incl_leases, val_rd_asset_rough,
  val_roic_rd_rough, val_roic_rd_wide_rough. Lenders: no change.
- **Lease figure = current + non-current lease liabilities,** both verified, for the latest fiscal year end on
  or before the balance sheet date. If that year has a lease row but not both verified, there is no figure
  (no silent fall back to an older year). **400-day limit:** a year end more than 400 days before the date is
  not used (a September balance sheet uses the March before it, 183 days).
- **EV including leases** = EV + lease figure on the EV date; EV/EBITDA and EV/Sales use the same EBITDA and
  revenue. **Invested capital including leases** = invested capital + lease figure at each date used (closing
  and opening); either missing means no figure.
- **EBIT and EBITDA are not adjusted for leases.** EBIT = profit before tax and exceptional items + finance
  costs - other income; under Ind AS 116 lease interest is inside finance costs, so it is already added back,
  and right-of-use depreciation stays in depreciation. Checked per stock: interest on lease liabilities for
  the lease figure's fiscal year must be <= that year's finance costs; if larger, or not verified, no
  lease-adjusted figures. FY26: TCS 778 vs 1,227; TITAN 247 vs 1,180 (Rs crore).
- **Fiscal-year finance costs = the 4 quarters added up; if a quarter is not loaded, the full-year figure filed
  with the March results** (the same 12 months, from the same filings). Reason: neither TCS's nor TITAN's
  June 2025 quarter is loaded (results files start with Sep 2025), so the 4 quarters could not be added.
  The owner asked for "the sum of the 4 quarters"; this fallback is my addition, stated here for review.
- **R&D, Damodaran method, rough:** consolidated basis only, never rd_expense_standalone. 3-year life, straight
  line. Research asset = R0 + 2/3 R1 + 1/3 R2; amortisation = (R1 + R2 + R3) / 3; adjusted NOPAT =
  EBIT x (1 - tax rate) + (R0 - amortisation), no tax on the adjustment; adjusted invested capital = invested
  capital including leases + research asset. R0's year end must be within 400 days of the ROIC date.
- **Flat-history assumption:** at least 2 consecutive verified years (R0, R1) are needed; years before the
  earliest known year are assumed equal to it. With 2 years: asset = R0 + R1, amortisation = R1, EBIT change =
  R0 - R1. Every R&D sentence says "rough" and names the assumption and that latest fiscal year R&D is set
  against 12-month EBIT.
- **Owner's choice: narrow leads (rnd_expenditure), wide next to it (rd_and_innovation_total),** and the wide
  one says innovation spend is not R&D by the accounting definition.
- **First real run, 20 Nov 2026 (no LLM):** TCS ROIC 87.5% before leases, 74.6% including leases (lease
  liabilities 11,283 and 9,392), rough 73.7% narrow and 69.5% wide; EV/EBITDA 10.9x -> 11.1x. TITAN ROIC
  24.7% -> 22.5% (leases 3,173 and 2,681); EV/EBITDA 43.0x -> 43.3x; no R&D numbers (consolidated R&D not
  found).

## Analyst checklist before every plan or build (owner, 20 Nov 2026)

- **docs/ANALYST_CHECKLIST.md is run before any plan or build:** Part A (12 gates) always, the Part B modules
  and Part C sector playbook that fit, Part D for anything coded. The "Checklist result" block goes at the
  top of the reply, each line pass, gap or not verified; a gap is fixed in the task or logged here as an
  open item. Its stop rules apply (stop and ask the owner when no decision is served, a needed input cannot
  be verified, the method would be generic where a sector playbook says otherwise, or two or more gaps
  cannot be fixed in the task). Reason: the standard is what a great analyst or fund manager would build,
  not a generic solution. Added to CLAUDE.md (read-first line and working rules). The checklist text is
  the owner's and is not edited by Claude.

## Gold on loan as debt, and the R&D materiality line (20 Nov 2026)

- **Gold on loan (jewellers) is treated as debt:** it funds inventory and its interest is in finance costs.
  EV including leases and gold on loan = EV including leases + gold on loan on the EV date; invested capital
  adds it at the closing and opening dates (both needed); EBIT is not changed. This figure leads, then
  "including leases" (the view of analysts who treat it as working capital), then "before leases". The text
  says so. New owner item gold_on_loan (report_facts add, quote checked on the PDF page); its
  fiscal_year_end column holds the balance sheet date, which may be a half-year end.
- **Exact date rule:** used for a balance sheet date only if a verified row exists for that same date. No
  carry forward and no 400-day rule, because it moves with the gold price and the stock held. A verified row
  for another date gives one fact line ("Gold on loan Rs X crore as of <date>; not in EV or ROIC: no figure
  for <date>") and a reason. No lease figures: not added. No gold rows: output unchanged.
- **TITAN checks (code text search of TITAN_FY26.pdf, no LLM):**
  (a) consolidated balance sheet, PDF page 374: "(ii) Gold on loan 17.2 16,070 7,810" (FY26, FY25), matching
  the public figure the owner gave (16,070 / 7,810).
  (b) double count 1: borrowings on that page 93 (non-current) + 11,285 (current) = 11,378; the lake for
  2026-03-31 (consolidated XBRL) has the same 93 + 11,285. Gold on loan is not inside borrowings in March
  2026: pass. In the March 2026 XBRL, gold on loan appears to sit inside TradePayablesCurrent (18,934),
  which is not in EV or invested capital (not verified).
  (c) double count 2: finance costs note, PDF page 430: "Gold on loan {refer note 17.2} 320 174" listed under
  interest expense, total finance costs 1,180 / 953. Its cost is in finance costs, which EBIT adds back: pass.
  (d) no TITAN results PDFs are stored; no September gold figures can be entered yet.
- **Open item, September 2026 (not verified):** the lake's TITAN borrowings_current jumps from 11,285 (March
  2026) to 24,191 (September 2026) while trade payables fall from 18,934 to 3,932 and other current financial
  liabilities rise from 2,530 to 13,536. Gold on loan may have moved inside borrowings or other liabilities
  in the September XBRL. Check (b) must be repeated for 2026-09-30 before a September gold row is added;
  stage A EV and invested capital for September 2026 may already include it.
- **R&D materiality, 1% rule:** share = latest fiscal year R&D / 12-month revenue to the ROIC date. Under 1%:
  one short line "R&D is X.X% of revenue: not material for this company (rough ROIC with it capitalised:
  Y%)"; features still stored. 1% or more: the full rough sentence plus the share. R&D uses the lead invested
  capital (with gold on loan when present). TCS: narrow 0.1% (not material), wide 1.0% (about 1.01%, kept).

## TITAN gold on loan for September 2025 and 2026 (21 Nov 2026)

- **Source:** TITAN results PDFs (board meeting outcome), saved by the owner from a browser: half year to
  30 Sep 2025 (board meeting Monday 3 Nov 2025) and half year to 30 Sep 2026 (board meeting Thursday 5 Nov
  2026), stored as data/annual_reports/TITAN_2025-09-30_results.pdf and TITAN_2026-09-30_results.pdf (data/
  is not in git). A curl download from titancompany.in got a 406 bot-filter page; not worked around.
- **Checks (code text search, no LLM):**
  30 Sep 2026, consolidated balance sheet page 11: "(ii) Gold on loan 12,278 16,070". Borrowings 74 + 24,191,
  same as the lake (difference 0). 30 Sep 2025, page 16: labels and values are in separate text columns; the
  value column in order reads borrowings 9,099, gold on loan 16,088, lease 377; both liability sub-totals add
  up (3,337 and 35,890). Borrowings 547 + 9,099, same as the lake. Gold on loan is not inside borrowings on
  either date: the September 2026 open item from 20 Nov is closed (the jump in borrowings is real bank debt).
  The March columns in both PDFs (16,070 and 7,810) match the annual report.
- **XBRL tag holding gold on loan (not verified):** 30 Sep 2025 in trade payables to other creditors
  (18,342 = 16,088 + 2,254); 30 Sep 2026 in OtherCurrentFinancialLiabilities (13,536 = 12,278 + current lease
  486 + other 772). The tag changes between filings. EV and invested capital use only equity, borrowings and
  cash, so neither tag changes our numbers.
- **Odd numbers kept as printed (not verified):** the Sep 2026 text shows "Other financial liabilities m";
  772 is worked out from the sub-total 48,962. Sep 2025 XBRL current financial liabilities 29,524 = PDF
  29,901 less the current lease 377 (filed under other current liabilities 6,034 = 5,657 + 377).
- **Rows added by the owner** (report_facts add, verified, published_at = filing day): 2025-03-31 7,810;
  2025-09-30 16,088; 2026-03-31 16,070; 2026-09-30 12,278.
- **TITAN as of 20 Nov 2026** (12 months to 2026-09-30; ROIC averages 2025-09-30 and 2026-09-30; leases from
  FY26 and FY25 annual reports, 3,173 and 2,681; gold 12,278 and 16,088):
  EV 452,676 / 455,849 / 468,127 crore; EV/EBITDA 43.0x / 43.3x / 44.5x; ROIC 24.7% / 22.5% / 15.6%
  (before leases / including leases / including leases and gold on loan). Gold on loan fell from 16,070 to
  12,278 in six months while current borrowings rose from 11,285 to 24,191: TITAN seems to have moved funding
  from gold loans to bank debt (not verified), so the "before leases" EV already carries more debt.

## Valuation stage C step 1: cost of capital, and ROIC against it (23 Nov 2026)

- **Inputs, owner-entered:** gsec_10y, mature_erp, india_crp, india_default_spread in
  src/smt/assumptions/cost_of_capital.json, each with value (percent), source, source_date, entered_on.
  Each `python -m smt.assumptions set` writes a new version; the old file goes to history/ (never
  overwritten), like desks/weights. Never guessed, never fetched from the web. Shipped empty (kept as
  history/cost_of_capital_empty.json). Values outside 0.3 to 25 are refused, so 0.0645 typed for 6.45% is caught.
- **As-of rule:** a run on date D uses the latest version entered on or before D (by entered_on date, then
  version number). No look-ahead: inputs entered on 23 Nov are not used for a run dated 20 Nov.
- **Stale limits (by source_date):** G-sec older than 45 days (bond yields move weekly); the three
  Damodaran inputs older than 400 days (published once a year, updated mid-year). Stale is flagged in the
  text and the gaps, not refused. A missing input means no cost of capital, with the reason.
- **Formula:** risk-free = G-sec - India default spread. Cost of equity = risk-free + beta x (mature ERP +
  India CRP). Cost of debt (before tax) = 12-month finance costs / average debt. WACC = E/(E+D) x cost of
  equity + D/(E+D) x cost of debt x (1 - tax rate), market value weights. Spread = lead ROIC - WACC.
- **Why the default spread is taken off:** the Indian government bond yield already holds India's default
  risk, and the country risk premium holds it too (Damodaran's CRP is built from the default spread). Using
  the full G-sec yield with the CRP would count it twice. Tested: a test fails if it is not taken off.
- **Beta rule and its limits:** raw = 1-year beta to Nifty 50 from daily closes (the same function the
  market_beta analyst stores; reverse_valuation calls it directly because the desks run in parallel and
  today's stored value may not exist yet). Base = 0.67 x raw + 0.33 (Blume: betas drift towards 1), kept
  inside 0.6 to 1.5; low and high = base -/+ 0.2. Labelled rough: one year of prices is noisy (R2 on
  23 Nov: TCS 0.13, TITAN 0.37, M&MFIN 0.26); an industry beta from peers comes later.
- **Cost of debt rule:** debt = borrowings, plus lease liabilities, plus gold on loan, following the view
  that leads ROIC in capital_returns (same dates, same rules; valuation.lead_capital repeats its steps and a
  test checks both give the same ROIC and debt). Average over the ROIC dates. Used only inside 4% to 15%;
  outside, or debt zero or missing: cost of equity only, no WACC and no spread, with the reason. When the
  lead view is before leases, the text says finance costs include lease interest that the debt does not.
- **Weights:** E = market value (share count x latest close, as relative_valuation); D = debt on the latest
  date. Tax rate = the one ROIC uses.
- **Lenders:** no WACC (debt is raw material). ROE (as capital_returns) against cost of equity low/base/high.
- **Analyst reverse_valuation** (equity research, step 1): views neutral, facts only. Added to the desk and so
  to the call logger: it adds new rows from now on; stored history is not changed; desk weight is 0.
- **First run, as of 23 Nov 2026** (inputs: G-sec 7.2116% CCIL 6.94% GS 2036, 20 Nov 2026; mature ERP 4.23%,
  India CRP 2.85%, default spread 1.87%, Damodaran, 5 Jan 2026; risk-free 5.34%; prices to 13 Nov, flagged
  more than 7 days old):
  TCS: beta raw 0.75, base 0.83; cost of equity 9.8-12.7% (base 11.2%); cost of debt 12.8% (finance costs
  1,328 / average debt 10,338, leases only; not verified why finance costs exceed lease interest); weights
  99/1; WACC 9.8-12.6%; ROIC 74.6%; spread +62.0 to +64.8 points.
  TITAN: beta raw 1.02, base 1.01; cost of equity 11.1-13.9% (base 12.5%); cost of debt 4.5% (1,521 / 34,066,
  with leases and gold on loan; near the 4% floor, gold loans are cheap, not verified); weights 92/8; WACC
  10.4-13.0%; ROIC 15.6%; spread +2.6 to +5.2 points.
  M&MFIN (lender): beta raw 1.45, base 1.30; cost of equity 13.1-16.0% (base 14.5%); ROE 13.8%; spread -2.2
  to +0.6 points.

## Valuation stage C step 2: what the current price assumes (23 Nov 2026)

- **Label:** "what the price assumes, not a forecast or a fair value". Views stay neutral. Inputs are the
  lead view of capital_returns (valuation.lead_capital: EBIT, tax rate, ROIC of every view) and the WACC
  low/base/high from step 1. Lead EV = market value + lead-view debt on the latest balance sheet date +
  minority interest - cash, bank balances and current investments (same as relative_valuation's lead EV).
  Any input missing (no WACC, EBIT <= 0, no positive EV): not computed, with the reason.
- **No-growth share:** NOPAT0 / WACC divided by lead EV, for WACC low/base/high. NOPAT0 = 12-month EBIT x (1 -
  tax rate). At or above 100%: "the price assumes no growth, or a fall in profit".
- **Implied growth model:** NOPAT grows at g a year for N years (10, and 15 for the lead case).
  Reinvestment = NOPAT x g / R (R = return on new capital), free cash flow = NOPAT x (1 - g / R). Terminal
  value at year N = NOPAT(N+1) / WACC, where NOPAT(N+1) = NOPAT(N) x (1 + g) is earned by the capital put in
  during year N. Discounted at WACC, end of year. Check: g = 0 gives NOPAT0 / WACC exactly (tested).
- **Why the terminal value uses return = cost of capital:** after year N the advantage is assumed gone, so
  new capital earns only WACC. Growth then adds no value: with R = WACC, NOPAT(N+1) x (1 - g/WACC) /
  (WACC - g) = NOPAT(N+1) / WACC for any g. No terminal growth input is needed, and the price cannot hide a
  forever-growth assumption in the terminal value (the usual way a DCF is made to fit).
- **R cases:** (a) R = lead ROIC; (b) each other ROIC view the stock has, labelled by view (TITAN: including
  leases and gold on loan, including leases, before leases). R <= WACC: growth adds no value, not solved.
- **Solver:** bisection on g from -10% to +60% (value rises with g when R > WACC), stopping within 1e-10 x EV.
  First version stopped on a fixed rupee amount and returned the first midpoint (25%) on small units;
  caught by a test before use and changed to a tolerance relative to the EV.
- **60% limit:** no g up to 60% gives the EV -> "no growth rate up to 60% a year explains the price under
  these assumptions", no number printed, nothing stored. Value above the EV even at -10%: said so, no
  number. 60% for 10 years is about 110x NOPAT; beyond that the model says nothing useful.
- **Comparison:** latest year-on-year growth in 12-month revenue and EBIT, only if 8 quarters are loaded;
  else "not loaded" with the count. Long history and peers later.
- **Lenders:** no cash flow model (lending is the operating cash flow). Implied lasting ROE = g + P/B x
  (cost of equity - g), from P/B = (ROE - g) / (cost of equity - g) (Gordon on book value). Growth cases:
  g = 0, and g = risk-free ("long-run growth assumed equal to the risk-free rate"), for cost of equity
  low/base/high. Cost of equity <= g: not computed. P/B = market value / owners' equity on the latest
  balance sheet date.
- **Features:** val_no_growth_share (base WACC), val_implied_growth_10y (lead R, base WACC), _10y_low and
  _10y_high (lead R at WACC low and high), val_implied_growth_15y (lead R, base WACC); lenders
  val_implied_roe (g = risk-free, base cost of equity).
- **First run, as of 23 Nov 2026** (prices to 13 Nov, flagged; 5 quarters loaded, so no year-on-year
  comparison; numbers printed as they are, not verified):
  TCS: lead EV including leases 830,071 crore (includes minority interest 1,008); NOPAT 52,314; no-growth
  share 56.1% (49.9% to 64.1%); implied growth 10 years at ROIC 74.6%: 6.7% / 9.1% / 11.4% (WACC low / base /
  high); at ROIC before leases 87.5%: 6.6% / 8.9% / 11.2%; 15 years lead: 5.3% / 7.3% / 9.2%.
  TITAN: lead EV including leases and gold on loan 468,127; NOPAT 7,279; no-growth share 13.2% (11.9% to
  14.9%); implied growth 10 years at ROIC 15.6% (lead): 38.2% / 44.9% / 53.4%; including leases 22.5%: 32.4% /
  36.5% / 40.8%; before leases 24.7%: 31.6% / 35.4% / 39.3%; 15 years lead: 27.9% / 32.6% / 38.5%.
  M&MFIN: P/B 1.45x; implied lasting ROE 19.1% / 21.1% / 23.2% (g = 0) and 16.7% / 18.7% / 20.8% (g = 5.34%);
  last 12 months' ROE 13.8%.

## Scoring engine: desk views to a verdict per horizon (23 Nov 2026)

- **Replaces the stub** in graph.py that always said "no call". Plain code in src/smt/scoring.py; no LLM.
- **Weights:** per desk and horizon, in a versioned file desks/weights/verdict.json (same history/ rules as
  desk weights; calibrate.write_weights can write it). Shipped with every weight 0: no desk view has been
  scored against outcomes yet. With all weights 0 for a horizon, the call is "no call" and the reason says
  so ("no desk has a proven edge for this horizon yet ... weights version"). A verdict from unproven rules
  would look like advice.
- **Score:** sum(w x sign x strength x confidence) / sum(w); confidence = sum(w x confidence) / sum(w), over
  desks with weight above 0 (the desk lead's rule, one level up). Desks pointing opposite ways are listed.
- **Thresholds, fixed before use** in the same file: consider needs score >= +0.10 and confidence >= 0.30;
  avoid needs score <= -0.10 and confidence >= 0.30; else no call. 0.10 is twice the desk lead's neutral band
  (0.05); 0.30 is the cap on untested rules' confidence. Both are my starting choices for the owner to
  review; they matter only once a weight is above 0.
- **Blocks (no call, with the reason):** price missing, latest close more than 7 days before as_of, or older
  than the Nifty 50's latest close; a desk with weight above 0 missing or with no built analyst (no facts).
  Desks with weight 0 that are not built do not block; they are listed under "not checked".
- **Reported:** each horizon has its call, confidence (0 for no call) and reasons (desk contributions,
  disagreements, score against thresholds, blocks). The verdict carries weights_version and not_checked:
  open items (review veto not applied, data grade placeholder, kill criteria not set), desks not built, and
  every desk's data gaps. Schema: two new optional fields on Verdict; old stored verdict JSON still reads.
- **Call history:** not changed. New verdict rows carry the verdict weights version in weights_version
  (previously empty for verdict rows).
- **Open items:** review veto (task 3), data grade (task 4), kill criteria (sentinel).
- **First run, 23 Nov 2026:** TCS, TITAN, M&MFIN: no call on every horizon (all weights 0; also price to
  13 Nov, more than 7 days old).

## Stock report: one command, one page (23 Nov 2026)

- **Command:** `python -m smt.report SYMBOL [--as-of YYYY-MM-DD]` (default today, India time). Runs the graph
  once (no LLM: the desk leads use their template summaries), then writes reports/<SYMBOL>_<as_of>.md and
  .html and prints the Markdown. reports/ is in .gitignore. The HTML is one self-contained file (inline
  CSS, no scripts, no outside fonts).
- **Layout, same order in both files:** 1 header (symbol, stock type, as-of, latest price and its date, data
  grade, engine commit); 2 verdict per horizon, "No call" first when there is no call, reasons under each;
  3 key numbers grouped by the five questions (clean numbers, cash, returns, price, what the price
  assumes); 4 each desk (views, notes, conflicts) then each analyst (finding as written, views); 5 the
  verdict's full "not checked" list; 6 sources (each evidence item, plus the verified annual report facts
  current on the as-of date, with dates); 7 footer "Facts and views from code. Not investment advice.
  Weights version X."
- **No-recompute rule:** every number in the key numbers table is a feature stored by an analyst in this run
  (formatted only). Dates and the latest price come from the run's report text. Missing prints "not
  available" plus the analyst's reason when one matches, never 0 or blank. To print ranges without
  recomputing, reverse_valuation now also stores the ends it already computed: val_cost_of_equity_low/high,
  val_roic_spread_low/high, val_roe_spread_low/high, val_implied_roe_low/high. A test checks every table
  value against its stored feature.
- **Playbook:** lenders get no leases, gold, R&D, free cash flow, cash conversion, accruals, ROIC, WACC, EV,
  EV/EBITDA, FCF yield, no-growth share or implied growth rows; they get ROE, return on assets, credit cost,
  cost of equity, ROE spread, P/B and implied ROE. Real estate adds EBIT excluding other income and the
  "lumpy profit" note. Gold on loan rows appear only for a stock with gold on loan facts or text.
- **Banned words:** buy, sell, target, fair value, recommend (whole words, any case). The page is checked
  before writing; a hit stops the write. To pass, the step 2 label changed from "not a forecast or a fair
  value" to "not a forecast and not an estimate of what the stock is worth".
- **Display rounding:** multiples print with one decimal (P/B 1.5x on the page; the reverse valuation text
  prints the P/B it uses as 1.45x). Same stored number.

## Independent review, code part (24 Nov 2026)

- **Where:** src/smt/review.py, called by graph.py's review node between the desks and the verdict. No LLM.
- **Evidence auditor:** every analyst report that is not a "not built yet" stub needs at least one evidence item,
  and each item must point to something in the lake: a filing (financials/<id>/<period end>, published by the
  as_of close), a price series (prices_daily/<id>, a price on the evidence date) or a report fact
  (report_facts/<id>/<item>), dated on or before as_of. The schema already refuses late evidence when a report
  is built; the auditor is a second line for reports that skipped validation.
- **Set-aside rule:** a report that fails keeps its text on the page, marked "no valid source", but its views
  count as neutral: the review rebuilds that desk's view with the desk lead's own rule (no LLM) and the
  verdict uses the rebuilt desk. The call logger records the desk views after review. If a desk with weight
  above 0 has every analyst set aside, that is a review veto.
- **Number re-checker, separate code path:** its own SQL on the raw lake rows and its own arithmetic; it imports
  no analyst helper and not the financials loader. Re-checked: market value (shares from the latest quarter's
  paid-up capital / face value x latest close), 12-month revenue, 12-month reported profit, P/E, P/B, ROE,
  EBIT, borrowings, cash (cash + bank balances + current investments), EV before leases. Lenders skip
  revenue, EBIT, borrowings, cash and EV (dropped by their playbook). Compared only with features stored by
  this run (known on the as_of date). To have something to compare, relative_valuation now also stores
  val_revenue_ttm, val_borrowings and val_cash.
- **Tolerance:** 0.5% for amounts; 0.05 in the unit shown for ratios (P/E and P/B in x, ROE in percentage
  points). Not tuned to the data: a real fail is printed with both values and "not verified".
- **Critical:** market value, 12-month reported profit, EV before leases. A critical fail is a review veto: every
  horizon "no call", first reason "review veto: <what failed>".
- **Consistency:** a quantity printed by two analysts (borrowings, cash, net debt by view, reported and owners'
  profit, share count) under the same label for the same date must match; a clash is a fail. Different labels
  (for example "cash and current investments" vs "cash, bank balances and current investments") do not clash.
- **One debt and cash definition (fix found in review):** financial_trend now prints cash as "cash, bank
  balances and current investments" (the valuation definition: cash must be filed; missing parts are left
  out and named), net debt and debt to equity "before leases", and, when the figures exist, "including leases"
  or "including leases and gold on loan", with capital_returns' rules for the same balance sheet date. New
  features: fin_net_debt_before_leases, fin_debt_to_equity_before_leases, fin_net_debt_incl_leases[_gold],
  fin_debt_to_equity_incl_leases[_gold]. The old fin_net_debt (borrowings - cash - current investments) and
  fin_debt_to_equity keep their names and old definitions, so stored history keeps its meaning.
- **Open items:** "review unit not built" removed; "review: LLM reviewers not built" added.
- **Stock page:** new "Checks" section after the verdict: review veto; re-checker and auditor lines, fails
  first; every "Check:" sentence from an analyst, with its name; stale or missing data flags. No new maths.
- **First real run, 24 Nov 2026:** TCS, TITAN, M&MFIN: every re-check passes with the same value to the rupee
  shown; consistency passes; no veto. The momentum analyst is set aside for all three: prices end on
  13 Nov, too old for it to compute, so it printed "not computed" with no evidence item (its views were
  neutral anyway).

## Data office part 1: freshness clerk and coverage grader (24 Nov 2026)

- **Where:** src/smt/data_office.py. collect() is the only function that reads the lake; the freshness table and
  the grades are pure functions of that snapshot. graph.py's data office node calls it and replaces the
  placeholder grade B. A run with no lake at all (tests, dry runs) keeps grade B and says "no data lake: data
  not graded".
- **Due rule (listing rule, not verified against the regulation text):** a quarter's results are due 45 days
  after the quarter end; the March quarter 60 days after. The latest due quarter is the latest quarter end
  whose due date is on or before as_of.
- **Latest fiscal year (my reading):** the latest 31 March on or before as_of. Annual report facts count only for
  rows dated 31 March, so September gold on loan rows do not stand in for a fiscal year. From April until a
  company's annual report facts are entered, its fundamentals grade is B at best.
- **Freshness table:** prices (latest close, age, bars in the last 400 days), Nifty 50 prices, quarterly results
  (latest quarter, count, basis, latest due quarter and whether loaded), balance sheet and cash flow (filed for
  March and September; stale if the latest due one is missing), annual report facts (latest fiscal year with
  verified rows, count), cost of capital inputs (version, stale). Each row fresh / stale / missing with a reason.
- **Grading rule (same for every stock):** price grade C if no price or latest close more than 30 days old; B if
  8 to 30 days old or fewer than 250 bars in the last 400 days; else A. Fundamentals grade C if no filings,
  fewer than 4 quarters, or the latest quarter more than one quarter behind the latest due quarter; B if 4 to
  7 quarters, no verified annual report facts for the latest fiscal year, or the latest due quarter not loaded;
  else A. Overall = price grade, capped at B when fundamentals are B or C.
- **Why only the price grade can refuse:** a stock with prices but no filings must still run the market activity
  desk so the daily call log keeps it (106 of 115 index stocks have no filings loaded today). Its page says
  "fundamentals: grade C, <reason>". Scoring adds one block: a desk with weight above 0 whose data domain has
  grade C (equity research: fundamentals; market activity: prices) blocks the call for that horizon.
- **Verdict:** carries the overall, price and fundamentals grades and their reasons. "data grade is a
  placeholder" removed from the open items.
- **Evidence auditor fix:** a report that computed nothing (no evidence, neutral views, and it says "not
  computed" or states no figure) is listed as "not computed: <its text>", not as a fail, and is not set
  aside. A report that states a figure or a non-neutral view without a valid source is still a fail.
- **Safety check:** all 115 stocks recorded by the call logger (13 Nov 2026) re-graded on that date: none
  would be refused (all overall B: prices A or B, fundamentals B or C).
- **Test change:** one existing test (lender routing) used a lake with filings but no prices; it is now graded C
  and refused, so the test passes an explicit grade, as it is about routing.
- **First run, 24 Nov 2026:** TCS, TITAN: B (prices B, 11 days old; fundamentals B, 5 quarters). M&MFIN: B
  (also no verified annual report facts). ABB (no filings): B (prices B, fundamentals C), runs, not refused.

## Portfolio and position desk (26 Nov 2026)

- **What:** src/smt/analysts/portfolio.py, desk "portfolio" with four analysts: position_size, overlap,
  holding_context, thesis_tracker. Code only, facts only: every view neutral. Weight 0 in verdict.json, so it
  cannot change a call or a score. For a stock that is not held, each analyst says "not held" and nothing else;
  the evidence auditor skips those reports, and the call logger adds portfolio rows only for held stocks
  (stored history unchanged).
- **Inputs:** latest stored holdings on or before the run date for the account alias in
  src/smt/assumptions/portfolio_limits.json (quantity, average price, holdings date) and stored daily closes.
  Market value = quantity x latest close. A holding with no stored price is "not covered": listed and left out
  of the maths. The book is built once per run date and reused.
- **Risk share formula:** daily returns over the last 250 trading days on dates common to all covered holdings
  (fewer than 120: not computed); sample covariance matrix S; weights w by market value. Portfolio variance
  w'Sw, volatility sqrt(252 x w'Sw). Risk share of stock i = w_i x (S w)_i / (w'Sw); the shares add up to 100%.
  Correlation with the rest = correlation of the stock's returns with the other holdings' returns combined at
  their rescaled weights. Portfolio beta = cov(portfolio, Nifty 50) / var(Nifty 50) on the same dates.
- **Limits are owner settings:** single stock 10%, single sector 30%, top five 50%, labelled "owner settings,
  starting values". They state how concentrated the owner is willing to be; no data can measure that, so the
  owner sets them (versioned file). The page says "above the X% limit" or "inside the limit" and never tells
  anyone to trim. Sector = industry from the stored index member list; none stored: "sector not known" (no
  sector limit check for it).
- **Why no purchase dates:** stored holdings carry quantity and average price only, no trade history, so the
  holding period and the long-term date are "not available: stored holdings carry no purchase dates (needs
  trade history)". Not estimated; no tax amounts. Wording: "purchase price" and "purchase dates", because
  "buy" is a banned word on pages (the first real TITAN page was stopped by the check).
- **Thesis store:** dataset "theses" through an adapter (`python -m smt.thesis set / show`), append-only. The
  analyst prints the latest thesis and its date, or "no thesis recorded". Checking it against facts needs the
  LLM reviewers (later).
- **Privacy:** the broker client id is never printed or stored; holdings are read by account alias only.
  Holdings, theses and reports stay in data/ and reports/ (not in git). Tests use made-up holdings only.
- **Pages:** stock page gets "Your position" after "Checks" only when the stock is held (section numbers follow
  on; the portfolio desk is not repeated under desks). `python -m smt.report --portfolio` runs the engine
  once per holding and writes reports/portfolio_<date>.md and .html: holdings table (weight, risk share,
  sector, gain %, data grade, verdict per horizon), sector weights, risk, limits, not covered. Numbers only
  from the runs' stored features and the position_size / overlap text; banned words checked.
- **First real run, 26 Nov 2026 (holdings of 12 Nov, closes of 13 Nov):** 21 holdings, 21 covered. Top five
  66.6% (above 50%); two holdings above 10%. Portfolio volatility 19.2% a year, Nifty 50 15.6%, beta 1.06.
  Sector not known for 83.5% of the money: most holdings (and the index ETF) have no industry in the stored
  Nifty 100 list, so the sector limit check covers little (not verified beyond that lookup).

## Portfolio fixes: diversified funds, owner sector map, sector check coverage (26 Nov 2026)

- **Diversified funds:** portfolio_limits.json (new version 2026-11-26.2; old kept in history/) has an owner list
  "diversified_funds". A holding in it gets sector "diversified fund", is not tested against the single-stock
  limit (printed "diversified fund, single-stock limit not applied"), and still counts in weights, risk share
  and the top five. NIFTYBEES is the only entry (owner confirmed it is an index fund). Corrected 30 Nov 2026: the owner
  did not confirm it; see "Value range" below.
- **Owner sector map:** src/smt/assumptions/sector_map.json, symbol -> sector, owner-entered with
  `python -m smt.assumptions sector SYMBOL "Sector name"`; each entry writes a new version and keeps the old one in
  history/. Shipped empty; never filled or guessed by code. Lookup order: diversified fund list, owner map,
  stored index industry, "sector not known".
- **Sector limit:** neither "diversified fund" nor "sector not known" is tested against the single-sector limit
  (neither is a sector). position_size prints "Sector limit check covers X% of the money; Y% has sector not known
  (and Z% is in diversified funds), which the check does not cover", and the portfolio page shows it next to the
  limits.
- **Real run, 26 Nov:** the sector check covers 16.5% of the money; 62.0% sector not known, 21.5% in the index fund.
  Breaches: NYKAA 27.5% above the 10% single-stock limit; top five 66.6% above 50%.

## Earnings quality: the code part of "Forensic accounts" (26 Nov 2026)

- **Analyst:** earnings_quality on the equity research desk (src/smt/analysts/earnings_quality.py). Facts and
  "Check:" lines only; views neutral. Uses the financials loader. Limits in
  src/smt/assumptions/earnings_quality.json, labelled "starting values, judgement not measured": exceptional items
  above 10% of profit before tax either way; other income above 25%; effective tax rate below 18% or above 32%;
  receivables or inventories growing more than 10 points faster than 12-month revenue. A value exactly at a limit
  is inside it.
- **Items:** for the 12 months to the latest quarter, and the 12 months a year earlier when 8 quarters are loaded:
  exceptional items / profit before tax, other income / profit before tax, tax / profit before tax (the standard
  company rate about 25% printed as context, not verified). Non-lenders: receivable, inventory and payable days =
  average of opening and closing balance / 12-month revenue x 365 (inventory and payable days labelled "on revenue,
  not cost of goods", since cost of goods is not in the loaded filings); cash cycle; a year earlier when the
  balance sheets one and two years back and revenue a year back exist, else "one year only".
- **Jeweller rule:** a stock with any verified gold on loan row gets no payable days and no cash cycle: "not computed:
  trade payables hold gold on loan in some filings" (TITAN's September 2025 XBRL put it there).
- **Not repeated:** accruals, cash conversion and profit against revenue growth stay with earnings_power and
  financial_trend; the stock page's Checks section already gathers every "Check:" line. That page now reads a Check
  sentence to its end, so decimals ("17.5%") no longer cut it short.
- **Not done (printed):** capitalised costs, depreciation changes, related-party deals, auditor remarks, revenue
  recognition: they need the annual report notes (later).
- **Lenders:** items 1 to 3 only. Real estate: all, with a lumpy-revenue note. Missing input: "not computed" with the
  reason, never zero. Features: eq_exceptional_share, eq_other_income_share, eq_tax_rate, eq_receivable_days,
  eq_inventory_days, eq_payable_days; shown under "Cash" on the stock page.
- **First run, 26 Nov 2026 (not verified):** TCS: exceptional items -5.9% of profit before tax, other income 6.9%,
  tax rate 24.9%, receivable days 85, inventory days 0, payable days 19, cash cycle 66 days. TITAN: -1.1%, 14.1%,
  23.8%, receivable days 6, inventory days 171, payable days and cash cycle not computed (gold on loan). M&MFIN:
  -2.8%, 1.4%, 25.8%. No Check line for any of them. Re-checker and consistency: all pass, no fail.

## Value range: what-if value under stated assumptions (30 Nov 2026)

- **Where:** valuation question 5, added to src/smt/analysts/reverse_valuation.py (no new analyst). Code only, no
  LLM. Reuses value_with_growth from step 2, so the table and the implied growth use one model.
- **Company table:** growth 0%, 5%, 10%, 15%, 20%, 30%, 40%, 50% a year for 10 years x WACC low / base / high.
  Return on new capital = lead ROIC; after year 10 new capital earns only the cost of capital. Equity value = model
  EV - lead-view debt - minority interest + cash, bank balances and current investments (same date and lines as the
  lead EV); / share count from share_count (the one relative_valuation uses). Cell = "Rs value (price is X%)", X =
  today's price / value. Price = market value / shares (equals the stored close). So at the implied growth rate the
  model EV is today's lead EV and the value per share is today's price (tested).
- **Edge cells:** a column where return on new capital <= WACC shows only the 0% row; other rows "growth adds no
  value here". Equity value <= 0: "no positive value". No WACC, EBIT <= 0, no lead EV, no share count or no cash:
  "Value range: not computed (reason)". Flags: stale price (older than 7 days), real estate (not reliable).
- **Why the engine never picks a growth case:** which growth a company will deliver is a judgement about the future,
  not a measured fact; no backtest supports any rule for it, and one printed number would read as a fair value (and
  as a verdict). The table shows what each case is worth, marks only the row nearest today's price (a fact about the
  price, not a choice), and prints the implied growth under it. Choosing is the owner's job (scenarios below).
- **Owner scenarios:** src/smt/assumptions/scenarios.json, shipped empty, versioned like cost_of_capital (old file to
  history/; a run on D uses the latest version entered on or before D; a case entered after D is not used).
  `python -m smt.assumptions scenario SYMBOL bear --growth 8 --years 10 --return lead` (or --return 18 for 18%).
  Checks: growth -10% to 60%, years 10 or 15, return 1% to 200% or lead. Used only when bear, base and bull are all
  entered: value per share at base WACC, the WACC high-to-low range, price as % of each, and margin of safety against
  the bear case = 1 - price / bear value (negative when the price is above it). Label "Owner's scenarios, entered
  <date>". None: "no owner scenarios entered". Some but not all: "incomplete ... not used". Never filled by code.
- **Lender table:** lasting ROE 10% to 22% (2-point steps) x cost of equity low / base / high, growth = risk-free
  (as step 2). P/B = (ROE - g) / (cost of equity - g) (Gordon growth on book value, the standard justified P/B);
  value per share = P/B x book value per share (owners' equity on the latest balance sheet / share count). Cost of
  equity <= g or ROE <= g: "not computed". Last 12 months' ROE printed under it. Owner scenarios are not used for
  lenders (they are growth and return on new capital cases).
- **Features (new only):** val_whatif_value_g0, val_whatif_value_g10, val_whatif_value_g20 (base WACC, per share);
  val_scenario_bear, val_scenario_base, val_scenario_bull, val_margin_vs_bear (only with all three scenarios);
  lenders val_whatif_value_roe14, val_whatif_value_roe18. Existing features unchanged.
- **Stock page:** new block "Value range" under "What the price assumes", headed "What-if value under stated
  assumptions. Not a forecast.": feature rows, the table (read back from the analyst text by whatif_tables, no maths
  in the page), and the analyst's notes (bridge, stale price, implied growth, scenarios).
- **NIFTYBEES wording fix:** portfolio_limits.json said NIFTYBEES was "confirmed by the owner". It was not. New version
  2026-11-30 says "NIFTYBEES listed as a Nifty 50 index fund (public knowledge, entered by the build chat on 26 Nov
  2026; owner to confirm)"; 2026-11-26.2 kept in history/. Behaviour unchanged. Open item: owner to confirm.
- **First real run, 30 Nov 2026 (closes of 13 Nov, stale; not verified):** re-checker and consistency pass, no veto.
  TCS: lead ROIC including leases 74.6%; WACC 9.8% / 11.2% / 12.6%; price Rs 2,410; 0% growth Rs 1,587 / 1,404 /
  1,262; nearest row 10% (Rs 2,562 at base, price 94%); implied growth 6.7% / 9.1% / 11.4%. TITAN: lead ROIC
  including leases and gold on loan 15.6%; debt in the bridge Rs 39,716 crore; price Rs 4,855.30; 0% growth Rs 368 /
  281 / 211 (price 1,320% to 2,296%); nearest row 40%; implied growth 38.2% / 44.9% / 53.4%. M&MFIN: book value per
  share Rs 197.79, price Rs 287.50, growth = risk-free 5.34%; ROE 14% Rs 186 and 18% Rs 272 at base cost of equity
  14.5%; nearest row ROE 18%; last 12 months' ROE 13.8%. No owner scenarios entered for any of them.

## report_facts schema v2: value_text column (1 Dec 2026)

- **Why:** the forensic notes items include categories (auditor opinion, emphasis of matter) and a name (auditor
  firm). report_facts could only store a number. Owner chose option 1 of three (new nullable column; the others were
  encoding categories as item names, or a separate dataset).
- **Change:** REPORT_FACTS version 1 -> 2, new nullable `value_text` (string). Dataset gets `added_nullable`: a column
  added later that older adapters may leave out (filled empty in `_to_table`); every other column is still required
  by `conform`.
- **How it was moved (owner's safeguards, in order):**
  1. Backup: data/lake copied to data/lake_backup_2026-12-01 (2,727 files, 17,784,712 bytes, `diff -r` identical).
     Not in git (data/ is ignored).
  2. No LLM: `smt.data.migrate` only runs each adapter's parse() on the stored raw payload (the LLM extraction's raw
     holds the pages sent and the model's answers). The LLM client is blocked while it runs (a call would raise).
  3. Rebuilt into a scratch lake first: 41 raw files (annual_report_llm, owner_review, owner_correction,
     owner_entry), each raw file's rows keep the ingested_at of its stored parse so "newest ingestion wins" is
     unchanged. Compared the rows readers see, column by column (instrument, item, fiscal year end, value, unit,
     page, quote, verified, published_at, extractor, check_note, source, source_ref, raw_sha256, ingested_at).
  4. Result: rows before 61, rows after 61, differences 0; value_text empty on all 61 (TCS 25 rows: 11 LLM, 11
     confirmations, 1 correction, 2 owner entries; TITAN 36: 11 LLM, 20 confirmations, 5 owner entries; 39 verified).
  5. Then written into data/lake (v2 folder next to v1): same result, 61 / 61 / 0. v1 folder checksum the same before
     and after (not changed, not deleted). Full test suite passed. TCS and TITAN pages as of 30 Nov re-run: whole
     page identical to the v1 pages apart from the engine commit line (TCS ROIC including leases 74.6%, EV including
     leases Rs 830,071 crore, leases Rs 11,283 crore; TITAN ROIC including leases and gold on loan 15.6%, EV Rs 468,127
     crore, leases Rs 3,173 crore, gold on loan Rs 12,278 crore).
- **Backup and v1 folder:** kept until the owner says otherwise.

## Forensic notes extraction: filed-on dates and the real run (1 Dec 2026)

- **Filed-on date rule (owner):** use the date on the owner-entered rows for the same report; stop if none or if the
  dates disagree. Check before the run (dates stored in UTC; a filing day is stored as 18:30 UTC, the end of that
  day in India): TCS_FY26 LLM rows and owner entries both 2026-05-15; TITAN_FY26 LLM rows and owner entries both
  2026-07-03. The 2026-11-15 and 2026-11-20 dates are on owner confirmation rows (published_at = time of confirmation,
  by design), not on LLM rows. So no mismatch was found; the suspected item "published date on LLM-extracted rows
  may be the extraction day" was checked and is not borne out for these two reports. No existing row was changed.
- **Run:** cap 40,000 tokens per report (SMT_LLM_MAX_TOKENS_PER_RUN). Dry run estimate 38,501 (16,693 TCS + 21,808
  TITAN). Used 24,544 (TCS 11,351 in 3 calls; TITAN 13,193 in 4 calls); no cache hits. LLM returned 10 facts, all
  passed the code checks (0 failed). Failed rows would be stored as not verified (pipeline rule, owner's choice).

## Forensic notes: evidence checks, two items found by code, the forensic_notes analyst (1 Dec 2026)

- **Items (report_facts, consolidated, from the annual report):** numbers `contingent_liabilities_total`,
  `related_party_loans_outstanding`, `related_party_purchases`, `related_party_sales`, `borrowing_costs_capitalised`
  (LLM copies a printed total with its quote; code checks the number is in the quote and the quote on the page);
  categories `auditor_opinion` (unmodified | qualified | adverse | disclaimer) and `emphasis_of_matter` (yes | no);
  name `auditor_firm` (must sit inside a signature quote with "Chartered Accountants").
- **Category rule:** a category is only one of its fixed list, with an exact quote from the page that shows it
  (unmodified needs "true and fair view" and no modified-opinion words; emphasis "yes" needs "Emphasis of Matter" or
  "we draw attention"). "No" is never taken from the LLM: code decides it (the words are on no page of the
  consolidated auditor's report) and the row waits for the owner. Not found is stored as not found, never "no".
- **Found by code search, no LLM (owner's decision 3):** `contingent_unquantified_matter` = "yes" when a labelled
  matter (a), g., a bullet or a tab-led sub-heading) in the consolidated contingent liabilities note has no amount
  anywhere in its text ("Refer note N" alone is a cross-reference, not a matter); `auditor_other_matter` = "yes"
  when the consolidated auditor's report has an "Other Matter" heading on a line of its own. Quote = the first
  sentence, sliced from the page text (word for word; abbreviations such as Rs., No., Ltd. do not end a sentence).
  "no" carries no quote and waits for the owner; a missing note or report is "not found". A quote whose numbers show
  a gap from the PDF text layer ("1 366") is never stored or printed. Command: `python -m smt.report_facts code`.
  Rule of thumb, not verified on other reports: the TCS CSC claim is counted as quantified because later paragraphs
  give amounts; the TCS letter of comfort is the matter found.
- **Owner's evidence checks before confirming (code only):** A) related-party rows: the owner's first rule (ignore
  the first number as a note reference) failed all four rows because the first number is the Tata Sons column;
  re-run counting all four columns: the last number equals the sum on all four rows, confirmed. B) TITAN note 30 is
  in the consolidated statements; the Rs 179 crore (FY25 Rs 254 crore) is the total of quantified disputes a) to f)
  (they add up); item g) (CaratLane, Enforcement Directorate show cause notice) has no amount; confirmed on the
  owner's second decision. C) No "Emphasis of Matter" in either consolidated auditor's report, "Material Uncertainty"
  only in standard wording: both "no" rows confirmed. On the owner's instruction, code-found "yes" rows whose quote
  code found word for word on the page were confirmed (TCS and TITAN unquantified matter, TITAN Other Matter); the
  TCS Other Matter "no" row has no quote and waits for the owner.
- **Analyst `forensic_notes` (equity research desk, code only, verified rows only):** latest fiscal year with any
  forensic row. Ratios: contingent liabilities / net worth (owners' equity at the year end), related-party loans /
  net worth, related-party purchases / total expenses, related-party sales / revenue, borrowing costs capitalised /
  finance costs (year figures: 4 quarters, else the full-year figure filed in March). A ratio strictly above its limit
  gives a Check. Lenders: contingent share printed, no check (guarantees are part of a lender's business). Opinion not
  "unmodified", emphasis "yes", Other Matter "yes" and an unquantified contingent matter "yes" give a Check with the
  quote (first 300 characters) and the page; no amount is computed from them. Firm printed; two verified years with
  different firms give "auditor changed"; one year only is a gap. An item with no verified row is "not found in the
  annual report facts" (could_not_check), with "a row waits for the owner's review" only when a pending row has a
  value. Views neutral. Features fn_contingent_share, fn_rp_loans_share, fn_rp_purchases_share, fn_rp_sales_share,
  fn_borrowing_costs_capitalised_share. Earnings quality's "not done" list no longer names the covered items.
- **Limits** (`src/smt/assumptions/forensic_limits.json`, version 2026-12-01, "starting values, judgement not
  measured"): contingent 20% of net worth, related-party loans 5% of net worth, related-party purchases 10% of total
  expenses, related-party sales 10% of revenue, borrowing costs capitalised 25% of finance costs.
- **Stock page:** "Governance and forensic" block in key numbers (ratios from stored features; yes/no and firm read
  from the analyst text); Check lines flow into the Checks section. The Check pattern keeps a “quote” whole, so a
  quote with ". A" inside is not cut. Two bugs found on the real pages and fixed before merge: "(yes|no)" matched the
  "no" in "not found"; "waits for review" was shown on rows that were never found.
- **Point in time:** owner confirmations are known from the time they were made (17:35 to 18:05 IST on 1 Dec, after
  the close), so pages as of 1 Dec do not use them and pages as of 2 Dec do. Not changed: this is the rule.
- **Token use for the forensic notes:** 24,544 tokens in the real run (cap 40,000 per report, 80,000 total); the
  evidence checks, the code items and all confirms used none.

## Red team agent and the scraping rule (4 Dec 2026)

- **Red team before every merge (owner's decision, 1 Dec 2026).** `.claude/agents/red-team.md` (Claude Code subagent:
  Markdown with YAML front matter `name`, `description`, `tools`). Tools: Read, Grep, Glob, Bash. The file format
  has no way to limit Bash to read-only commands (not verified that a per-command pattern works in the `tools` line),
  so the read-only limit is in its brief: git read commands, grep and pytest only; never edit, commit or push.
  Output at most 12 lines: BLOCK (hard rules only), RISK, OK, each with evidence. It does not vote on design: a
  written rule, else a small test of both ways, else the owner. CLAUDE.md working rule added: run it before every
  merge, fix every BLOCK or ask the owner, log RISK items here, end the reply with its note as it is.
  A subagent file written during a session is only picked up by a new session (not verified otherwise), so in the
  session that created it the brief was run through a general-purpose agent with the file's text as its prompt.
- **Scraping rule (owner's decision, 1 Dec 2026).** Hard rule 3 now lets code read other sites unless their terms
  of use or robots.txt forbid automated access, with a site register (`src/smt/sources/site_register.json`,
  shipped empty), a re-check every 90 days, a stop at any login, paywall, CAPTCHA or block, at most one request per
  5 seconds per site and an honest client name. Paid APIs, official sources and the ban on unofficial API wrappers
  are unchanged; collected data keeps a lower trust tag.
- **Enforced in code:** `smt.sources.site_guard.before_fetch(url)` refuses a host with no entry, an incomplete
  entry, allowed = "no", a check older than 90 days or dated in the future, and waits so requests to one host are
  at least 5 seconds apart (per process); it returns a User-Agent that says it is an automated research client (no
  personal details). `check_response` stops at HTTP 401, 402, 403, 407, 429, 451 or CAPTCHA / login / paywall words.
  A test scans `src/` and fails if a module imports an HTTP library without calling `before_fetch`; only
  `sources/kite.py` (paid licensed API) is exempt. No site added, no scraper built, nothing fetched.
- **Red team RISK items on this branch (4 Dec 2026) and what was done:**
  1. The guard test passed if "before_fetch(" appeared in a comment, and missed `from urllib import request` and
     curl/wget: fixed. The test now parses each module and needs real calls, covers more HTTP libraries, and refuses
     curl/wget in strings.
  2. Nothing made scrapers call `check_response`: fixed. The same test needs both calls in any module that imports an
     HTTP library.
  3. Whether official NSE/BSE fetches need the register is not settled. Rule 3 names only "other sites", so official
     sources are outside the register. A future NSE/BSE fetcher would still fail the test unless it calls both guard
     functions or is exempted by name: open item for the owner.
  4. Loose PDFs in the repo root could be committed by `git add .`: `/*.pdf` added to .gitignore (root only). The
     files themselves were not touched.
  5. docs/agent_tree.html was not updated: fixed (LOG entry).
  6. The owner's decision on rule 3 is recorded only in these lines. Its source is the owner's message in the build
     session of 4 Dec 2026, quoting the decision of 1 Dec 2026. Logged here as the record.

## Forensic second pass: TCS contingent liabilities, TITAN related parties (4 Dec 2026)

- **TCS note 20 (pages 227 to 229), by code first.** No contingent total is printed. The word "total" appears only in
  the next note's subsidiary table on p229. Amount lines in the note: 13 (capital commitments; indirect tax demands
  1,446 / 1,190; claims not acknowledged as debts 301 / 248; the CSC case, already provided for, with several US$
  amounts). "Direct tax matters: Refer note 17" points to p224 to 225 (583 / 1,073; a further 318 / 318 is "not
  included above", indemnified by the seller of TCS e-Serve).
- **Listed items, added by code:** new path `python -m smt.report_facts items` (`extract_contingent_items`,
  `sum_item_rows`). The LLM lists each contingent item with label, year, value and quote, and never a total. Code
  checks each item (quote on the page word for word, number in the quote), adds the items per year only when every
  item of that year passes, and stores the total as needs review with "sum of N listed items, added by code", the item
  list and a count check (items against amount lines in the note; year-pair statements printed too). Pages sent: 225
  (note 17, by the note's own reference), 227, 228. Result: FY26 Rs 2,330 crore (583 + 1,446 + 301), FY25 Rs 2,511
  crore (1,073 + 1,190 + 248). Not confirmed: the owner's count check fails (3 items against 13 amount lines; the extra
  lines are capital commitments and the provided-for CSC case). The owner decides which count rule applies.
- **TITAN related parties (note 34, pages 444 to 449), by code first.** The transactions table (pages 446 to 449) and
  the balances table (page 449) have columns Relationship | FY26 | FY25, one line per party. There is no total column
  and no total row, some lines show one number only (the year can't be told from the text), and no loans balance is
  listed (inter-corporate deposits appear only as transactions: placed 32 and redeemed 175 in FY25). Under the
  printed-total rule the LLM could only answer "not found", so no call was made (0 tokens). The rows stay not found.
- **Budget:** dry run estimate 6,101 (TCS only, under the 12,000 limit); real run 5,214 tokens.
- **Red team RISK items on this branch (4 Dec 2026) and what was done:**
  1. The meaning of `contingent_liabilities_total` changed: it is the printed total, but a code sum is now stored
     under the same name. Kept one name, on the owner's instruction ("stores the total"). The contract
     (docs/DATA_CONTRACT.md) now says a code sum is allowed when no total is printed, always marked "sum of N listed
     items, added by code". The analyst prints "(code sum of listed items, no printed total)", reading check_note,
     or source_ref after a confirm. current_facts now also returns source_ref.
  2. Each item's year was not checked by code: fixed. For "X crore and Y crore as at <date> <year> and <year>" on the
     page, X belongs to the first year and Y to the second, and a swap fails the item (test added). The TCS items
     all pass; the stored rows were rebuilt from the cached answer at 0 tokens.
  3. The count check compares different scopes: the 13 amount lines are note 20 only, while the direct tax item
     comes from note 17. So it can't come out equal for TCS: open item for the owner (which count rule).
  4. An item worth exactly 0 was listed without its value: fixed (`is not None`).
  The red team also found that the year-pair pattern could let the rupee letter "H" swallow a digit ("H248" read as
  48). It was caught by the new test and fixed in both patterns.

## Owner's decisions: TCS contingent total, site register scope, TITAN related parties (7 Dec 2026)

- **TCS contingent liabilities (owner's decision).** Use all three items. `contingent_liabilities_total` for TCS is the
  code sum: Rs 2,330 crore (2026-03-31) and Rs 2,511 crore (2025-03-31), confirmed with the note "code sum of 3 listed
  items (direct tax, note 17; indirect tax and other claims, note 20); no printed total; excludes Rs 318 crore
  indemnified, capital commitments and the CSC case already provided for". The count rule (items = amount lines in
  the note) is dropped: it cannot hold when items sit in two notes. Removed from `sum_item_rows`,
  `extract_contingent_items` and the `items` command (`amount_lines` and `year_pair_statements` deleted with their
  test). Kept: quote on the page word for word, number in the quote, and the year check. Before the confirm, the
  rows were rebuilt from the cached answer (0 tokens) and all six items passed all three checks (each one also fails
  when its year is swapped). This settles the open item from 4 Dec (red team RISK 3).
- **Site register covers every web fetch (owner's decision).** Official sites (NSE, BSE, company sites, rating
  agencies) need a register entry like any other site. The only exemptions are paid licensed APIs (Kite) and files
  the owner downloads by hand. nseindia.com stays hand-download only (no entry, so code may not fetch it). The
  site_guard docstring, the register's note and the test say this; a test checks that NSE, BSE, a company site and
  a rating agency are refused while the register is empty. No site was added. This settles the open item from
  4 Dec (red team RISK 3 of the scraping branch).
- **TITAN related parties (owner's decision): leave as not found.** New command `python -m smt.report_facts notfound
  SYMBOL:item:fy --reason ... --note ...` (adapter `OwnerNotFound`) appends a row with no value, verified false,
  check_note "not found: <reason>", extractor "owner", published_at the time of the decision, and the old check note
  in source_ref. It refuses to cover a row that has a value or is verified. The analyst prints the reason only for
  such owner rows (code-found rows keep "not found in the annual report facts"), so the page shows "not found: the
  note prints no total" for TITAN related-party purchases, sales and loans outstanding (FY26).
- **Open item (owner's decision to log):** TITAN related parties have no printed total (note 34, p444 to 449: columns
  Relationship | FY26 | FY25, no total column or row; no loans balance). Revisit if the owner later allows a code sum
  of the listed parties, as was done for the TCS contingent items.
- **Red team RISK items on this branch (7 Dec 2026) and what was done:**
  1. The `notfound` CLI had no test of the path that writes to the lake: fixed. A new test runs
     `main(["notfound", ...])`, reads the row back, re-runs the LLM checks (reparse) and checks the decision survives,
     the point-in-time view before the decision, and that a row with a value is refused.
  2. The lake rows written from the CLI (TCS confirms, TITAN not found) are not covered by tests, and the claim that
     all six TCS items pass the year check (and fail when swapped) needs the PDF, which is not in git. Logged: the
     check was run in the build session against data/annual_reports/TCS_FY26.pdf (pages 225 and 227) and printed for
     the owner; tests cover the same checks on a made-up page.

## Business model, part 1: segments from the results filings (7 Dec 2026)

- **Tags found (Part 0, latest stored file of each stock, quarter to 30 Sep 2026; printed for the owner).** The
  segment names are in `DescriptionOfReportableSegment`; members are `ReportableSegments<n>Member`, and the same member
  is used on every axis. Revenue: `SegmentRevenue` on ReportableSegmentsAxis. Result: `SegmentProfitLossBeforeTaxAndFinanceCosts`
  on ReportableSegmentsFinanceCostsAxis (profit before tax and finance costs). Assets: `SegmentAssets` and liabilities:
  `SegmentLiabilities` (instants, on ReportableSegmentAssetsAxis / ReportableSegmentLiabilitiesAxis). Inter-segment:
  `InterSegmentRevenue` with no member (TITAN files 0; M&MFIN files it; TCS does not file it). Unallocated: TITAN files
  a fifth member "Corporate (unallocated)" with revenue and result. Other plain lines (no member):
  `SegmentRevenueFromOperations`, `SegmentFinanceCosts`, `OtherUnallocableExpenditureNetOffUnAllocableIncome`,
  `SegmentProfitBeforeTax`, `NetSegmentAssets`, `NetSegmentLiabilities`. Every file has both the quarter and the year to
  date. TCS files segment assets and liabilities as 0 for every segment and the total.
- **New dataset `segment_values`** (contract v1), so `financials` does not change. The plain reader is untouched; a
  separate parser (`parse_segment_values`) reads the same file. The year-to-date fix for older files is applied the same
  way. Before and after the real rebuild, the stored financials were the same (7,128 rows, same hash, same files), and a
  test compares the financials table of one file loaded the old way and the new way.
- **Reload from stored raw only:** `python -m smt.data_cli rebuild segment_values [--symbols ...]` re-parses the
  stored raw results files (no download). New loads (`data_cli results`) also store segment values.
- **Reconciliation rule (owner's):** per period, segment revenue less the inter-segment line (if filed) must be within
  0.5% of revenue from operations for the same period, or the period's segment rows are stored with reconciled = false
  and are not used. Decisions inside it: (1) a member whose name says "unallocated" or "unallocable" is an unallocated
  line, not a reportable segment: it is left out of the sum and the shares, and printed apart. Without this, TITAN would
  fail in every period (gaps +0.6% to +2.3%); with it, it reconciles in every period (gaps +0.21% to +0.37%) except the
  Mar 2026 file. (2) In that file the member is named "Corporate" only. The name is not guessed to be the same line, so
  that quarter and year (gaps +0.68% and +0.63%) are not reconciled and not used: TITAN's 12 months use 3 quarters.
  Open item for the owner. (3) All-zero assets or liabilities in a period are read as not reported (TCS), never stored
  as zero. (4) Two members with one name (FINCABLES, Sep 2025) are kept apart as "name (member)", never added together.
- **Analyst `business_model`** (equity research desk, code only, views neutral): latest 4 quarters with segment
  figures, reconciled quarters only; when fewer than 4 reconcile, it uses those and says how many. Shares are of total
  segment revenue (reportable segments only); margin = result / revenue (none for lenders); profit concentration =
  largest result / total segment result (not computed when the total is not positive). Segments are matched across
  quarters by name without footnote marks ("(refer note 4)", "#", "*"); the latest name is shown. TITAN's Dec 2025 and
  Jun 2026 files say "Jewellery (refer note 4)", and M&MFIN's Sep 2025 file says "Others #". Year on year only with
  8 quarters loaded (5 are loaded). Features: bm_top_segment_share, bm_top2_segment_share, bm_top_profit_share,
  bm_segment_count. Evidence: one segment_values item per quarter used (the evidence auditor checks for reconciled rows
  known by that date); with none used, the results filing. A "Business mix" block opens the key numbers on the page.
- **Limits** (src/smt/assumptions/business_model_limits.json, v2026-12-07, "starting values, judgement not measured"):
  largest segment above 70% of segment revenue; one segment above 80% of segment profit; any segment with a loss.
  Lenders get the same Check lines (the owner's rule names only "no margin" for lenders), so M&MFIN shows both
  concentration Checks.
- **Red team RISK items on this branch (7 Dec 2026) and what was done:**
  1. A missing unallocated figure could print as "Rs 0 crore": fixed. Each item is summed only when every used
     quarter has it, else "not filed for <quarter>" (test added).
  2. Profit concentration could pass 100% when a segment loses money (net total as the base): fixed. With a
     loss-making segment, the base is the profits of the profit-making segments, and the text says so with the net
     total beside it (tests: 480 / 600 = 80.0%; 100 against -50 gives 100.0%, not 200%).
  3. Shares are of gross segment revenue, which includes inter-segment revenue where filed (M&MFIN: Rs 253 crore
     over 4 quarters, about 1.1%): now stated in the text, with the amount, because the filing does not split it by
     segment (test added).
  4. TITAN's Mar 2026 quarter would reconcile (+0.39%) if "Corporate" were read as the unallocated line. Kept as the
     owner's open item; until then TITAN uses 3 quarters, which are not consecutive.

## Owner's decisions on segments, and one-off items (7 Dec 2026)

- **Unallocated rule widened (owner's decision).** A segment member is the unallocated line if its name says
  "unallocated" (or "unallocable"), or if the same company files a member "<Name> (unallocated)" in other periods and
  this period only reconciles within 0.5% when "<Name>" is left out. Decided per period; result rows share the period
  and balance sheet rows follow the quarter with the same end date. The known names come from the company's other
  stored filings (the rebuild reads them all first; a new load reads the stored segment_values) and are kept in the
  raw file's manifest entry, so a re-parse gives the same answer. Re-run: TITAN Mar 2026 quarter +0.39% (was +0.68%)
  and FY26 +0.30% (was +0.63%), both reconciled now. TITAN's block uses 4 quarters: Jewellery 90.1% of segment
  revenue, top two 96.4%, Jewellery 86.3% of segment result. The unallocated line under its two names is shown as one
  line (revenue Rs 1,012 crore, result Rs 478 crore over the 4 quarters). Stored financials unchanged (7,128 rows,
  same hash). Tests: the "<Name> (unallocated)" case, and "Corporate" kept a segment when leaving it out does not fix
  the sum (both when the period reconciles with it and when it fails both ways).
- **Lenders (owner's decision):** segment shares are printed, but no concentration Check lines, because a lender
  earning most of its revenue from lending is normal. A segment with a loss still gives a Check. M&MFIN's two
  concentration Checks are gone.
- **report_facts schema v3** (needed for several one-off rows in one quarter, since the key had no room for them):
  nullable entry_ref (in the key), after_tax_value and booked_in. Moved like v2: backup data/lake_backup_2026-12-07
  (2,838 files, `diff -r` identical); rebuilt from the stored raw payloads with no LLM into a scratch lake first
  (63 raw files, 101 rows before, 101 after, 0 differences), then into data/lake (same: 101 / 101 / 0). The v2 folder
  checksum is the same before and after, and v1 and v2 are kept. migrate.compare now compares value_text like other
  columns and checks only the columns added since the old version are empty; the migration list now includes
  owner_not_found and owner_one_off.
- **One-off rule.** Item one_off_item, owner-entered through report_facts (`smt.report_facts oneoff`): quarter end,
  amount before tax (+ gain, - loss), after-tax amount only if the filing states it, where it is booked, exact quote,
  page. It is stored as proposed (verified = false). It is confirmed on the owner's behalf only if code finds: the
  quote on the page word for word; the amount in the quote; the quote itself calling it one-time or non-recurring;
  and, when booked in other income, the amount not larger than that quarter's other income. `confirm --entry` refuses
  any other row. An item the filing does not clearly call one-time or non-recurring is not stored; it is listed for
  the owner as a possible one-off.
- **Tax range.** Profit before one-off items = reported owners' profit - after-tax one-offs in the 12 months. When an
  after-tax amount is not stated: one end removes the full pre-tax amount (no tax on it), the other removes it net of
  the 12-month effective tax rate (tax / profit before tax). The features _low and _high are the smaller and larger
  profit, whatever the sign of the item. P/E _low comes from the higher profit. One-off share of profit before tax
  uses the sum of the absolute pre-tax amounts, so a gain and a loss cannot cancel. Limit one_off_share 5%, a starting
  value (earnings_quality.json v2026-12-07; v2026-11-26 kept in history/).
- **Why EBIT is not adjusted here.** EBIT, ROIC, EV and the reverse valuation keep their values (owner's rule). The
  owner's instruction says to change only the profit-based measures in this task. A one-off in an operating line
  would also need its own share in each quarter's EBIT and a tax view per item. So an item booked in an operating line
  (not other income, not exceptional) gets a Check line saying EBIT is not adjusted. Existing features keep their
  values, and a stock with no one_off_item rows only gains the "not checked" line "one-off items: no results notes
  loaded" (TCS and M&MFIN pages compared line by line: only that line, plus M&MFIN's lender decision).
- **TITAN, Sep 2026 results (Part A, code search of the PDF, notes to the consolidated results p16-18):**
  - Note 6 (p17): labour codes, "Considering the materiality and regulatory-driven, non-recurring nature of this
    impact, the Group had presented such incremental impact amounting to f 101 crore as an exceptional item in the
    consolidated financial results for year ended 31 March 2026." Stored and confirmed: -101 crore, exceptional items,
    after tax not stated. Quarter end 2026-03-31, because the note gives the FY26 total; the filed XBRL books it as
    -152 crore (Dec 2025 quarter) and +51 crore (Mar 2026 quarter). Both quarters are inside today's 12 months. From
    the Dec 2026 quarter on, the Dec 2025 part leaves the window while this row stays in it (open item).
  - Note 9 (p18): the NCI put option liability was remeasured, a gain of 671 crore, shown in the P&L as its own line
    "III. Fair value change of put option liability over NCI" (not in other income of 145, not exceptional). The
    filed XBRL puts it inside OtherIncome (816 = 145 + 671). The filing does not call it one-time or non-recurring;
    the press release (p3) calls it a "non-operational Ind-AS credit". Not stored: possible one-off for the owner.
  - Customs duty: only in the press release (p3, p4): "custom duty gains of 536 crores for Q2FY27 and 943 crores for
    H1FY27", taken out of Jewellery India EBIT (2,281 against 1,745), so it sits in operating profit. The line is not
    named and it is not called one-time. Not stored: possible one-off for the owner. The P&L's own 536 is finance
    costs.
  - Cross-check by code: other income per quarter (XBRL) Sep 2025 112, Dec 2025 151, Mar 2026 184, Jun 2026 146,
    Sep 2026 816 (PDF: 145 + 671 on its own line). Unallocated segment result Sep 2025 -27, Dec 2025 -8, Mar 2026
    -141, Jun 2026 -1, Sep 2026 628, consistent with the 671 gain sitting in the corporate line (not verified).
- **Red team RISK items on this branch (7 Dec 2026) and what was done:**
  1. No as-of or missing-case tests for one-offs: fixed. Tests added: a row published after as_of is not used; owners'
     profit missing gives "not computed"; no tax rate gives no range.
  2. The page did not say that unverified items (TITAN's Rs 671 crore NCI put option credit, 9.5% of owners'
     profit, and the Rs 536 crore customs duty gain) are still inside "profit before one-off items": the analyst
     now says "Only verified one-off items are removed; anything else in the filings is not checked here." The two
     items are listed for the owner as possible one-offs (here and in agent_tree). They are not on the page, because
     the rule says not to store them.
  3. The labour-codes row (-101 at 2026-03-31) will be wrong once the Dec 2025 quarter (-152) leaves the window: a
     code guard is added. When the one-offs booked in exceptional items differ by more than Rs 1 crore from the
     exceptional items filed in the same 12 months, a Check line says so (test added; today -101 = -152 + 51, so
     TITAN shows no Check).
  4. agent_tree and BLUEPRINT still said one-off items were to come: fixed.
  5. "Owners' profit before one-off items" sat under "Reported profit", which includes minorities: its basis now
     names the owners' profit it starts from (TITAN: Rs 7,033 crore, the same as reported).

## Core profit, second version: three classes of company-identified items (8 Dec 2026)

- **Lesson: the first rule moved the number the wrong way.** v3 stored an item only if the filing called it one-time.
  For TITAN that removed a Rs 101 crore charge and kept two gains (Rs 671 crore and Rs 536 crore), so the "adjusted"
  P/E went down (61.3x to 60.4x) when cleaning the profit should have pushed it up (to 71.2x to 72.7x). A rule that
  only accepts one wording sees only the items companies like to call one-time (mostly charges). The page now prints a
  direction line (reported -> core, with the sign) so a reader sees at once which way an adjustment moved.
- **Three classes (owner's rule).** one_time: the filing calls it one-time, non-recurring or exceptional.
  non_operating: the company calls it non-operational, or it is a fair value or remeasurement gain or loss on its own
  line outside operating profit. management_excluded: the company's own results release removes it from operating
  profit or EBIT, and it is booked inside an operating line. The engine does not judge: it stores the class, the
  company's quote, the document (results notes or press release), the line booked in and the line the filed XBRL puts
  it in, and prints all of it. Code checks the class words in the quote (smt.sources.owner_review.CLASS_WORDS).
- **report_facts schema v4**: one_off_class, document, xbrl_line (nullable, added). Moved like v2 and v3: backup
  `data/lake_backup_2026-12-08` (2,911 files, identical), scratch rebuild first, then the real lake: 65 raw files,
  103 rows before and after, 0 differences; the v3 folder is unchanged (checksum of its files 400fffbc… before and
  after). A v3 payload parses byte for byte as before (tested); a row with no class counts as one_time, since v3
  stored only rows the filing called one-time or non-recurring.
- **Reconciliation rule.** A management_excluded row is confirmed only if a reconciliation in the filing proves the
  amount: a stated "excluding" figure equals the reported figure minus the items, within Rs 2 crore; both figures'
  quotes must be on their pages word for word with the number in the quote, this row's amount must be one of the items,
  and the reported figure must match the filed XBRL figure within Rs 1 crore when it is loaded. The quote alone is not
  enough (PDF text can be garbled: "af ,536 crares"). Printed on the row's check note.
- **After-tax amount from a stated tie.** When the release states profit after tax excluding an item, after tax =
  reported profit after tax - that figure (both quotes checked). Given as `--ties` (JSON) on `smt.report_facts oneoff`.
- **Exceptional items rule.** The filed quarterly exceptional items line gives the amount and the timing. A row booked in
  exceptional items is a label and explanation only and is never removed again. This drops the year-end timing problem
  of the labour codes row (it no longer moves any number). The guard stays: a Check when the labelled rows differ from
  the filed line for the 12 months by more than Rs 1 crore.
- **Core profit** (earnings_power) = reported owners' profit - filed exceptional items (before tax effect, as the
  existing core profit does) - after-tax amounts of the verified rows in the 12 months not booked in exceptional items.
  Range when an after-tax amount is not stated (full pre-tax amount, or net of the 12-month effective tax rate). Filed
  exceptional items missing for a quarter: not computed (missing is never zero).
- **EBIT and lead ROIC with items excluded by management removed** (capital_returns): EBIT - the pre-tax
  management_excluded rows inside operating lines; ROIC on the same invested capital and tax rate as the lead view.
  non_operating rows that the filed XBRL puts inside other income are already out of EBIT (EBIT takes other income
  out), so they are not taken out again; a non_operating row on its own line with no XBRL line known gives a Check.
- **Reverse valuation maths unchanged.** A Check says the amount of management_excluded items inside NOPAT and that
  implied growth is understated (a gain) or overstated (a loss).
- **Other income share (earnings_quality).** eq_other_income_share_adj leaves out non_operating rows the filed XBRL puts
  inside other income (profit before tax unchanged), and the other income Check uses it when it exists. The old
  feature keeps the filed share. The 5% company-identified items Check uses all three classes.
- **Feature names.** New: ep_core_profit (_low, _high), val_pe_core_low / _high, val_earnings_yield_core_low / _high,
  val_roe_core (_low, _high), val_ebit_ex_items, val_roic_ex_items, eq_other_income_share_adj. val_pe_core already
  existed (core P/E before exceptional items, 60.4x for TITAN), so it keeps that meaning and value, and the new core
  P/E is stored only as _low and _high (equal when exact). The v3 features (ep_profit_ex_one_offs, val_pe_ex_one_offs,
  val_roe_ex_one_offs, …) keep their old values: computed by the v3 rule on one_time rows only, no longer printed.
- **Page wording.** "before one-off items" becomes "core (company-identified items removed)". Rows sit directly under
  the reported ones, each followed by a direction row for profit and P/E.
- **Banned-word check skips filing quotes.** The page check for verdict words now leaves out text inside curly quotes
  (“…”). The engine uses them only around filing quotes checked word for word (one-off rows and forensic_notes
  quotes): TITAN's own P&L line is "Fair value change of put option
  liability over NCI". The engine's own words are still checked (tested).
- **confirm --raw.** A re-proposed row carries its filing date, which can be older than an earlier confirm of the same
  key, so a plain confirm would copy the old row. `confirm --entry X --raw <sha prefix>` confirms that exact proposal.
  Used once: the TITAN labour codes row, re-proposed with class one_time and document results_notes.
- **TITAN rows confirmed on the owner's behalf** (every check passed): nci-put-option +671 (non_operating, results notes
  p18, own line, XBRL other income; after tax 2,393 - 1,722 = 671); customs-duty +536 (management_excluded, press
  release p4, operating profit; reconciliation 3,000 - 671 - 536 = 1,793 = stated profit before tax excluding them,
  difference 0; the filed XBRL profit before tax is 3,001); labour-codes -101 (one_time, results notes p17, label only).
- **Hand sums vs ours.** Owner's core profit about Rs 5,900 to 6,055 crore; ours Rs 5,927 to 6,055 crore. The low end
  differs because the filed exceptional items (-101) are added back before tax, as the existing core profit does
  (owner's low end appears to add back 101 x (1 - 23.8%) = 77). P/E 71.2x to 72.7x (owner about 71x to 73x). Lead ROIC
  with the customs duty gain removed 14.8% (owner about 14.7%): 15.6% is rounded on the page; unrounded lead ROIC
  x 9,016 / 9,552 gives 14.8%. Not adjusted to match.
- **Red team (8 Dec 2026): no BLOCK items; RISK items and what was done:**
  1. Part of TITAN's customs duty gain is not removed: the press release (p3, note c) says profits include customs duty
     gains of 536 crore for Q2FY27 and 943 crore for H1FY27, so about 407 crore sits in the Jun 2026 quarter, inside the
     12 months. Not stored: this filing gives no H1 or Q1 "excluding" figure, so 407 cannot pass the reconciliation
     rule from it (the Q1 FY27 results filing is not loaded), and 943 - 536 is a sum the filing does not state. Left
     for the owner. If removed: EBIT about Rs 8,609 crore and lead ROIC about 14.1% (page: 9,016 and 14.8%); core profit
     would fall by 310 to 407 more. The page says only verified items are removed.
  2. Edited tests dropped some printed-text checks: added back. test_core_profit now checks the range note ("net of the
     12-month effective tax rate 25.0%") and the full core P/E sentence in relative_valuation.
  3. The banned-word exemption covers every “…” span, forensic_notes quotes too: kept (both are filing quotes checked
     word for word); this entry now says so.
  4. "earnings yield 1.4% to 1.4%": fixed. A range is printed once when both ends print the same (TITAN now shows
     "earnings yield 1.4%").

## Business model part 2: revenue by geography and customers above 10% (9 Dec 2026)

- **Where it is (code search of the PDFs, no LLM).** TCS FY26: note 19 "Segment information", consolidated pages 225-229.
  The geography table is on page 226 ("Information regarding geographical revenue is as follows:"; the PDF text puts the
  heading at the bottom of the page): rows Americas (1), Europe (2), India, Others; columns "Year ended March 31, 2026"
  then "Year ended March 31, 2025" (FY26 first); a printed Total (2,67,021 and 2,55,324). Footnotes on page 227 give
  USA and UK revenue (not stored). Major-customer sentence, page 227: "No single customer represents 10% or more of the
  Group's total revenue for the years ended March 31, 2026 and 2025, respectively." TITAN FY26: note 27 "Segment
  information", consolidated pages 432-436. Table f) "Geographical information" on page 434, heading "Revenue
  (including other income)": rows India, Others {refer note (b) below}; FY26 column first; printed Total (88,136 and
  60,942). Note (b) on page 435 says markets outside India are not shown apart because none is above 10% of segment
  revenue or assets: that is about markets, not customers. No major-customer sentence in the consolidated segment note:
  "not found", never "no".
- **Extraction.** geography_revenue: one LLM call per report on the geography page only (the listed-items pattern: the
  LLM lists region rows with quotes and adds nothing). Code checks each row: quote on the page word for word, unit stated,
  the number in the quote, the region label in the quote, and the year (the row's amounts are read in the order of the
  last two year headings above the row: exactly one amount per year column, the value in its year's column). Footnote
  marks "(1)" and "{refer note (b) below}" are not amounts. A number with a gap in the PDF text ("25 907") fails and is
  printed as it is, "not verified". The printed total is read by code (the first "Total" line after the last region).
  The filed revenue from operations for each year is saved in the raw payload (Extraction.refs) so a re-parse gives the
  same result. major_customer: code only, the sentence in the consolidated segment note with a customer word, 10% (or
  ten per cent) and "revenue"; "no" when it denies, "yes" when it does not deny and names a share or amount (else held
  for review). Rows are stored with entry_ref = the region without footnote marks; report_facts stays v4 (two new item
  names only).
- **Confirming rule.** A year's region rows carry "proposed region row, every check passed" only when every row passes
  and the regions equal the printed total (within half a crore per row, for rounding) and filed consolidated revenue from
  operations within 0.5%, and the table states no other basis (words such as "including", "other income", "before",
  "excluding", "net of", "gross" between the year headings and the first row, or in the heading line). `report_facts
  geoconfirm` confirms only such years (all rows at once), and the major-customer row only when code found the
  sentence. The analyst uses a year only when every stored region row of that year is verified.
- **Reconciliation result.** TCS FY26: Americas 1,34,998 + Europe 87,467 + India 15,775 + Others 28,781 = 2,67,021 =
  printed total = filed revenue from operations (difference 0, 0.00%): confirmed on the owner's behalf. TCS FY25: the
  region sum cannot be checked: "Others 25 907" has a gap in the PDF text (25,907 would fit the printed total 2,55,324;
  not verified) and FY25 revenue from operations is not loaded from the filed results. Not confirmed. TITAN FY26: India
  83,768 + Others 4,368 = 88,136 = printed total, but the table is "Revenue (including other income)": against filed
  revenue from operations 87,584 the difference is +552 crore (+0.63%), exactly the filed other income 552. Not confirmed
  (different basis, outside 0.5%); shown to the owner. TITAN FY25: same basis, and FY25 revenue not loaded. TCS major
  customer "no" (page 227) confirmed on the owner's behalf; TITAN major customer: not found.
- **Analyst (business_model, facts only, views neutral).** Revenue by region for the latest fully verified year: amount,
  share of the regions' total, change in share in points against the year before when that year is fully verified;
  India and outside India when the note shows India apart; the company's own customer sentence, quoted. New features
  bm_home_revenue_share (India share), bm_top_region_share, bm_major_customer (1 yes, 0 no, not stored when not found).
  The "not done yet" list drops "revenue by geography" and "customers above 10% of revenue" only when each is covered;
  "product and client detail" stays. Page: region table and the India, change-in-share and customer lines in Business mix.
- **Limits (business_model_limits.json v2026-12-09, starting values, judgement not measured; v2026-12-07 in history/).**
  major_customer_share 0.10 (the Ind AS 108 disclosure line: a verified "yes" sentence gives a Check);
  region_outside_home_share 0.50 (one region outside India strictly above it gives a Check); region_share_move 0.05 (a
  share that moved strictly more than 5 points between two verified years gives a Check). Shares are rounded to 9 places
  before the comparison so float noise cannot fire a Check at exactly the limit.
- **Real run.** TCS: Check "one region outside India (Americas) is 50.6% of revenue, above 50.0%"; India 5.9%, outside
  India 94.1%; no change in share (FY25 not verified). TITAN: "Revenue by region: not found in the verified annual report
  facts" with the reason; "Large customers: not found".
- **Token use.** Dry run estimate 2,574 (TCS) + 2,211 (TITAN) = 4,785, under the 12,000 limit. Real run 1,884 + 1,159 =
  3,043 tokens (first run into a scratch copy of the lake to check the output; the real lake was then filled from the
  LLM cache, 0 tokens).
- **Open items.** Load FY25 results so FY25 region years can reconcile (then TCS FY25 Others may be confirmed by the owner
  by hand). TITAN: whether to show revenue including other income with that label is the owner's call. Product and
  client detail not done.
- **Red team (9 Dec 2026): no BLOCK items; three RISK items, all fixed:**
  1. major_customer "no" came from any denial word in the sentence ("one customer 18%; no other customer above 10%"
     read as "no"). Now: a share other than the 10% line, or a crore amount, gives "yes"; "no" needs a denial for every
     customer ("No single customer", "None of the customers"); anything else is held for review with no answer. Tests
     for each case. TCS still reads "no" (page 227).
  2. A year's regions could be added across two extractions (a renamed or dropped region in a later report leaves the
     old verified row current). Now a year is used, and geoconfirm confirms it, only when all its rows come from one
     raw payload (a confirmed row points back to it). Test added.
  3. report_facts evidence was dated by the run; now by the row it points to (earliest of that and as_of). Test added.

## Owner's decisions on business model part 2, and capital allocation (9 Dec 2026)

- **Decision 1, basis "revenue including other income" (owner, 9 Dec 2026).** A region table may be confirmed on that
  basis when its heading says so (code reads the heading: "including other income") and its rows add up, within 0.5%,
  to filed revenue from operations plus filed other income for that year. Filed other income is now saved in the raw
  payload next to filed revenue (Extraction.refs "filed_other_income_crore"), so a re-parse gives the same answer. The
  basis is stored on each row in value_text ("basis <basis>; <how reconciled>") and printed ("Region table basis
  (FY26): Revenue (including other income), as the table heading says; ..."); shares are of the table's own total.
  Any other stated basis still stops the confirmation. Missing other income: not reconciled (never zero).
  TITAN FY26: 83,768 + 4,368 = 88,136 = printed total = revenue from operations 87,584 + other income 552 (difference
  0.00%): confirmed on the owner's behalf.
- **Decision 2, printed total only (owner, 9 Dec 2026).** When filed revenue for a year is not loaded, the year may be
  confirmed only if its regions add up EXACTLY (to the rupee) to the total printed in the same table and the total
  line reads as one amount per year column with no gap (code reads it from the page, so it is on the page word for
  word). Labelled "reconciled to the printed total only". A number printed with a gap is read as one number when it
  equals the LLM's value and sits in its year's column; the year then passes only when the rows equal the printed
  total exactly (also when filed revenue is loaded). TCS FY25: 1,27,870 + 79,487 + 22,060 + 25,907 = 2,55,324 = printed
  total exactly ("25 907" read as one number): confirmed. TITAN FY25 (basis revenue including other income): 58,368 +
  2,574 = 60,942 = printed total exactly: confirmed. Both extractions were re-run from the LLM cache (0 tokens).
- **Change in share now runs.** TCS FY26 against FY25: Americas 50.6% (+0.5 points), Europe 32.8% (+1.6), Others
  10.8% (+0.6), India 5.9% (-2.7); no move above 5 points. TITAN: India 95.0% (-0.7 points), Others 5.0% (+0.7). A year
  pair on two different bases gets no change in share ("not computed", tested).
- **As-of note.** The confirmations were made after the 9 Dec market close (10:00 UTC), so a run as of 9 Dec does not
  see them; the real run below is as of 10 Dec (look-ahead rule unchanged).

### Capital allocation: what is filed (Part A, code only)

- The cash flow statement is filed with the half-year (Sep) and full-year (Mar) results only. For TCS, TITAN and
  M&MFIN (consolidated) the three statements loaded are H1 FY26, FY26 and H1 FY27. Every filed cash flow fact is
  already in the lake (the adapter stores every non-dimension fact; a scan of the stored raw XML found no cash flow tag
  missing from financials). Nothing new was stored. Proof: financials 7,128 rows, sha256 dbfddcac323a223a before and
  after; report_facts' 402 earlier rows unchanged (b3e2cf928dcac5f4), 22 rows appended by the geography re-run and
  confirmations. Backup: data/lake_backup_2026-12-09.
- Tags used: operating cash cfo; capex = capex (PPE) + capex_intangibles; purchase of investments = OtherCashPayments
  ToAcquireEquityOrDebtInstrumentsOfOtherEntities + ...InterestsInJointVentures; sale of investments = the matching
  OtherCashReceipts tags; acquisitions = CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinesses; dividends
  dividends_paid; buybacks PaymentsToAcquireOrRedeemEntitysShares; borrowings raised = ProceedsFromBorrowings +
  ProceedsFromIssuingDebenturesNotesBondsEtc; debt repaid RepaymentsOfBorrowings; lease payments PaymentsOfLease
  Liabilities; interest paid interest_paid (financing; InterestPaidClassifiedAsOperatingActivities is shown apart as
  "inside operating cash", M&MFIN files its interest there); shares issued = ProceedsFromIssuingShares +
  ProceedsFromExerciseOfStockOptions; net change in cash IncreaseDecreaseInCashAndCashEquivalentsBeforeEffectOfExchange
  RateChanges (stored under statement "pl": its name has no cash flow hint; left as stored).
- Statement check (operating + investing + financing = net change, within Rs 1 crore): all nine statements add up
  exactly (TCS FY26 52,094 - 12,845 - 42,133 = -2,884; TITAN H1 FY27 -11,177 + 947 + 10,047 = -183; M&MFIN FY26
  -12,772 + 770 + 10,637 = -1,365).

### Capital allocation: the analyst (capital_allocation, equity research; facts and Check lines, views neutral)

- **Windows.** The latest 12 months (earnings_power's rule: half year + last full year - half year a year earlier) and
  the last full year; printed once when they are the same. Every statement a window uses must pass the check, else
  nothing is computed for that window.
- **Amounts as filed.** A tag not filed is "not filed", never zero. A filed zero is read as zero: the integrated filing
  template lists every line and these are flows where zero is plausible (no buyback, no acquisition). Owners' profit for
  the same window (4 quarters, or the filed full-year figure); when it is not available the shares of profit are not
  computed (the full year to Mar 2026 needs the Jun 2025 quarter, which is loaded; for older years it is not).
- **Borrowing gross on both sides.** Borrowings raised is a source and debt repaid a use; net new borrowing
  (raised - repaid) is its own line, so nothing is netted twice. Lines the filing does not itemise are shown as
  "not itemised" (section total minus the lines listed), never dropped (TCS puts bank deposits there: -306 crore for
  the 12 months).
- **Free cash flow** = operating cash - capex (PPE + intangibles), the same figure and label as earnings_power; the
  consistency check now compares "free cash flow" between analysts, keyed by its window (12 months, half year, year),
  because a half year and 12 months can share an end date. financial_trend's figure (operating cash - capex on
  property, plant and equipment only, for the latest statement) is now printed as "operating cash less that capex", not
  "free cash flow" (text only; no feature changes). Free cash flow after lease payments = that
  - lease payments (Ind AS 116 puts lease principal in financing).
- **Payout** = (dividends + buybacks) / owners' profit, and / free cash flow (only when free cash flow is positive).
- **Share count** from valuation.share_counts (paid-up capital / face value, the existing corporate action rule; the
  old share_count now reads from it, same result). Change over a year when a count a year earlier exists; a jump above
  20% means a suspected split or bonus and "not computed".
- **Net debt change** with financial_trend's definitions on the balance sheet a year before the window's end and at
  its end; including leases and gold on loan only when those figures exist for both dates. The full year to Mar 2026
  needs the Mar 2025 balance sheet: not loaded, so not computed.
- **Lenders**: dividends, buybacks and share count only (lending is operating cash, borrowing is the raw material); no
  Check on borrowing. **Real estate**: everything, with a note that cash flows are lumpy.
- **Odd numbers.** A gross line below zero (the 12-month sum when the half year a year earlier filed more than the full
  year that contains it) is printed as it is with "not verified". TCS purchase of investments: H1 FY26 250, FY26 0,
  H1 FY27 0, so Rs -250 crore for the 12 months.
- **Features (new):** ca_payout_to_profit, ca_payout_to_fcf, ca_net_borrowing_to_ocf, ca_share_count_change,
  ca_fcf_after_leases (latest 12 months). Lenders: ca_share_count_change only. No existing feature changed.
- **Limits (capital_allocation_limits.json v2026-12-09, starting values, judgement not measured).** payout_to_fcf 1.00;
  net_borrowing_to_ocf 1.00; share_count_rise 0.02; acquisitions_to_ocf 0.25 (strictly above gives a Check; rounded to
  9 places first). Without a limit: dividends or buybacks paid while free cash flow is negative; net new borrowing or
  acquisitions above zero while operating cash is zero or negative.
- **Not done yet** (printed): return earned on past acquisitions, buyback price against value, a multi-year record
  (they need more years of filings and other documents).
- **Page:** a "Where the cash went" block after Cash: payout rows, free cash flow after leases, net new borrowing /
  operating cash, share count change, a sources and uses table per window, and the analyst's notes.
- **Real run (as of 10 Dec 2026).** TCS, 12 months to Sep 2026: operating cash Rs 52,951 crore, capex 4,264,
  acquisitions 6,750, dividends 40,538 (78.5% of owners' profit Rs 51,608 crore, 83.3% of free cash flow Rs 48,687
  crore = earnings_power's figure), lease payments 1,960, free cash flow after leases 46,727; no borrowing; share count
  362.00 crore, +0.0%; net debt before leases -53,282 to -54,640. No Check. TITAN, 12 months to Sep 2026: operating
  cash Rs -9,031 crore, free cash flow -10,082, dividends 1,331, borrowings raised 15,569, repaid 1,391 (net +14,178);
  net debt before leases 6,182 to 21,622. Checks: dividends paid while free cash flow was negative; net new borrowing
  while operating cash was negative. M&MFIN (lender): dividends Rs 1,043 crore, buybacks 0, share count +0.0%. Re-checker
  and consistency: no FAIL on any of the three pages (free cash flow, owners' profit and share count agree).
- **Open items.** Load FY25 results (full-year net debt change, share count change and owners' profit for older years;
  a second full year to compare). Return on past acquisitions and buyback price against value. Lease-inclusive net debt
  change needs FY25 finance costs for the lease check.
- **Red team (9 Dec 2026): one BLOCK and two RISK items, all fixed before the merge:**
  1. BLOCK: the new free cash flow consistency check failed on the real lake whenever the latest statement is a full
     year (TCS as of 1 Jul 2026: financial_trend 48,424 against 48,016 elsewhere; the 408 crore gap is intangibles
     capex). financial_trend called a different quantity "free cash flow". Fixed by relabelling it (above); TCS and
     TITAN as of 1 Jul and 10 Dec 2026 now give no consistency fail. Test with a full year and intangibles capex.
  2. RISK: a line built from several tags dropped a tag not filed in every statement without saying so (capex without
     intangibles, borrowings without debentures). Now the line says "Part not filed ...: leaves out <tag> ... may be
     understated; not verified" and a gap is logged. Tested.
  3. RISK: the basis words "including other income" also matched "not including other income". Now a negation guard
     ("not" or "without" before it); such a table still blocks. Tested.

## Credit analyst: financial health (9 Dec 2026)

- **Look first (TCS and TITAN, balance sheet 30 Sep 2026, 12 months to 30 Sep 2026, consolidated).** Every input is
  filed. TCS: borrowings 0 (current 0, non-current 0), lease liabilities 11,283 (FY26 annual report), no gold rows, cash,
  bank balances and current investments 54,640, current assets 1,43,509, current liabilities 57,887, inventories 28,
  equity 1,19,994; EBIT 69,629, EBITDA 74,916, finance costs 1,328, lease payments 1,960, operating cash 52,951. TITAN:
  borrowings 24,191 + 74, lease liabilities 3,173, gold on loan 12,278 (verified, 30 Sep 2026), cash 2,643, current
  assets 61,751, current liabilities 48,962, inventories 50,861, equity 18,263; EBIT 9,552 (9,016 with the customs duty
  gain of 536 removed), EBITDA 10,524, finance costs 1,521, lease payments 997, operating cash -9,031. Not loaded: the
  12 months to Sep 2025 (quarters Dec 2024 to Jun 2025), so no year-ago cover or net debt / EBITDA.
- **Definitions reused, not written again.** Debt views and the lead view as financial_trend and capital_returns
  (before leases; + lease liabilities after the lease interest check; + gold on loan, exact date rule; lead = the most
  complete view the stock has). Cash = valuation._cash. EBIT = valuation._ebit (real estate keeps other income, its
  lead view); EBITDA = EBIT + depreciation (relative_valuation's operating EBITDA); EBIT with items excluded by
  management removed = one_offs.operating_removed, as capital_returns. 12-month cash flow = earnings_power's window,
  used against the 12-month P&L only when both end on the same date. Texts that the consistency check reads use the
  existing labels with the same values (borrowings, cash, bank balances and current investments, net debt per view);
  "current borrowings Rs" was renamed "borrowings due within a year" because the check read it as "borrowings" (a real
  clash in tests).
- **Ratios.** Per debt view: net debt, net debt / EBITDA, net debt / total equity (as financial_trend's debt to equity).
  Share of borrowings due within a year. Interest cover = EBIT / finance costs and EBITDA / finance costs; the same on
  cleaned EBIT when management_excluded rows exist. Fixed charge cover = EBITDA / (finance costs + 12-month lease
  payments). Cash / borrowings due within a year; current ratio; years to repay = lead net debt / 12-month operating
  cash ("cannot repay from operating cash this year" when it is zero or negative). Net cash: "net cash Rs X crore" and
  "not applicable: net cash" for ratios on net debt.
- **Jeweller line** (any stock with verified gold_on_loan rows): (borrowings + gold on loan) / inventories, "gold stock
  is the main asset funded by this debt". TITAN 0.72.
- **Stress.** Case 1: EBITDA and EBIT down 20%, same finance costs. Case 2: down 30% and finance costs up 2 percentage
  points on total borrowings (borrowings only; lease liabilities and gold on loan carry their own rates and are not
  re-priced). Both on the EBIT the cover line uses (cleaned when it exists; EBITDA moved by the same items); net debt /
  EBITDA on the lead view. TITAN: 4.7x and 3.1x cover; 4.6x and 5.3x net debt / EBITDA.
- **Change against a year ago** with capital_returns' rule for two dates (lead_capital): lease figures for both dates
  from one call, the lease interest check on the latest year's lease (FY26), gold on loan for both dates (exact date);
  the most complete view on both dates is used. TITAN: including leases and gold on loan, 24,951 to 37,073 (+48.6%,
  printed +49%, under the 50% limit). TCS: including leases, net cash 43,890 to 43,357. A side that is net cash is
  printed "net cash". A move from net cash to net debt gives a Check.
- **Contingent note** from forensic_notes' verified rows (same base: owners' equity at the fiscal year end).
- **Why lenders are skipped:** a lender's borrowings are its raw material and its cash flows are lending; interest
  cover, net debt / EBITDA and current ratio mean nothing there. It prints only "not applicable: debt is a lender's
  raw material (bank playbook to come)". Real estate: all ratios, with a note that profit and cash are lumpy.
- **Limits (credit_limits.json v2026-12-09, starting values, judgement not measured).** interest_cover_min 3.0 (on
  cleaned EBIT when it exists, the line says which); net_debt_ebitda_max 3.0 (lead view); cash_to_short_debt_min 0.5;
  net_debt_rise_max 0.50; stress_cover_min 1.5 (case 2). Without a limit: operating cash negative while net debt is
  positive. Strictly beyond the limit gives a Check, after rounding to 9 places.
- **Features (new):** cr_net_debt_ebitda (lead view, only with positive net debt and EBITDA), cr_interest_cover,
  cr_interest_cover_clean, cr_fixed_charge_cover, cr_cash_to_short_debt, cr_current_ratio, cr_short_debt_share,
  cr_stress_cover_20, cr_stress_cover_30. No existing feature changed.
- **Page:** "Financial health" block after "Where the cash went"; a missing figure shows the analyst's own reason.
- **Real run (as of 10 Dec 2026).** TCS: net cash 54,640 before leases and 43,357 including leases; interest cover
  52.4x (EBITDA 56.4x), fixed charge cover 22.8x, current ratio 2.48, stress 41.9x and 36.7x; contingent liabilities
  2.2% of net worth; no Check. TITAN: net debt 21,622 / 24,795 / 37,073 (before leases / with leases / with leases and
  gold on loan), 2.1x / 2.4x / 3.5x EBITDA; 99.7% of borrowings due within a year; interest cover 6.3x (5.9x cleaned);
  fixed charge cover 4.2x; cash / short debt 0.11; current ratio 1.26; net debt including leases and gold on loan up
  48.6% in a year (before leases it is up 250%, 6,182 to 21,622, shown by capital_allocation). Checks: net debt 3.5x
  EBITDA; cash 0.11 of short debt; operating cash negative while net debt positive. M&MFIN: not applicable. Re-checker and consistency: no FAIL on any of the three pages.
- **Not done yet** (printed): credit ratings and rating changes, repayment schedule, loan conditions, foreign currency
  debt and hedging, pension deficits, guarantees for group companies beyond the contingent note.
- **Red team (9 Dec 2026): no BLOCK; five RISK items, all fixed before the merge:**
  1. The year-ago view did not follow lead_capital (it re-ran the lease check on FY25 and fell back to before leases,
     giving TITAN "+250%" and a Check; on lead_capital's rule it is +48.6%, no Check). Now lead_capital's two-date rule.
  2. Net cash was printed as negative net debt in the year-ago line: now "net cash Rs X crore".
  3. Page rows could show another line's reason (a reason sentence without "label: not computed", or no fixed charge
     sentence when interest cover was not computed). Every missing figure now has a "<line>: not computed (...)" or
     "not applicable" sentence; a page test builds the Financial health rows.
  4. Real estate EBIT (with other income, its lead view) was printed under the plain "EBIT" label: now labelled, with
     the existing other income note.
  5. Wrong reasons: stress with no finance costs now "not applicable: no finance costs"; the year-ago line names the
     missing input instead of "no balance sheet a year earlier".

## The review's three LLM reviewers: bear advocate, contradiction finder, pre-mortem (11 and 12 Dec 2026)

- **What they are.** smt.review_llm, called through review.case_against after the page is built and the code checks
  have run; not run when the review has a veto (a critical code check failed). Run only when asked (`python -m
  smt.report SYMBOL --case-against`); every other page says "Not run: not asked for on this run". Text only: no feature,
  no weight, no maths, no scores, no verdicts; views unchanged.
- **Input: the page's own facts.** Key-number rows (id F..), Check lines (C..), and notes that say not computed / not
  applicable / not loaded / not verified / not found / not done yet (N..). No raw filings, no web text. Format (owner's
  choice, 11 Dec 2026): one plain line per fact, `id | block | label | value | date | basis | status`, each field with
  its name, an empty field left out of that line only. The JSON form cost about 9% more tokens (42,157 against the
  40,000 limit). Check and note lines carry a short label ("credit Check", "Financial health note"), not a copy of
  their value (owner's choice, 12 Dec 2026). A test checks the compact input holds the same fact ids as the JSON form.
- **Code checks, per point, against the page's facts (not the text sent):** every fact id exists (a contradiction cites
  two); every number in the text is printed in a cited fact (same rounding; dates count as numbers); no banned word
  (the page's list) and no call word (consider, avoid, buy, sell, hold, accumulate, overweight, ...); a point citing a
  line marked not computed / not available / not applicable / not loaded / not found / not verified must say so; at
  most 60 words; a pre-mortem "watch" is a figure label on the page; points beyond 6 / 5 / 5 are dropped. The page shows
  kept points with their fact labels and the reason for each drop, never a dropped point's text; the command prints the
  dropped text too.
- **What failed on 12 Dec (first real run).** Three calls per stock, output allowance 1,200 (bear) / 1,200 / 1,200.
  claude-sonnet-5-5 thinks by default, and thinking tokens count against max_tokens (Claude API docs, model migration
  guide, "Migrating to Claude Sonnet 5.5"; "max_tokens is a hard limit on total output (thinking + response text)").
  Five of six replies were cut off (two with no text at all); TITAN's contradiction finder kept 4 points. 45,785 tokens
  spent, above the 39,487 estimate: input ran at about 2.5 characters a token on these number-heavy pages, not the 3
  the guard assumed. Nothing from a cut-off reply was kept; no retry.
- **Fixes (owner's decisions, 12 Dec 2026).**
  1. One call per stock: the facts once, one JSON object with keys bear_advocate, contradictions, pre_mortem. A missing
     or malformed part is reported and the other parts are kept.
  2. Thinking off for these calls: `thinking: {"type": "between_tools"}` on claude-sonnet-5-5 (the documented way;
     `{"type": "disabled"}` is a 400 on this model; accepted at effort high or below, the default high). Sent only for
     that model. Output allowance 4,000 per stock: at most 16 points of up to 60 words is about 1,900 tokens, so about
     twice that as room.
  3. A reply cut off at max_tokens (stop_reason "max_tokens") is a failed call: nothing kept, recorded with
     truncated = true (its tokens still count against the caps) and never served from the cache; no automatic retry.
     The five cut-off replies of 12 Dec were marked truncated and their text cleared; the rows stay, so the day's spend
     stays recorded (deleting them would hide 45,785 tokens from the day cap and llm_usage).
  4. Input estimate: 2.5 characters a token (smt.llm.CHARS_PER_TOKEN), for every task. After each real call the guard
     prints estimate against actual.
- **Dry run and real run (as of 12 Dec 2026, limit 30,000).** Estimate 9,936 (TCS) + 11,532 (TITAN) = 21,468. Actual
  7,591 + 9,259 = 16,850 (input estimate within 1%: 5,936 vs 5,943; 7,532 vs 7,500; output 1,648 and 1,759 of 4,000;
  stop end_turn). Kept / written: TCS bear 5/6, contradictions 2/3, pre-mortem 5/5; TITAN bear 6/6, contradictions 3/5,
  pre-mortem 5/5. Drops: a "not applicable" line stated as fact; the word "hold" (in "hold cash back": strict, kept as
  the rule); two numbers not printed in a cited fact (45.3 and 0.0). Tokens on 12 Dec: 62,635 (45,785 failed run +
  16,850).
- **A pointer from the contradiction finder (not verified):** TCS page shows a cost of debt of 12.8% with no borrowings
  (finance costs are mostly lease interest). Open item: look at how cost of debt is shown when borrowings are nil.
- **Docs.** BLUEPRINT: "Weight learning (planned)", the owner's direction of 10 and 11 Dec 2026, not built. agent_tree:
  TITAN's credit text said "four Checks" (it is three); the three reviewers shown as testing.
- **Red team (12 Dec 2026): one BLOCK and five RISK items.**
  1. BLOCK, fixed: four report pages were committed by mistake under a folder literally named `$S` (a shell variable
     that did not expand in a dry-run script). Removed from git and from disk; `.gitignore` now ignores `reports/` at
     any depth.
  2. RISK, fixed: a dropped point's reason repeated the LLM's words (the banned word, an unknown id, a watch item), so
     the page's own banned-word check could stop the page being written. Reasons on the page are now fixed text (plus
     our ids and numbers); the command line still prints the dropped text. Test writes such a page.
  3. RISK, fixed: the number check ignored sign and unit, and number words. Each number is now matched with its unit
     (%, x, points, crore, lakh, days) and, when a sign is written, its sign; number words (half, twice, double, two to
     ten, a third, ...) are dropped unless printed in a cited fact (e.g. "Top two segments"). Tests.
  4. RISK, fixed: the not-computed rule passed if the mark appeared anywhere. Now each clause (split at full stops,
     semicolons, but / yet / while / however / although; not inside decimals) that names a marked fact must carry the
     mark; a figure is named by its label, a note by every word of its topic; "not done yet" added; basis checked too.
  5. RISK, fixed: the cache key left out the thinking setting. llm_calls has a `settings` column (the thinking setting
     as JSON; empty for calls made without one, so older cache entries still match their calls); the cache matches on
     it. The two replies of 12 Dec (made with thinking off) were tagged with it.
  6. RISK, open for the owner: comparisons in words ("close to", "most of", "above") are not checked by code; the red
     team checked every one in the kept points by hand and all are true. Banning comparison words would drop most
     useful points; left as is, the block's title says it is an AI-written argument, not a finding.
- **Pages rebuilt from the cache with the stricter checks (0 tokens).** Kept / written: TCS bear 3/6, contradictions
  2/3, pre-mortem 3/5 (8 of 16); TITAN bear 6/6, contradictions 3/5, pre-mortem 4/5 (13 of 16). New drops are number
  words ("six segments", "halve the value", "more than half").

## 12 Dec 2026: management say-do, part 1 (promises from earnings call transcripts)

- **Open item (owner's decision, 12 Dec 2026): no git history rewrite now.** The four report pages committed by mistake
  under `$S/` (commit 10bed85, removed in 2c4f01c) stay in the git history. They hold page text, including the
  owner's holding lines (no key or token). Owner's decision 12 Dec 2026: no rewrite; the repo stays public for now.
  A guard test now fails if `git ls-files` lists any path with a `reports/` or `data/` folder at any depth, or any `.pdf` (skipped when not a git checkout). The code package `src/smt/data/` (Python files) is the one
  allowed `data/` folder: it is code, not data.
- **Source.** Earnings call transcripts: SEBI LODR regulation 46(2)(oa) has each listed company put the transcript on
  its website within five working days of the call and keep it there. Robots.txt and terms read on 12 Dec 2026, honest
  client name, at least 5 seconds between requests (11 requests in all):
  - www.tcs.com: robots.txt itself returned HTTP 403 "Access Denied" (Akamai). A block: stopped.
  - www.titancompany.in: robots.txt allows the investor pages, but the Terms of Use forbid "spiders, robots ... to
    navigate or search this site other than ... generally available third party web browsers". Terms forbid it: stopped.
  - www.mahindrafinance.com: robots.txt allows all; every other page returned HTTP 403 with a Cloudflare "Attention
    Required!" challenge. A block: stopped.
  All three are in the site register with allowed = "no", so `site_guard.before_fetch` refuses them. No fetch code was
  written (no site allows it); transcripts come from the owner's downloads (`python -m smt.say_do_cli add`). Never
  nseindia.com.
- **Files for the owner to download by hand** (PDF, from each company's investor page, into `data/transcripts/`,
  ignored by git). Call dates below are the results filing dates in our lake; the call is usually that day or the next
  (not verified: use the date printed on the transcript):
  - TCS (www.tcs.com, investor relations, quarterly results): Q3 FY26 call around 12 Jan 2026; Q4 FY26 around 9 Apr
    2026; Q1 FY27 around 9 Jul 2026; Q2 FY27 around 8 Oct 2026.
  - M&MFIN (www.mahindrafinance.com, investor relations): Q3 FY26 around 28 Jan 2026; Q4 FY26 around 24 Apr 2026;
    Q1 FY27 around 21 Jul 2026; Q2 FY27 around 21 Oct 2026.
  - TITAN (www.titancompany.in/investors/investor-relations/quarterly-results): its results were filed on 10 Feb,
    8 May, 7 Aug and 5 Nov 2026, so no call fell in Jan, Apr, Jul or Oct 2026. The four calls for the same quarters
    (Q3 FY26 to Q2 FY27) are listed for the owner to confirm.
- **Storage.** Dataset `documents` v2 (nullable event_date, fetched_on, fetched_by; no v1 rows existed): one row per
  transcript, doc_id = sha256, the PDF bytes in the lake's raw layer, URL as given by the owner, call date, fetch date.
  `published_at` = the call date's market close, so as-of = call date (owner's rule). New dataset `promises` (one row
  per promise, verified flag and the failed check, raw payload with the transcript text and the LLM answer so the checks
  re-run offline).
- **Pre-filter (code, no LLM).** Speaker turns from "Name:" at the start of a line (up to six words, no digits, not a
  label such as Note or Disclaimer); sentences split at . ? ! before a capital or a quote mark (not inside decimals).
  Kept: sentences with a cue (expect, guide/guidance, target, aim, outlook, will, plan, next year / fiscal / quarter,
  FY27 to FY39, by <year>, range, band, between <n>, "x to y%") plus one sentence either side, as "[n] Speaker:
  sentence", "..." for gaps. `plan` prints characters kept against the total per transcript.
- **Extraction (LLM).** One call per transcript, claude-sonnet-5-5 with thinking {"type": "between_tools"} (as the
  reviewers), 4,000 output tokens, through llm.py's guard (cache key includes the thinking setting). A reply cut off at
  max_tokens is a failed call: nothing stored, never cached, no retry. The LLM returns quote, speaker, metric (from a
  fixed list of 18), metric as said, kind (band / at_least / at_most / about), low, high, unit, period as said, basis as
  said. At most 30 promises per call.
- **Code checks per promise (a failure is stored verified = false with the reason, never used):** the quote is in the
  transcript text word for word, whitespace aside; it sits inside one speaker's turn and that is the speaker named; not
  the moderator; not a speaker whose turns mostly hold a question mark (a participant; a rough rule); metric and kind
  from the lists; a band needs low < high; at_least / at_most need a matching word in the quote ("at least", "more
  than", "up to", "within", ...); about needs one figure; every number in the figures, period, basis, unit and metric as
  said is a number in the quote; the same quote twice is dropped.
- **Matching (code only).** Period read from the words said: FY27 / FY2027 / FY2026-27 (year to 31 March), Q3 FY27,
  H1 FY27, this year / this fiscal (the call's fiscal year), next year, this / next quarter; anything else (medium term,
  H2, a calendar year) is not checked. Status:
  - not checked: the metric is not loaded (store count, AUM, disbursement, credit cost, NPA, NIM, deal wins, headcount,
    attrition, other), the basis is not the page's (standalone when consolidated is used; constant currency), a segment
    that does not match one loaded segment, a unit that cannot be compared, an operating margin for a lender, or a
    period whose figures are not loaded (the reason is printed);
  - not due yet: the period has not ended, or its results are not filed as of today while the filing window is open
    (SEBI LODR regulation 33: 45 days after a quarter, 60 after the year; 60 used);
  - met / missed: the filed figure, rounded as the page rounds (one decimal for %, whole crore), inside the band (ends
    included), at or above an at_least figure, at or below an at_most figure, or equal to an "about" figure at its
    decimals.
  Formulas (printed with each result): revenue growth = revenue from operations / the same period a year before - 1;
  EBIT margin = (profit before exceptional items and tax + finance costs - other income) / revenue from operations (the
  page's EBIT); EBITDA margin adds depreciation; net profit growth; segment margin = segment result / segment revenue
  (reconciled filings only); capex = PPE + intangibles from the cash flow (half years and years only). As-of rule: the
  figures come from the lake as known on the page date, so a result filed later is not used (tested).
- **Page.** "Management say-do" block (last of Key numbers): promises by status, the score met / (met + missed) only when
  met + missed >= 3 (else "too few checkable promises"), one row per promise (call date, speaker, quote cut to 25 words
  in curly quotes, claim, result with formula, status) and the label "Promises are management's words; results are
  filed figures". Feature md_promises_met_share only when n >= 3; no weight. Without transcripts the block says not
  available with the reason, and the review lists say_do as "not computed" (it computed nothing), never a fail.
- **Dry run and real run: not done.** No transcript is stored (all three sites refuse automated access), so the plan
  prints a total of 0 tokens and no LLM call was made. 0 tokens spent on this task. When the owner's files are added:
  `python -m smt.say_do_cli plan` (estimate per transcript at 2.5 characters a token + 4,000 output; limit 60,000; the
  oldest calls are dropped first when over, and named), then `extract` (estimate against actual printed per call), then
  `show SYMBOL` for the hand check (every kept promise with quote, metric, figure, period, status, the result and its
  source row; every dropped promise with its reason).
- **Known limits.** Most lender promises (AUM, disbursements, credit cost, GS3, NIM) and IT promises (constant currency,
  deal wins) cannot be checked yet: they show "not checked". FY25 results are not loaded, so FY26 full-year growth
  promises are "not checked" until they are. The participant rule is rough (question marks). PDF text extraction can
  break a sentence across a page header; such a quote fails the check and is dropped, never repaired.
- **Red team (12 Dec 2026): two BLOCK and seven RISK items; all fixed except the rough participant rule.**
  1. BLOCK, fixed: the quote check removed all whitespace, so "1 5%" matched "15%" and gave the figures 1 to 5. Whitespace
     runs now count as one space (never removed). Test.
  2. BLOCK, fixed: capex read missing intangibles as zero. Now "not checked: capex on intangible assets not filed"
     (a filed zero is still read as zero). Test.
  3. RISK, fixed: cue words were loose ("cap..." matched capex; "over", "above", "plus", "+" anywhere). The short words
     (above, over, plus, +, below, under) now count only right before a number; "capped at" and "a ceiling of" replace
     "cap...". Test.
  4. RISK, fixed: a fall could be read as growth. A growth promise whose quote speaks of a fall (decline, fall, drop,
     contract, de-grow, negative, shrink, lower by, down by) is dropped: the sign is not checked by code. Test.
  5. RISK, fixed: a past result listed as a promise was matched and came out met. A period that ended on or before the
     call is "not checked: a past result, not a promise". Test.
  6. RISK, fixed: "FY27 Q3", "3QFY27" now read as quarters; "FY27-30", "FY27-FY30", "FY27 to FY28" are spans of
     years: not checked; "FY2026-27" stays one year. Tests.
  7. RISK, fixed: "about" used round-half-to-even. Now half up (24.5 is about 25; 25.5 is not). Test.
  8. RISK, fixed: period, basis and unit are printed outside quote marks, so a banned word there could stop the page
     being written. Such a promise is dropped at the check. Test.
  9. RISK, partly fixed: the participant rule now counts a speaker as a participant when at least half of the
     speaker's turns hold a question mark (one question and one "Thank you." is a participant). Still rough: a line
     starting "Just to confirm:" can read as a new speaker. Left as an open item; the owner's hand check (`show`) is
     the backstop before any score is trusted.

## 12 Dec 2026: cleanup (comparison words in the reviewers, lease rate label, history note)

- **History note corrected.** The `$S/` pages in git history hold page text including the owner's holding lines, not
  "page text only". Owner's decision: no rewrite; the repo stays public for now (see the say-do section).
- **Comparison words in a kept reviewer point (owner's decision; the red team's open RISK of 12 Dec).** Code finds the
  words (in this order, so "more than half" is not read as "more than"): most of / majority / more than half; less than
  half; close to / near / about the same as; above / higher / more than / exceeds / greater; below / lower / less than
  (not when joined to a hyphen: "lower-margin", "near-term"). For each word, the figures are the numbers in its clause
  (split as the not-computed rule splits) that a cited fact prints in its value, in the order they appear in the text;
  when the clause does not hold exactly two, the whole point's figures are used. Judged only when there are exactly two
  figures with the same unit:
  - above / higher / more than / exceeds / greater: first > second; below / lower / less than: first < second;
  - close to / near / about the same as: within 10% of the larger (|a - b| <= 10% x the larger);
  - most of / majority / more than half: smaller / larger > 50%; less than half: < 50%; only for two positive crore
    amounts (a part of a whole such as payout and free cash flow); a % or x pair is not checked.
  False: the point is dropped with the fixed reason "comparison does not hold". Not checkable (one figure, units
  differ, no clear pair, not two amounts): kept, with "(comparison not checked by code)" after it on the page; the
  command line prints the marked count. The 10% and 50% limits are starting values (review_llm.CLOSE_TOL, HALF).
- **Lease rate label.** When the lead debt view holds no borrowings, only lease liabilities (view "including leases",
  borrowings 0 on both dates), reverse_valuation prints "Lease rate (no borrowings) X% before tax = 12-month finance
  costs / average lease liabilities" instead of "Cost of debt". val_cost_of_debt keeps its name and value; WACC is
  unchanged. The page row label "Cost of debt (before tax)" is left as it is: the reviewers' input holds the page row
  labels, so a new label would change it (a new LLM call). TCS before: "Cost of debt 12.8% before tax = 12-month finance
  costs Rs 1,328 crore to 2026-09-30 / average debt Rs 10,338 crore (...; debt including leases: borrowings Rs 0 crore
  ...)"; after: "Lease rate (no borrowings) 12.8% before tax = 12-month finance costs Rs 1,328 crore to 2026-09-30 /
  average lease liabilities Rs 10,338 crore (...)". This closes the open item from the contradiction finder.
- **Rebuild from the cache: stopped, no real call (0 tokens).** The reviewers' input changed since 12 Dec's run: the
  say-do merge added two "Management say-do" rows (not available) to every page. Nothing else differs (checked line by
  line). So the cached replies do not match; a dry run estimates 10,086 (TCS) + 11,682 (TITAN) = 21,768 tokens for a
  new run. Per the owner's rule no real call was made. Instead the new code checks were run offline on the cached
  replies against today's page facts (all cited ids unchanged): TCS 8 kept of 14 written (the 12 Dec note said 16; the
  reply held 6 + 3 + 5 = 14), 6 dropped, 3 kept points marked; TITAN 13 kept of 16, 3 dropped, 3 marked. No point is
  newly dropped by the comparison rule; every comparison in a kept point that code could not pair is marked. The pages
  on disk (reports/, 12 Dec) still show the old block until a new run.
- **Red team (12 Dec 2026): one BLOCK and five RISK items.**
  1. BLOCK, fixed: a negated comparison ("not above", "no higher than", "isn't really near") was judged as if not
     negated, so a false point could be kept unmarked and a true one dropped. A comparison word with not / no / never /
     nor / n't up to one word before it is never judged: the point is kept and marked "(comparison not checked by
     code)". Tests.
  2. RISK, open (the owner's spec): the whole-point fallback can pair a figure the word does not compare ("ROIC of
     26.0% is below the cost of capital; EBIT margin is 25.0%" pairs 26.0% with 25.0% and drops a true point). Kept as
     specified; a drop only removes text from the page, it never adds a claim.
  3. RISK, fixed: the sign came from the text only. When the text writes a number without a sign and the cited fact
     prints it only as negative ("a loss of Rs 500 crore" citing "Rs -500 crore"), the fact's sign counts. Test.
  4. RISK, open for the owner: the fixed drop reason "comparison does not hold" (the owner's wording) contains "hold",
     a word in the reviewers' own call-word list; the page's banned-word check does not include it, so the page is
     written. Left as the owner wrote it; it is our fixed text, not a call.
  5. RISK, fixed: a new test asserted something always true; it now requires every comparison in those points to be
     not checked.
  6. RISK, fixed: the lease-rate condition read a missing borrowing line as zero (`or 0.0`). Now a missing line keeps
     "Cost of debt" (missing is never zero).
  After the fixes the offline counts are unchanged: TCS 8 kept of 14, 6 dropped, 3 marked; TITAN 13 of 16, 3 dropped,
  3 marked; no comparison drops.

## 12 Dec 2026: ownership desk part 1 (shareholding pattern and promoter pledge)

- **Reviewer drop reason renamed** (owner): "comparison does not hold" -> "comparison is false" (no call word). Test
  checks it holds no call or banned word.
- **Data already there?** No: the `shareholding` dataset had no rows (never loaded), and no shareholding pattern file
  is on disk (the results XBRL files only matched "CashPayments..." names).
- **Source: stopped, owner downloads by hand.** bseindia.com checked on 12 Dec 2026 (five requests, at least 5 seconds
  apart, honest client name): `/robots.txt` returns the site's 16,612-byte JavaScript home page (HTTP 200, text/html),
  not a robots file; `/termsofuse.html` redirects to `/termsofuse`, which returns the same JavaScript page with no
  terms text readable without running scripts. Unclear, so not allowed: register entry allowed = "no". nseindia.com is
  never fetched.
- **Files for the owner to download by hand** (15 XBRL files): the shareholding pattern of TCS, TITAN and M&MFIN for
  the quarters ending 30 Sep 2025, 31 Dec 2025, 31 Mar 2026, 30 Jun 2026 and 30 Sep 2026, from NSE's corporate filings
  shareholding pattern page (www.nseindia.com, Companies listing > Corporate filings > Shareholding pattern; each row
  has an XBRL link; exact page address not verified, code never opens it). Save them under `data/shareholding/`
  (ignored by git) and note each filing date shown on that page (Reg 31: within 21 days of the quarter end).
- **Parser built against the expected taxonomy names: not verified on a real filing.** No real file was available, so
  the element and member names in `src/smt/sources/shp_map.json` are the expected names of the exchange
  shareholding-pattern taxonomy, written from memory, not read from a published file. The map says
  `verified_on_real_filing: false`, and `python -m smt.ownership_cli add` then parses and prints but stores nothing.
  First step with a real file: `python -m smt.ownership_cli elements FILE` prints every element and category member
  holding share counts, %, or pledged / encumbered shares; the map is then set from that print, marked verified, and
  only then is anything stored. No real run was made.
- **Storage: `shareholding` v2** (no v1 rows ever existed): one row per stock, quarter end and group: promoter
  (promoter and promoter group), fpi, mf, other_dii (banks, insurance, provident and pension funds, AIFs, other
  financial and domestic institutions), retail_other (non-institutions, government, FDI and other foreign holders,
  non-promoter non-public such as employee trusts and depository receipts), total. Columns: shares, pct (= shares /
  total x 100, by code), filed_pct (the filing's own %, as filed, not used: its scale is not verified), pledged_shares
  (promoter row: pledged or otherwise encumbered), quarter_ok and check_note (the sum check), doc_id (sha256 of the
  file). Each group is the sum of its listed members; the total is the first listed total member that is filed (not
  a sum, so a copy without a dimension is not counted twice). Every fact used must be dated at the quarter end, else
  the file is refused. published_at = end of the filing day, India time (the owner's date, never guessed): a pattern
  filed on day D is used from D + 1.
- **Checks.** Groups add up to 100% +/- 0.1 point of total shares, else every row of the quarter is stored with
  quarter_ok = false and the reason, and the analyst prints "Quarter to ... not used: ...". A group with no fact is
  never stored as zero; the sum check then fails and names it (no promoter row = widely held, allowed). The share
  count change between quarters is printed; above 20% it is noted as a likely bonus or split.
- **Analyst `ownership`** (market activity and ownership desk; code only; views neutral; weight 0, no entry in the
  desk weights file, which reads a missing analyst as 0): latest % by group; change in points against the previous
  stored quarter and the same quarter end a year earlier ("not available" when not stored; "change not available:
  needs 2 quarters" with one); pledge = pledged / promoter shares and its change. Check lines at starting values in
  `assumptions/ownership_limits.json` v2026-12-12: pledge above 10% of promoter holding; pledge up 5 points or more in
  a quarter; promoter holding down 2 points or more in a year. Widely held: said, no promoter or pledge Check.
  Features (fractions): own_promoter_pct, own_promoter_chg_1y, own_pledge_pct, own_fpi_chg_1y, own_mf_chg_1y. Page
  block "Ownership" (after Governance and forensic) with the label "facts, not signals". `python -m smt.ownership_cli
  show SYMBOL` prints every stored figure with its file hash and filing date for the hand check.
- **Not done:** promoter group debt, insider trades, bulk and block deals (later ownership parts).
- **Red team (12 Dec 2026): one BLOCK and six RISK items, all fixed.**
  1. BLOCK, fixed: "pledge up >= 5 points" missed exactly 5 points (0.15 - 0.10 is 0.04999... in floats), and the
     promoter-fall Check had the same flaw. Both now compare points rounded to one decimal, as printed. Boundary test.
  2. RISK, fixed: two share elements (and two pledge elements) were added up for a member, which doubles every group
     without failing the 100% check. Now the first listed element filed for a member is used; a member filed twice for
     one element refuses the file; only facts whose context carries exactly that one member count. Test.
  3. RISK, fixed: with total shares not filed, rows were stored with pct 0.0. Such a file is now refused. Test.
  4. RISK, fixed: a revised filing could mix with the old one (latest row per group). The analyst now uses all rows of
     the latest filing known at as_of for each quarter and none from an older one; a quarter counts only when every
     row passed. Test.
  5. RISK, fixed: "in a quarter" was applied against an older stored quarter when one was missing. The per-quarter
     pledge Check runs only against the quarter just before; otherwise the change is printed with that note. A year-ago
     quarter that is stored but failed the sum check is now said so (not "not loaded"). Tests.
  6. RISK, fixed: the docs said every fact must be dated at the quarter end, but the code only refused a file with no
     such fact. Now any fact of a mapped element with another date refuses the file. Test.
  7. RISK, fixed: only the command line checked the verified flag. The adapter itself now refuses an unverified map
     (tests pass allow_unverified=True explicitly). Test.


## Web app part 1 (12 Dec 2026)

- **What.** `python -m smt.web` (FastAPI and uvicorn, new dependencies with python-multipart for the Confirm form).
  Pages are built on the server, no JS framework. "/" has a symbol or name box (matches against stored symbols: your
  holdings and the stored Nifty 100 list; company names are used when the instruments dataset holds them, which it does
  not yet, so matching is on the symbol only; close matches by difflib), the as-of date (default today, India time) and
  a link to the portfolio page. "/stock/{symbol}?as_of=" calls make_report, "/portfolio?as_of=" calls
  make_portfolio_report: the same functions as the command line, still writing to reports/.
- **Same page.** The app shows the written HTML file with one bar inserted after <body> (between `<!-- app bar -->`
  markers): "Built <time IST>, as of <date>", links, buttons. Nothing else differs; a test compares it with to_html of
  the same build, and the real run found 0 differing lines for TCS, TITAN, M&MFIN and the portfolio. The full page is
  checked with check_words before it is served.
- **15 minutes.** A default page (case against not run) that this app built for the same stock (or the portfolio)
  and as-of date in the last 15 minutes is shown again from memory, with "Built at <time>" and a Rebuild button
  (rebuild=1). Pages written by the command line (perhaps on another lake or older code) and case-against pages are
  never reused.
- **Case against.** The stock page's button opens a confirm page (GET): the engine runs once with DryRunClient (new in
  llm.py: the guard's dry run with ClaudeClient's model choice, so the same cache key, and no API client: it cannot
  send and needs no key). It shows the estimate, or "0 tokens" when the answer is in the cache, or why the reviewers
  cannot run (review veto). Only a POST carrying the one-time code from that page runs it, through ClaudeClient and the
  budget guard (which checks the caps again). A code is used once, is tied to the stock and date, and lasts 10 minutes:
  a page from another site cannot make the app spend tokens. The default stock page says "not asked for on this run".
- **Secrets.** The app reads no secret except in the two case-against steps (estimate and Confirm), which load .env
  exactly as `python -m smt.report --case-against` does, so the estimate uses the same model, cache key and caps as
  the real call; the key is never shown. Tests pass their own clients and never load .env. No Kite call: no Kite import in smt.web (tested); holdings
  come from the lake.
- **This computer only.** The host must be 127.0.0.1 (anything else stops with a clear error, before starting), and
  requests whose Host header is not 127.0.0.1 or localhost are refused (DNS rebinding). Port 8000 by default; a busy
  port gives a clear message. On the owner's machine port 8000 was held by another program on 12 Dec 2026, so the run
  used --port 8001.
- **Errors.** Unknown symbol (with close matches), no data, a bad or future as-of date, and engine errors are plain text
  with the reason, never a stack trace. Builds run one at a time (one lake, one store).
- **build_report.** make_report is now build_report (engine run and page, nothing written) plus write; the dry run uses
  build_report so it never overwrites the page in reports/.
- **Found and fixed: the page was not the same from run to run.** The Sources list read report_facts through
  facts_asof, which keys rows by (item, year) and so kept one random row where a year has several (regions, one-off
  items): TCS gave 4 different pages in 4 command-line runs. The page now lists every usable row from current_facts in
  a full fixed order (source_facts, fact_order): 1 page in 4 runs for TCS, TITAN and M&MFIN. Analysts use facts_asof only
  for one-row items, so no number changed. The AI reviewers' input does not include the Sources list (no cache miss).
- **Red team (12 Dec 2026): no BLOCK, five RISK items; four fixed, one logged.**
  1. RISK, fixed: the 15-minute reuse went by file time, so after Confirm the next plain visit showed the case-against
     page (not "not run"), and a command-line page from another lake or older code could be shown. Now only default
     pages this app built are reused, kept in memory; Confirm drops the stock's entry. Tests.
  2. RISK, fixed: the dry run ran before .env was loaded, so on the first estimate the model, cache key and caps could
     differ from the real call. Both steps now load .env first.
  3. RISK, fixed: a dry run that hit the cache wrote a row to the LLM log (llm.py said a dry run records nothing), and
     the "already in the cache" message could never show. A dry run now records nothing on a cache hit, and the
     confirm page says "0 tokens" from the client's cache count. Test.
  4. RISK, fixed: a page could be read while another request rewrote it. Pages are now written to a temporary file and
     renamed (report.py, also for the command line), and the app reads the file under the build lock.
  5. RISK, open: a page from another site can still make the browser send a GET that runs the engine (a rebuild, or a
     confirm page's dry run). This spends no tokens and records nothing (item 3); the POST that spends tokens needs the
     one-time code, which another site cannot read. Accepted for an app on 127.0.0.1; revisit if the app is ever served
     beyond this computer.


## Horizon committees and limit tests (14 Dec 2026)

- **Web app (step 0).** Rebuild (POST /stock/{symbol}/rebuild, /portfolio/rebuild) and the case-against estimate (POST
  .../case-against/estimate) are POST only; any POST whose Sec-Fetch-Site header is present and not "same-origin" or
  "none" is refused (403). The old GET forms do nothing: rebuild=1 is ignored and the estimate GET gives 405. This
  closes the open cross-site item of 12 Dec. A first visit to a page (a GET) still builds it, as any page view does.
- **Limit tests.** AnalystReport has a new optional field limit_tests (default empty; no other field changes meaning).
  LimitTest: name (the key in the limits file), label, value, limit, direction (above / below fires), unit (x, ratio,
  pct, pct_signed, points), fired, limits_file, version, and check (the exact Check line when fired; added so a test and
  its line can be matched). They are recorded by LimitBook.check at the same place, with the same figure and the same
  comparison (and rounding) as the Check line, so the two cannot disagree. Filled in credit (5), capital_allocation (4,
  per window), earnings_quality (6: exceptional either sign on the absolute share; other income, replaced by the
  adjusted share when non-operating items sit inside it; one-off share; tax rate low and high as two tests; working
  capital gap for receivables and inventories), forensic_notes (5), business_model (top segment and top profit share,
  not for lenders; each region outside India; each region's move), ownership (3; the two point limits fire at or above,
  on points rounded as printed) and position_size (single stock, its sector, top five; their text is the "Limit
  breached" entry, not a Check line).
- **Check lines with no limit test** (not from a limits file): credit's negative operating cash with net debt and net
  cash turning to net debt; capital allocation's payouts, borrowing or acquisitions with negative cash; forensic
  auditor lines; business model loss segments and the major-customer sentence (a yes/no, not a figure); one-off item
  placement lines; financial_trend's "profit moved far more than revenue" (fixed in code at 50% and 2x, not in a
  limits file) and negative operating cash. They still count as risks.
- **Committees** (`smt.committees`, code only; map `assumptions/committee_map.json` v2026-12-14, starting values):
  short = price_structure, momentum, liquidity, market_beta, financial_trend, ownership, credit (cash_to_short_debt_min
  only: the liquidity line); mid = earnings_quality, earnings_power (one-off items and core profit), relative_valuation
  (valuation), credit; long = capital_returns, capital_allocation, business_model, forensic_notes, say_do,
  reverse_valuation. The map is checked on load: exactly three horizons, known analyst ids only (unknown refused),
  limits a list, near_share between 0 and 1.
- **Per horizon:** the call is the scoring engine's, unchanged. With no call: its reasons as stated, plus the desks
  with weight 0 for the horizon and the desks not built. Reasons for / against: the mapped analysts' positive /
  negative views, strongest first by their own strength, up to 5 each, each with its key figure (the sentence named by
  'key' in the map, else the first sentence with a number). Neutral analysts in one line. Main risks: review veto and
  re-check fails first, then Check lines of credit, forensic notes, then the rest in map order; up to 5, the count of
  the rest shown. What would change the view: limit tests not fired but within 10% of their limit (relative; 10.0%
  counts), closest first, "<label> <value> against limit <limit> (<distance>)"; then the engine's block reasons (e.g.
  stale price) and the mapped analysts' missing inputs (could_not_check, except "direction rule" lines, up to 5).
  Not available: no report (not built), or a finding that holds one of the map's exact phrases (the lender credit text
  "Credit: not applicable", no results, no shareholding, no promises, momentum not computed, no annual report notes).
  A bare "not applicable" is not used: TCS prints "not applicable: no borrowings" and keeps its credit lines.
- **Pages.** Stock page: "Verdict by horizon" inside section 2 (before the key numbers; section numbers unchanged),
  three sub-blocks; a refused stock keeps the old one-line verdict. Portfolio page: new section 7 "Verdict by horizon",
  one line per holding per horizon with the call and the top risk. The committees sit in a new Page field that
  review_llm.page_facts does not read, so the AI reviewers' input does not change (tested: page_facts equal with and
  without the block).
- **Real run.** As of 14 Dec every stock is refused: the latest stored close (13 Nov) is 31 days old, grade C, so no
  committee runs; the run was made as of 12 Dec. TITAN mid: risks net debt 3.5x EBITDA and cash 0.11 of short debt;
  near a limit: net debt rise +48.6% against 50% (2.8% below). TCS: no credit risk (credit available: its "not
  applicable: no borrowings" line is not the lender text). M&MFIN: credit not applicable (lender). 0 tokens.
- **Red team (14 Dec 2026): no BLOCK, four RISK items, all fixed.**
  1. RISK, fixed: say_do (and ownership after skipped quarters) with no data showed as neutral, not "not available":
     the phrase search looked at the first two sentences only. It now searches the whole finding for the map's exact
     phrases. Test.
  2. RISK, fixed: the portfolio section 7 and its refused row had no test. Test added (one line per holding per
     horizon, a refused holding as one "all" line, check_words on both files).
  3. RISK, fixed: with a call (consider / avoid), the engine's reasons were no longer printed (only copied for no
     call). They are now always kept, headed "The scoring engine's reasons". Test.
  4. RISK, fixed: a key figure could split or cut a filing quote, leaving an open quote mark that check_words does not
     mask (a company's "Fair value ..." would have stopped the page). Sentences are split with quotes kept whole, and a
     cut never leaves a quote open. Test.


## Sentinel part 1 (16 Dec 2026)

- **What.** `python -m smt.sentinel [--as-of DATE]` (`smt.sentinel`, code only, no LLM): on demand only, no schedule,
  no notifications. For every holding stored in the lake as of the date (`get_book`: covered and not covered; no Kite
  call), the engine runs as of the date and is compared with the last stored run of the same stock strictly before
  the date. Output: a terminal summary (holdings with alerts first), reports/sentinel_<date>.md and .html (not in git;
  check_words on both), and the web page `/sentinel?as_of=` with the same content.
- **What `calls` stores (checked first).** One row per stock, source (analyst, desk, verdict) and horizon, with the full
  report as JSON; written only today after 15:30 with committed code and current prices; refused stocks never.
  Limit tests sit only inside the analyst rows' report_json (since 14 Dec; the one recorded day, 13 Nov, has none);
  committee blocks and refusals are not stored. **Smallest addition:** a new dataset `sentinel_runs` (as_of,
  instrument_id, symbol, code_version, refused_reason nullable, snapshot_json: calls by horizon, Check lines, limit
  tests, committee blocks; published_at = run time; key as_of, instrument_id, published_at). Nothing in `calls`
  changes. Every stored sentinel run goes there; `calls` rows are written too only when record.py's own checks pass
  (same functions: today after the close, committed code, every holding's price current; a holding already recorded
  today is skipped; a refused one is not a call).
- **The earlier run.** The newer of the latest sentinel run and the latest recorded call day before the date; on the
  same date the sentinel run (it holds refusals and committees). From `calls`, Check lines and limit tests are read back
  from each analyst's report_json, and calls from the verdict rows. "Before DATE" is strict, so running twice on one
  date compares both times with the same earlier run.
- **Alerts.** Each line gives both values and both dates.
  - Check fired / cleared: a Check line that has a limit test is matched by its test (analyst, limit name, label), so
    a moving figure is not a new Check; any other by its words with the numbers masked. Values from the tests.
  - Near a limit: the committees' distance (relative to the limit) and near_share (10%, committee_map.json). New = now
    within 10% and before further away or not tested; closer = within 10% both times and 2 points or more closer,
    compared on points rounded to one decimal as printed (the 12 Dec float lesson); a test that fired before and not
    now is said by the cleared Check only.
  - Call change on any horizon (consider / avoid / no call).
  - Portfolio limits: position_size's limit tests (single stock, the holding's sector, top five), once each across
    holdings, breached or cleared and near-limit moves; listed apart from the holdings.
  - Refused now and not before, with the engine's reason; "no longer refused" is also said.
- **No earlier run:** "baseline recorded (no earlier run)", never "no change"; the portfolio section says the same.
  **Code version:** when the two runs differ, every alert line ends "[code version differs: <old> on <date>, <new> on
  <date>]".
- **Thesis.** The latest thesis known at the date (`analysts.portfolio.latest_thesis`, same as the thesis tracker),
  shown beside the alerts in curly quotes, as the owner's own words: check_words leaves quoted words out, so a thesis
  that says "buy" does not stop the page. None: "no thesis written".
- **Stale prices.** If the engine refuses on price age for any holding (data office price grade C with a stored close,
  or a call blocked because the latest close is more than 7 days old or older than the Nifty 50's), the run stops
  before anything is compared, stored or written, with the reason and the latest close date, grouped by date. Both
  count: a blocked call would otherwise show as a false call change. A holding with no stored price at all is an
  ordinary refusal, not a stop.
- **Web page.** GET builds as the other pages do (15-minute reuse, Rebuild by POST), but it stores no run: a page view
  never writes to the lake, so a cross-site GET cannot change the baseline. The page says "nothing stored" and, with
  no earlier run, "baseline not recorded from the web page". Stale prices give a plain 409 message. Its files are
  reports/sentinel_<date>_view.md and .html, so a page view never replaces the command line's page of a stored run.
- **Real run (16 Dec 2026).** Stopped: all 21 holdings refused on price age, latest stored close 13 Nov 2026 (33 days
  old). Nothing stored, no page written. Prices are the owner's step (update-prices); no tokens spent.
- **Open.** The alert rules (10%, 2 points) are starting values; no backtest says which changes matter.
- **Red team (16 Dec 2026): one BLOCK and five RISK items, all fixed.**
  1. BLOCK, fixed: against the 13 Nov calls day (no limit tests in report_json) the same Check would print both
     "fired" and "cleared", every near item "new", every portfolio limit over its line "breached". A snapshot now
     records whether limit tests were stored; when either run has none, Checks are matched by their words on both
     sides, near-limit items and portfolio limits are not compared, and the page says so. Test.
  2. RISK, fixed: against a refused earlier run every Check printed "before: not fired". Now one line, "No longer
     refused", saying the earlier run checked nothing. Test.
  3. RISK, fixed: a holding refused now printed its portfolio limit as cleared. Portfolio limits are compared only for
     holdings whose two runs both checked the stock and stored limit tests. Test.
  4. RISK, fixed: the 2-point and 10% boundaries compared floats (2.3 - 0.3 = 1.999...; 0.1000000009 printed 10.0%).
     Both now compare tenths of a point, as printed. (committees.distance keeps its own raw comparison, unchanged.)
     Test.
  5. RISK, fixed: two Check lines with the same words but different numbers collapsed into one key, losing an alert.
     Lines are now counted per key. Test.
  6. RISK, fixed: a GET of /sentinel overwrote the command line's reports/sentinel_<date> page; the web page now writes
     sentinel_<date>_view. Test.


## Depth controller and universe quick scan (16 Dec 2026)

- **Step 0: one near-limit rule.** `committees.tenths`, `is_near`, `near_distance` and `points_closer` compare
  distances in tenths of a point, as printed ("10.0%"). The committees, the sentinel and the scan all use them, so
  the same label always gives the same answer. One existing edge moved: a test 10.01% from its limit
  prints 10.0% and is now near in the committees too (it was not, by the raw float); the committee test now uses
  10.06% (prints 10.1%) as its "just past" case. Tests at exactly 10.0% (10.005%) and at 2.0 points (2.3% to 0.3%).
- **Stored universe (16 Dec 2026).** index_members: IDX:NIFTY100 only, 100 members, latest valid_from 13 Nov 2026.
  Of the 100: prices 100 (latest close 13 Nov 2026 for all), financials 4, segment values 2, annual report facts 2,
  shareholding 0, promises 0. No analyst calls an LLM at run time (LLM work is stored beforehand with quotes checked):
  prices only: price_structure, momentum, liquidity, market_beta; stored filings and facts: business_model,
  financial_trend, earnings_power, capital_allocation, credit, earnings_quality, forensic_notes, capital_returns,
  relative_valuation, reverse_valuation (plus the owner's cost of capital inputs), say_do (stored promises), ownership
  (stored shareholding). The portfolio analysts need holdings; the other desks are placeholders.
- **Depth controller** (`smt.depth`, rules `assumptions/depth_rules.json` v2026-12-16, starting values). quick = data
  office, router, then the analysts listed in the rules, called directly on stored data. No desk leads, review or
  scoring run at quick depth. The client handed to them is `NoLLM`, which raises on any request, so an LLM call stops
  the run. Only code analysts from the desk registry are allowed (not the portfolio desk, not placeholders), and the
  rules file is checked on load. full = `smt.graph.run` with llm=None, for holdings (holdings stored on or before the
  date) and stocks named with --full. The case against is never started (it keeps its own confirm). Plan: the first
  `timing_sample` (3) stocks of each depth run first and are timed. The plan (stocks per depth, seconds each, expected
  total, tokens 0) is printed before the rest. The measured runs are kept, not run twice.
- **Quick scan** (`python -m smt.scan [--index NIFTY100] [--as-of DATE] [--full SYMBOL ...]`). Members are those of
  the stored lists on the date (`members_asof`: valid_from on or before it, not ended by it); a date before the first
  stored list gives no members and says so (never today's list for the past). Per stock: data office grade (C: listed
  with the reason, not scanned), stock type, fired Check lines (the page's CHECK_LINE), near-limit items (the shared
  rule, the committees' near_share), and missing data: the grade reasons that are not grade A, plus the scoring
  engine's price block. Sorted by grade, then fired Checks (most first), then near items (most first), then symbol.
  There is no score and no ranking by quality. Header: "Screen, not a recommendation. Weights are 0." It says
  otherwise if any desk or verdict weight is not 0. Each row links to /stock/SYMBOL?as_of=. Holdings outside the index
  are not added; they are on the portfolio page.
- **check_words.** The owner's header contains the banned word "recommend". `report.DISCLAIMERS` holds that exact
  sentence, "Screen, not a recommendation.", and check_words masks only that exact sentence (tested: "We recommend
  this." still fails).
- **Web page** /scan?as_of=&index= (GET builds, as the other pages do; Rebuild by POST). It stores nothing in the lake
  (tested: no new dataset folder). It writes reports/scan_<date>.md and .html, the same files as the command line.
- **Real run as of 13 Nov 2026** (prices not refreshed; final code, after the red team fixes): plan quick 94 at
  1.32 s, full 6 at 1.99 s, expected 136 s, 0 tokens. Run time 144.5 s (a first run before the fixes took 126 s). 100 scanned, 0 grade C (all prices current on that date; no filings only lowers to B).
  TITAN 9 fired Checks, TMPV 3, the rest 0. Most members have no filings, so the type is "unknown" and the missing
  data is "fundamentals: grade C, no results filings loaded".
- **Open.** Quick is only about 30% faster than full (1.4 s against 2.0 s per stock), so most of the time goes into
  the analysts themselves (for example momentum ranks the whole loaded universe on every call). Worth making faster
  before a larger universe. The depth rules are starting values.
- **Red team (16 Dec 2026): no BLOCK, four RISK items, all fixed.**
  1. RISK, fixed: members_asof joined every stored list, and the NSE list loader always writes valid_to = None. Once
     a second list was stored, a stock dropped from the index would have stayed a member. It now takes the latest
     list that starts on or before the date (as index_members does), less any member whose valid_to has passed. Test
     with two lists.
  2. RISK, fixed: the plan timed the first stocks, and a grade C stock stops at once, so the estimate could be far too
     low. It now times the first timing_sample stocks that were really scanned. Grade C ones run but are not counted,
     and the plan says so. Expected = time spent + seconds each x stocks left. Hand-checked test (25 s).
  3. RISK, fixed: a numbered "#" column on rows sorted by Checks could read as a ranking. The column is gone, and
     the order is stated above the table, in the terminal too: "Not a ranking: no score ...". Test.
  4. RISK, fixed: the order text hard-coded 10%. It now prints the committee map's near_share. Test.


## Data feed evaluation: DalalOS and financialfilings.com (16 to 24 Dec 2026)

- **Why.** Owner's decision 16 Dec 2026: keep official company filings as the source; test vendors before paying.
  No money spent, no adapter built or merged. The trial script `scripts/eval_feed.py` is not part of the engine.
- **Step 1, terms (pages read 16 Dec, re-read 24 Dec 2026; site register entries of 16 Dec).**

| | DalalOS ([pricing](https://dalalos.in/pricing), [terms](https://dalalos.in/terms), [docs](https://dalalos.in/docs)) | financialfilings.com ([pricing](https://financialfilings.com/pricing/), [API terms](https://financialfilings.com/api-terms/)) |
|---|---|---|
| Price | Free ₹0, Plus ₹199, Pro ₹699, Business ₹2,499, Business+ ₹4,999 a month, "these are beta prices" | 500 free credits a month; then "1 credit = $0.01"; structured financials 40 credits a call |
| Free tier | "Free needs no card": 50 REST credits a month, 3 years of history | "500 free credits a month, no card required" |
| Rate limits | Free REST "10 requests/minute, 2 concurrent"; Pro and above 120 a minute | "120 req / min · free tier" |
| Our use | Allowed: "you may call ... the REST API from your own scripts"; "You may store raw responses ... locally for as long as you need them"; after cancelling "What ends is your access to the API, not your right to data you collected" | **Not allowed:** "You must delete retained copies of the Data from your systems within 30 days" of cancelling; no "build or maintain a copy". Our lake keeps raw files forever. Stopped here |
| Coverage | "DalalOS covers NSE and BSE"; company count differs by page (4,976 / 5,734 / 6,100); annual results from FY2018-19 for about 3,100 companies | India "2002 +", 5,581 listed companies; NSE or BSE not stated |
| XBRL or parsed | Parsed numbers; each period has `source_document_url` (the BSE XBRL page) and `source: bse-xbrl`. Raw XBRL file itself: not given | Not stated |
| Filing date | `filed_at` (IST time) per period; also `first_available_at` (meaning not verified: older periods carry re-parse dates) | `release_datetime` per filing |
| Other | "DalalOS holds no licence from NSE, BSE or any index provider"; a sole proprietorship (BeyondNow); terms "not yet reviewed by outside counsel"; terms last updated 16 Dec 2026 | FINANCIALREPORTS PTE. LTD., Singapore; API terms v1.3 of 14 Dec 2026 |

- **Step 2.** The owner made a DalalOS Free plan key on 24 Dec; it sits in `.env` as `DALALOS_API_KEY`, loaded by the script
  only, never printed. About 9 REST calls were used (one was a 400 for a wrong parameter, which still costs a credit);
  the reply carries no credit count, so the total is by the docs' rule (1 credit for up to 2 fiscal years), not verified.
- **Step 3, trial design (rules fixed before the run).**
  - Per stock two calls: `period_type` quarterly and half_yearly, `statement_type` consolidated (never "auto", which
    falls back to standalone), 1 Jul 2025 to 31 Dec 2026, `detail=statements`. Replies kept in data/feed_eval/dalalos/
    (not in git); the script re-uses them unless `--refetch`.
  - Our side: the consolidated financials rows from the filed XBRL, the value from the filing that first published it
    (earliest published_at). A vendor figure equal only to a later restated value is still a difference, with a note.
  - Mapping, one to one, no definition adjusted: revenue = revenue_from_operations; other_income; total_expenses;
    finance_costs = interest_expense; depreciation; pbt = pretax_income; tax = current_tax + deferred_tax (both needed);
    net_profit = net_income; eps_basic = eps; cfo = cash_flow.operating_cash_flow; capex = cash_flow.capex (H only);
    dividends_paid: no such field (not given); cash; borrowings = total_debt against our borrowings_current +
    borrowings_noncurrent (lenders: debt_securities + borrowings_other_than_debt_securities + subordinated_liabilities +
    deposits; every part needed, missing is never zero). Balance sheet lines at our balance-sheet dates (Sep, Mar).
    Segments: revenue and result by segment name, our reconciled rows only; a vendor segment with no name is counted,
    not compared. H is compared only when the vendor period runs six months from 1 April.
  - Match: |vendor - ours| <= Rs 1 crore; EPS within Rs 0.01 a share (a crore tolerance means nothing for EPS).
    Filing date match: same day in India time. A line one side does not give is listed, never matched.
- **Step 3 and 4, result (run 24 Dec 2026).**

| Stock | Lines compared (without segments) | Match | Differences | Not given by DalalOS | Segments compared / match (unnamed at vendor) | Filing days same |
|---|---|---|---|---|---|---|
| TCS | 73 | 73 | 0 | dividends_paid x2 | 70 / 70 (7) | 7 / 7 |
| TITAN | 73 | 73 | 0 | dividends_paid x2 | 34 / 34 (14) | 7 / 7 |
| M&MFIN | 38 | 35 | 3 borrowings | 37 (revenue, other income, total expenses, depreciation, tax every period; dividends) | 2 / 2 (13) | 7 / 7 |
| TMPV | 51 | 49 | 2 EPS | dividends_paid x1 | none stored on our side | 5 / 5 |
| **All** | **235 + 106 segment lines = 341** | **230 + 106 = 336 (98.5%)** | **5** | | | **26 / 26** |

  - Segment lines are in the 341 (the rule counts every compared line). Without them: 230 / 235 = 97.9%, still FAIL.
  - Segment lines we hold that DalalOS does not give by name (62, listed, not counted): TCS 14 ('Others', every
    period), TITAN 22 ('Others' every period, 'Watches' Sep 2025, 'Jewellery (refer note 4)' Dec 2025 and Jun 2026),
    M&MFIN 26 ('Financing activities' and 'Others' in nearly every period). In each case DalalOS has the segment
    figures but no name for that segment (`name: null`).
  - **Differences.** M&MFIN borrowings: ours 121,388.98 / 128,370.44 / 149,578.97 crore (Sep 2025, Mar 2026, Sep 2026),
    DalalOS 72,031.43 / 77,612.35 / 94,518.43 crore. DalalOS's `total_debt` for this NBFC equals only "borrowings other
    than debt securities" (94,518.43 crore at Sep 2026), leaving out debt securities, subordinated liabilities and
    deposits: about 37% of the lender's debt missing. TMPV EPS, Sep 2025: Q ours -17.50, DalalOS 17.50; H ours -6.85,
    DalalOS 6.85. The filing itself looks inconsistent: profit for the period Rs 76,248 crore (demerger gain in
    discontinued operations), yet total EPS is tagged -17.50 and discontinued EPS 0.0 for the quarter. Neither figure
    has been checked against the results PDF (not verified).
  - Filing dates: all 26 on the same day. DalalOS's `filed_at` is always later in the day than our published_at (the BSE
    XBRL upload, 1 to 8 hours after the NSE broadcast or board meeting end). In 6 of the 26 periods ours is before the
    15:30 close and DalalOS's after it (TCS Sep 2026 Q and H: 15:20 against 22:05; TITAN Mar 2026: 13:30 against 19:46;
    M&MFIN Jun 2026: 14:30 against 18:47; TMPV Sep 2025 Q and H: 15:15 against 16:16): an as-of read on DalalOS's
    time would move those results one trading day later. The rule (same day) still passes for all 26.
  - **Verdict: DalalOS FAIL** (98.5% against the 99% rule; dates pass). financialfilings.com: not tested (terms).
- **Recommendation.** Do not pay for a DalalOS plan and do not build an adapter now; official filings stay the
  source (owner's decision of 16 Dec stands). For general companies every compared P&L, cash flow and balance sheet line
  matched within Rs 1 crore, so DalalOS is a usable free *cross-check* for a reconciler later (lower trust tag, not a
  licensed vendor), but not for lenders: its debt figure would understate NBFC leverage and it gives no revenue, other
  income, expenses or tax for them. Dividends paid are never given. The pass rule is not changed after the run.
- **Open items.**
  - RISK: our own stored TMPV eps_basic for Q2 and H1 FY26 (-17.50, -6.85) may be a company tagging error (profit of
    Rs 76,248 crore with negative total EPS). Check against the results PDF before any analyst reads TMPV EPS for that
    period; the row is as filed and is not changed.
  - DalalOS `first_available_at`: meaning not verified (older periods show 1 Sep and 21 Oct 2026, re-parse dates); for
    any backtest use the vendor's history before ~Sep 2026 is not point-in-time.
  - Re-check DalalOS terms by 16 Mar 2027 (90 days) if it is used as a cross-check.
- **Red team (24 Dec 2026): one BLOCK and three RISK items, all fixed.**
  1. BLOCK, fixed: the text said both filing times fall after the 15:30 close; in 6 of 26 periods ours is before it
     and DalalOS's after. Corrected with the six periods and what it means for an as-of read.
  2. RISK, fixed: the per-stock "lines compared" (235) did not add up to the All row (341) without saying that the
     106 segment lines are in it. The table now shows 235 + 106, and the share without segments (97.9%, still FAIL).
  3. RISK, fixed: the 62 segment lines DalalOS gives without a name were not listed; now listed by stock.
  4. RISK, fixed: on a non-200 reply the script exited without passing the status to the site guard; it now prints
     DalalOS's message (key masked), calls check_response (login, payment, block or rate-limit statuses stop as
     SiteBlocked), then exits.


## TMPV EPS check and the EPS hand check (24 Dec 2026)

- **What the filing says (raw XBRL INTEGRATED_FILING_INDAS_1574923_14112025041850_WEB.xml, consolidated, sha256
  0b15b25e...).** Quarter Jul to Sep 2025 (context OneD) / six months Apr to Sep 2025 (FourD), INR per share:
  basic EPS continuing -17.50 / -10.67, discontinued 0 / 3.82, continuing and discontinued (total) -17.50 / -6.85;
  diluted the same except H total -6.84 and H continuing -10.66. Profit from continuing operations -6,406 / -3,914
  crore; from discontinued operations after tax +82,616 / +84,022 crore; profit for the period 76,248 / 80,251 crore;
  owners' share 76,170 / 80,094 crore. No weighted share count is filed; paid-up capital Rs 737 crore, face value Rs 2:
  368.50 crore shares.
- **Hand check (EPS x 368.50 crore shares against the profit).** Continuing: -17.50 -> -6,449 crore against -6,406
  (0.7%), H -10.67 -> -3,932 against -3,914: consistent. Discontinued: 0 against 82,616 crore; H 3.82 -> 1,408 crore
  against 84,022 crore (1,408 is the April to June discontinued profit, 84,022 - 82,616 = 1,406). Total: -17.50 against
  owners' profit of 76,170 crore (implied 206.70); H -6.85 against 80,094 crore (implied 217.35). The filed EPS leaves
  out the Q2 demerger gain in discontinued operations; the same pattern runs through the 9 months to Dec 2025 (-16.32)
  and FY26 (-0.61).
- **What we store and who reads it.** `eps_basic` / `eps_diluted` are mapped from
  ...EarningsLossPerShareFromContinuingAndDiscontinuedOperations, the total line, as named; the continuing and
  discontinued lines are already stored as `xbrl:` rows. So "eps" does not hold continuing EPS under a plain name, and no
  new line names are needed. Nothing in the engine reads EPS: P/E is market value / 12-month owners' profit
  (`net_profit_owners`), and no page shows EPS, so there is no page label to change.
- **No corrected row appended (stop rule: a needed input is not verified).** The stored rows equal the filing. The
  right total EPS is not in any document we hold: profit / closing shares (206.70) is our estimate, not the weighted
  figure the company would print, and storing it as eps_basic would put a number of ours in a filed line (hard rules 7
  and 8). The owner can download the Q2 FY26 results PDF (Tata Motors, 14 Nov 2025); if it prints a different EPS, a
  corrected row is appended from it. The financials dataset has no owner-correction path yet: that would be built then.
- **EPS hand check, kept as a data office tool** (`smt.data.eps_check`, `python -m smt.data_cli eps-check [--symbol]`).
  Implied EPS = profit / (paid-up capital / face value): total vs owners' profit (standalone: profit for the period);
  continuing vs owners' profit - discontinued profit; discontinued vs discontinued profit. Passes within 5% or Rs 0.10
  (closing shares, not weighted; discontinued profit may include a minority share): it finds a missing gain or a wrong
  sign, not rounding. When paid-up capital disagrees with balance-sheet share capital of the same date by more than 2%,
  the balance-sheet figure is used (valuation's rule). A first version set continuing EPS against group profit and failed
  every stock with a minority interest (RELIANCE, ASHOKLEY, GODREJPROP, FINCABLES, M&MFIN); fixed before use.
  Missing profit, capital or face value: "not checked", never zero. Filed values are never changed by it.
- **Every stored period (24 Dec 2026):** 72 periods, 9 stocks, 432 EPS lines: 416 pass, 16 fail, 0 not checked. Only
  TMPV has discontinued operations (Sep 2025 Q and H, Dec 2025 nine months, FY26) and all 16 failures are its total and
  discontinued lines in those periods; its continuing lines pass.
- **Download list** (`python -m smt.data_cli download-list`, writes reports/download_list_<date>.md, not in git): per
  holding, quarter ends Sep 2025 to Sep 2026 with no consolidated results loaded, the NSE Integrated Filing page and the
  `data_cli results` command. No rupee values or holding shares. Funds (ISIN starting INF) are listed as not
  applicable. `gaps` is a price-jump check, not a results check, so this new command is the closest to the request.
  24 Dec 2026: 57 files for 13 holdings (11 holdings with none loaded, ASHOKLEY and TMPV missing Sep 2026).
- **Open items found on the way (not fixed here: one task only).**
  - RISK: TMPV P/E 1.3x and earnings yield 74.6% as of 13 Nov 2026: the 12-month owners' profit (79,242 crore, to Jun
    2026) includes the 82,616 crore demerger gain in discontinued operations; "core" P/E (before exceptional items) is
    also 1.3x because the gain is not an exceptional item. Needs a profit-from-continuing-operations basis under a new
    feature name (val_pe keeps its meaning). Owner to decide.
  - RISK: GODREJPROP's Sep 2026 filing gives paid-up capital Rs 5 crore against Rs 150.61 crore on its balance sheet.
    Valuation already uses the balance sheet figure, but the review's number re-checker (`review.py`, market value)
    does not, so it recomputes market value as Rs 1,849 crore against 55,702 and vetoes all three horizons for
    GODREJPROP (a false veto; no call would be made anyway, weights are 0).
  - Banks (HDFCBANK) file a banking results format our parser has not read yet (not verified).
- **Red team (24 Dec 2026): no BLOCK, two RISK items, both logged (no code change).**
  1. RISK, logged: the discontinued EPS check divides discontinued profit including any minority share by the
     closing share count, so it is rough by design. For TMPV it does not matter: the Q2 minority share is 78 crore
     against 82,616 crore (raw ProfitOrLossAttributableToNonControllingInterests, OneD = 780,000,000).
  2. RISK, logged above for the owner: TMPV P/E 1.3x includes the demerger gain; GODREJPROP's review veto is false
     (review.py uses the filed paid-up capital of Rs 5 crore).


## Core profit without discontinued operations; one share count for valuation and review (24 Dec 2026)

- **Core profit (owner's decision 24 Dec 2026).** Discontinued operations is a new class of company-identified item,
  read from the filing itself (`xbrl:ProfitLossFromDiscontinuedOperationsAfterTax`, filed every quarter by every
  stored stock, 0 when there are none; checked 24 Dec on all 9). `one_offs.discontinued()` sums the 12 months.
  - Core on owners' profit (relative_valuation's core P/E, earnings_power's company-identified core, capital_returns'
    core ROE) removes the owners' share; when no owners' share is filed (none is today: a stored line naming both
    discontinued operations and owners of the parent is used when one appears, not verified on a real filing), the full
    figure is removed and the text says so, with the non-controlling part (or "not filed").
  - Core on reported (group) profit (earnings_power's "core profit") removes the full figure.
  - A quarter without the line: nothing removed, "not filed ... not removed (not checked)"; missing is never zero.
  - Printed core P/E: market value / (owners' profit - exceptional items - discontinued, owners' share), with its
    earnings yield; zero or a loss prints "core P/E not meaningful (core loss: ...)", never a negative P/E (also for the
    company-identified core P/E). Every core line says "core excludes profit from discontinued operations".
  - **Features.** val_pe (reported) unchanged. Old features keep their values and meaning: val_core_profit_ttm and
    val_pe_core (before exceptional items only; val_pe_core is no longer printed). New: val_core_profit_ex_disc_ttm
    (group), val_core_owners_profit_ex_disc_ttm, val_pe_core_ex_disc, val_earnings_yield_core_ex_disc. The page table
    row "Core profit" now shows val_core_profit_ex_disc_ttm. The company-identified core (ep_core_profit,
    val_pe_core_low/high, val_roe_core) gains the class as asked; it differs only for a stock with verified one-off rows
    AND discontinued operations (none today: only TITAN has one-off rows).
  - **TMPV, as of 13 Nov 2026 (12 months to Jun 2026).** Before: reported profit Rs 79,502 crore, owners' Rs 79,242
    crore, core (before exceptional items) Rs 83,629 crore group / Rs 83,369 crore owners, P/E 1.3x, core P/E 1.3x,
    earnings yield 74.6%. After: reported P/E 1.3x and earnings yield 74.6% unchanged; core owners' profit 79,242 +
    4,127 - 82,616 = Rs 753 crore, core P/E 106,165 / 753 = 141.0x, core earnings yield 0.7%; group core 83,629 -
    82,616 = Rs 1,013 crore. The owners' share of the gain is not filed, so the full 82,616 crore is removed.
  - **Other stocks (engine run as of 13 Nov 2026 before and after, throwaway feature store):** no old feature changed
    for any of the 9; the new core equals the old core for the other 8.
- **One share count (owner's decision 24 Dec 2026: one shared function, no copy).** The rule moved unchanged from
  valuation into `smt.data.shares` (paid-up capital / face value; balance-sheet share capital when they disagree by more
  than 2%; June and December counts dropped when they disagree with the nearest balance sheet; splits). valuation
  keeps share_count / share_counts as thin wrappers; review.py's market value re-check calls `share_count(raw.by)`.
  review.py still imports no analyst helper; its docstring states the exception. **Trade-off:** the share count is no
  longer re-checked independently: a fault in this rule would now pass both.
  - **GODREJPROP, as of 13 Nov 2026.** Its Sep 2026 filing gives paid-up capital Rs 5 crore against Rs 150.61 crore on
    its balance sheet (face value Rs 5). Before: review used 1.00 crore shares, market value Rs 1,849 crore against
    valuation's Rs 55,702 crore: review veto on short, mid and long. After: 30.12 crore shares, Rs 55,702 crore both
    sides, no veto on any horizon (no call on any horizon either way: every verdict weight is 0).
  - Other stocks: no verdict line changed for the other 8.
- **Red team (24 Dec 2026): no BLOCK, three RISK items; two fixed, one logged for the owner.**
  1. RISK, logged (owner to confirm): ep_core_profit, val_pe_core_low/high and val_roe_core (company-identified core)
     now also take out discontinued operations, a wider meaning under the same names (checklist Part D wants a new name
     for a new meaning). Done because the owner asked for discontinued operations as a class of company-identified
     items. Values are unchanged today for all 9 stocks (only TITAN has one-off rows, and it has no discontinued
     operations). If a stock ever has both, these features move; renaming them is the alternative if the owner prefers.
  2. RISK, fixed: the owners' share line was the first stored name containing "discontinued" and "ownersofparent";
     a comprehensive income or EPS line could have been picked. Now only a profit line (name starts "Profit", no
     comprehensive income, EPS or tax). Test.
  3. RISK, fixed: the page row "Core profit" read only the new feature, so it went blank when the discontinued line is
     not filed. It now falls back to the old figure, labelled "discontinued operations not filed, not removed". Test.


## Core feature names: old meaning restored, _ex_disc features added (25 Dec 2026)

- **Owner's decision (chat, 24 Dec 2026): follow Part D.** f4fb541 widened the company-identified core features to
  also remove profit from discontinued operations. Restored: ep_core_profit (and _low/_high), val_pe_core_low/high,
  val_earnings_yield_core_low/high, val_roe_core (and _low/_high) are again company-identified items only, exactly as
  before f4fb541. Closes red team RISK 1 of 24 Dec.
- **New features, wider meaning (also without discontinued operations, owners' share else the full figure):**
  ep_core_profit_ex_disc (and _low/_high), val_pe_core_ex_disc_low/high, val_earnings_yield_core_ex_disc_low/high,
  val_roe_core_ex_disc (and _low/_high). The 24 Dec features val_pe_core_ex_disc, val_core_owners_profit_ex_disc_ttm,
  val_core_profit_ex_disc_ttm and val_earnings_yield_core_ex_disc are unchanged.
- **Page and text** show the _ex_disc version, labelled "core, excluding company-identified items and discontinued
  operations" (table rows for owners' profit, P/E and ROE, the two direction rows, and the analyst sentences). The old
  features are stored, not printed.
- **Readers changed:** only the page (smt.report). Committees, sentinel and scan read no core feature (checked by
  grep on 25 Dec), so nothing changed there.
- **Check (engine run, all 9 stocks, as of 13 Nov 2026, throwaway store):** every old feature equals its value before
  f4fb541 (0 differences); for the 8 stocks without discontinued operations each _ex_disc feature equals its old one
  (TITAN: 8 pairs; TMPV, ASHOKLEY, FINCABLES, NYKAA, TCS, GODREJPROP, M&MFIN: 2; RELIANCE: none, its owners' profit is missing for the last 4 quarters); TMPV _ex_disc as in f4fb541: core owners' profit Rs 753 crore, core P/E 141.0x. No
  verdict changed against f4fb541.
- **Discontinued line not filed:** no _ex_disc feature is stored (missing is never zero). The old core is printed under
  its own label, and the page row reads "core (company-identified items removed; discontinued operations not filed,
  not removed)".
- **Red team (25 Dec 2026): no BLOCK, three RISK items; two fixed, one logged.**
  1. RISK, fixed: with the discontinued line not filed, the _ex_disc features were stored equal to the old ones
     (`discontinued or 0.0` in one_offs.core). Now not stored, as above. Test.
  2. RISK, fixed: the pair count in this section named RELIANCE wrongly (it has no core feature: owners' profit missing).
  3. RISK, logged: the "core profit ... not computed" gap line now comes from the printed (_ex_disc) core, not the old
     one. Both are computed or skipped together today (same inputs plus one filed line), so no text differs.


## Market breadth and price zones: rules fixed BEFORE any run (25 Dec 2026)

Owner's rule (25 Dec 2026): stored data only; no live market, no price refresh, no new downloads. Code only, no LLM.

- **Stored data (printed 25 Dec, before any run).** Daily adjusted closes. Nifty 50: 2021-11-12 to 2026-11-13, 1,242
  days. Nifty 100 index: no prices stored. Nifty 100 members (one stored list, valid from 2026-11-13): 94 of 100 have
  history from Nov 2021 to 2026-11-13 (1,241 or 1,242 days); 6 joined later: JIOFIN (from 2023-08-21), HYUNDAI
  (2024-10-22), ENRIN (2025-06-19), TATACAP (2025-10-13), TMCV (2025-11-12), VAML (2026-06-15). Bars hold the close
  and volume only (no high or low), so swings use closes, as the rule says.
- **Survivorship (known limit).** Only today's member list is stored, so breadth on a past date is measured on today's
  members. Stocks that left the index (often after falling) are missing, which tilts past breadth up. Same limit as
  momentum's ranking.
- **Breadth (market level, daily; analyst `breadth`).** Universe on a date: the stored Nifty 100 members with prices
  known on that date (point in time through load_bars).
  - % above the 50-day and 200-day average: share of members with 50 (200) closes whose close is above their own
    50-day (200-day) simple average. Needs at least 10 members with enough history, else not computed.
  - Advance-decline line: running sum over trading days of (members up on the day - members down), from the first
    stored day; reported as its change over the last 20 trading days (the level itself depends on the start date).
  - New 52-week highs minus lows: members whose close is the highest (lowest) close of their last 250 days, among
    members with 250 days.
  - View (short and mid the same; long neutral): positive when % above 200-day > 60% and higher than 20 trading days
    earlier; negative when < 40% and lower than 20 days earlier; else neutral. Exactly 60% or 40%, or unchanged over 20
    days, is neutral. Strength = |% above 200-day - 50%| / 20%, capped at 1.
  - Sector breadth: % above the 200-day per sector (stored index industry; owner sector map first) for sectors with
    5+ members with 200 days. Facts only; the stock's own sector printed when it qualifies.
  - The same breadth applies to every stock on that date (computed once per date).
- **Price zones (per stock; analyst `price_zones`).** Last 500 trading days of closes (about 2 years).
  - Swing high: a close that is the highest close of the 21-day window centred on it (10 days each side); swing low:
    the lowest. The last 10 days cannot be swings (their window is not complete: no look-ahead). Equal closes in one
    window: the first counts.
  - Zones: all swing highs and lows pooled and sorted by price; a level joins the current zone when it is within 2%
    above the zone's lowest level, else it starts a new zone. Zone price = average of its levels; touches = number of
    swings in it.
  - Support: the highest zone at or below the close; resistance: the lowest zone above the close. Distance in % of
    the close.
  - View (short only; mid and long neutral, since a price level is a short-horizon idea): positive when the close is
    0% to 3% above a support with 3+ touches; negative when the close is above 0% and up to 3% below a resistance
    with 3+ touches; both at once: neutral. Strength 0.5 when it fires (no size measure).
  - Liquidity score: median daily traded value over 60 days (close x volume), fact only, printed (the liquidity
    analyst already stores it as median_traded_value_60d; no second feature).
  - Page: "Price zones" block labelled "price levels, not a forecast".
- **Test (fixed now):** the existing backtest and calibration officer, unchanged: monthly views on IDX:NIFTY100,
  scored against the median stock on the same date; 300+ positive and 300+ negative cases, edge above 0 in 3 periods,
  beats 95% of 500 within-date shuffles (seed 0), regime reported. Weights are NOT written.
  - **Known before the run:** breadth gives every stock the same view on a date, so the within-date shuffle changes
    nothing and the median-stock benchmark removes the market move it is trying to time. It cannot pass this test by
    construction. Printed for information only, not a rule: the Nifty 50's own forward return after positive and
    negative breadth dates.
- **Details settled while building (written down after the rules commit dffa122, in the code commit f162d58; the repo cannot prove they came before the run, though they were set before the first calibration run):** both analysts need 200 closes (as price_structure); breadth
  counts members whose last price is at most 10 days old (as momentum); the advance-decline change is the sum over
  the last 20 Nifty 50 trading days of (members up - members down); "within 3%" is computed as close <= support x 1.03
  and resistance <= close x 1.03 (so exactly 3% counts); a zone at the close is support. Breadth's evidence is the
  Nifty 50 bar of the date (no Nifty 100 index price is stored, so the review could not check one).
- **Calibration run (25 Dec 2026, stored data only, not written).** `python -m smt.calibrate market_activity --index
  IDX:NIFTY100 --only breadth,price_zones` (new option `--only`: tests some analysts of a unit; refused with --write,
  since a weights version covers the whole unit). Scored short 2022-09-30 to 2026-06-30, mid 2022-10-31 to 2025-10-31.

  | analyst | horizon | positive | negative | edge | stable | shuffle | weight | Nifty above 200d | below 200d |
  |---|---|---|---|---|---|---|---|---|---|
  | breadth | short | 1,234 | 387 | +0.0 pts | no | 0% | 0 | n/a | n/a |
  | breadth | mid | 1,234 | 288 | +0.0 pts | no | 0% | 0 | n/a | n/a |
  | price_zones | short | 509 | 473 | +1.0 pts | no (-1.5, +1.0, +1.3) | 86% | 0 | +2.1 pts | -0.5 pts |

  Long (both) and mid (price_zones) give no direction. **Neither passes.** Breadth: as written down before the run,
  a market-wide view cannot show an edge against the median stock (edge 0.0, no shuffle beaten; mid also has only 288
  negative cases). Price zones: edge +1.0 point, but negative in the first period and it beats only 86% of shuffles
  (needs 95%). Regime (report only): +2.1 points with the Nifty above its 200-day average, -0.5 below. Weights are
  not written; both analysts have no weight (a missing weight counts as 0), so no call changes.
- **Information only (not a rule, not a calibration; printed by `smt.calibrate` for market-wide analysts, function index_forward_by_view, tested):** Nifty 50 median forward return after month-end breadth views:
  short: positive +1.9% (13 months), neutral +0.9% (29), negative +8.6% (4); mid: positive +8.3% (13), neutral +2.4%
  (25), negative +8.4% (3). Too few months, and survivorship tilts it; nothing is read from it.
- **Engine check (9 stocks with filings, as of 13 Nov 2026, throwaway store):** no existing feature and no verdict
  changed; only the new br_ and pz_ features were added.
- **Not done (owner to decide):** the short-horizon committee (assumptions/committee_map.json) does not list breadth
  or price_zones yet; adding them is a new committee map version.
- **Red team (25 Dec 2026): no BLOCK, four RISK items, all fixed.**
  1. breadth crashed (formatting a missing value) on dates where 94 members had 200 days but the date 20 trading days
     earlier had not (2022-09-03 to 2022-09-27). Now the earlier value needs 10+ members with 200 days too (a change
     made after the run), else it prints "not available" and the view is neutral; the page says so. Calibration re-run:
     the same table and the same information figures. Test.
  2. The information figures came from a scratch script: now committed in smt.calibrate, with a test.
  3. The details above were not in the rules commit: said so above.
  4. `--only` ended with "Run again with --write": now says a test of some analysts is never saved.


## Owner's decisions on breadth and price zones (chat, 25 Dec 2026)

- Breadth and price zones stay facts only: not added to assumptions/committee_map.json.
- Breadth against the Nifty's own return: not now (only 4 months with a negative breadth view).


## Compared to what (verdict support, 25 Dec 2026)

Owner's rule: stored data only; no live market, no refresh, no downloads. Code only, facts only: analyst
`compared_to_what` in market_activity, views neutral, weight 0 (no entry in the weights file, so 0), no Check line,
not in committee_map. Label on the page and in the text: "past prices, not a forecast; dividends not included; today's
index members (survivorship)".

- **As of the last stored close** on or before the date (point in time through load_bars).
- **Windows:** 1 year and 3 years back from that close (same calendar day; 29 Feb -> 28 Feb). Start = the last
  date on or before that day that both the stock and the benchmark have. Fewer than 3 years shared: "not enough
  history (first shared close ...)", 1 year only; fewer than 1 year: neither.
- **Measures (stock against each benchmark, on the dates both have):** price return (3 years annualised:
  (1 + total)^(1/3) - 1), excess return = stock minus benchmark (annualised for 3 years), volatility = annualised
  standard deviation of daily log returns (x sqrt 252), worst fall = largest fall from a running peak inside the
  window, beta = covariance of daily returns / variance of the benchmark's, rolling 1-year excess = for each end date
  in the window, the 1-year price return of the stock minus the benchmark's from the last shared date on or before the
  same day a year earlier; best and worst shown, with the number of end dates (ends with no full year behind them
  are left out, so the 3-year window uses up to 4 years of data).
- **Benchmarks:** the Nifty 50 (stored closes). Sector basket: equal-weight basket of the stored Nifty 100 members in
  the same sector (owner sector map first, then the stored index industry), the stock left out, members with a close
  within 10 days of the date; rebalanced daily (each day's return is the average daily return of the members that
  traded that day and the day before; level starts at 100). Needs 5+ members after the stock is left out, else "no
  sector basket" with the count. A stock outside the Nifty 100 with no owner sector: "sector not known".
- **Features (new names, cw_):** cw_ret_{1y,3y}, cw_vol_*, cw_mdd_*, and per benchmark (nifty, sector) cw_{b}_ret_*,
  _excess_*, _vol_*, _mdd_*, _beta_*, _roll_best_*, _roll_worst_*. The 1-year beta differs from market_beta's beta_1y
  (250 days to the latest bar) by its window; both kept, different names.
- **Page:** "Compared to what" block after Price zones: a table per window (Stock, Nifty 50, Sector basket), notes for
  the basket, the 1-year closes used and any short history. Portfolio page: a "1-year excess vs Nifty 50" column per
  holding (cw_nifty_excess_1y). Groups that hold only tables no longer print "None for this stock type".
- **Real run, as of 2026-11-13 (last stored close 2026-11-13), engine with a throwaway store:**
  - TCS: 1 year -22.4% against Nifty 50 -2.8% (excess -19.6%) and IT basket of 5 -12.1% (excess -10.3%); 3 years
    -10.2% a year, excess -19.2% (Nifty) and -13.5% (basket); worst fall 3 years -56.5% (peak Rs 4,553.75 on
    2024-08-30). Hand check: Rs 2,410.00 (2026-11-13) / Rs 3,105.70 (2025-11-13) - 1 = -22.4%.
  - TITAN: 1 year +26.5%, excess +29.3%; 3 years +14.1% a year, excess +5.2%. No sector basket: Consumer Durables
    has 1 other member.
  - M&MFIN: 1 year -5.1%, excess -2.3%; 3 years +5.2% a year, excess -3.7%. No sector basket: sector not known
    (not a Nifty 100 member; owner sector map empty).
  - TMPV: 1 year -27.6%, excess -24.8% (Nifty) and -40.3% (auto basket of 8); 3 years -13.8% a year, worst fall
    -67.3%. **Not verified:** TMPV's stored close fell 13.1% on 2025-10-14 (Rs 454.95 to Rs 395.45), the likely date of
    the commercial vehicle demerger; whether the stored "adjusted" closes fully adjust for it is not checked, so TMPV's
    returns may be understated (the TMCV shares received are not included).
  - Checked 9 stocks with filings: no existing feature and no verdict changed; only cw_ features added.
- **Known limits:** price return only (dividends not included); today's member list (survivorship) for the basket;
  baskets are daily-rebalanced equal weight, not an index.
- **Red team (25 Dec 2026): no BLOCK, two RISK items; one fixed, one logged.**
  1. RISK, logged: the demerger caveat is wider than TMPV. TMPV is a member of every other auto stock's basket, so an
     unadjusted 13.1% drop on 2025-10-14 would take about 1.6 points (1/8) off that day's auto basket return, and so
     off the auto stocks' 3-year basket return and rolling excess. Not verified either way; no corporate-action screen
     in the basket.
  2. RISK, fixed: the stock's own figures (cw_ret_, cw_vol_, cw_mdd_) were written by both passes, the sector pass
     last. Now from the Nifty 50 pass only (dates the stock shares with the Nifty); the page column says "Stock (on
     Nifty 50 dates)". No real figure changed (9 stocks re-run). Test.


## Symbol and corporate action resolver, part 1 (data office, 25 Dec 2026)

Owner's rule: stored data only; no live market, no refresh, no downloads. Code only.

- **Stored prices today (printed 25 Dec):** all 135,276 rows source kite, price_basis "adjusted"; no factor stored;
  `corporate_actions` had no rows (never written). TMPV closes 8 to 20 Oct 2025: 469.25, 468.95, 467.45, 454.95
  (13 Oct), 395.45 (14 Oct), 390.85, 396.80, 396.60, 399.75. Facts checked by the chat (25 Dec) against public
  reports: Tata Motors closed Rs 660.75 on 13 Oct 2025 (autocarpro.in) and TMPV was discovered at Rs 400 in the special
  pre-open on 14 Oct 2025, the record date of the 1:1 CV demerger (plindia.com). So Kite scaled the pre-event closes by
  454.95 / 660.75 = 0.689 where the event needs 400 / 660.75 = 0.605: only partly adjusted. Exact page URLs not
  recorded; not checked by code.
- **Registry (owner's, in git):** src/smt/assumptions/corporate_actions.json: symbol, instrument, ex_date, type,
  ratio, previous close (as traded) and its date, reference price and what kind, details, sources, added date. Loaded
  with `python -m smt.data_cli corp-actions` through adapter smt.sources.corporate_actions (raw file kept, append
  only); an entry missing a price is refused. corporate_actions v2 adds nullable prev_close, ref_price, added_on (no
  v1 rows existed, so no migration). published_at = the ex-date at 09:00 India time (when the reference price is set).
- **Adjusted view on read (one place):** smt.data.prices.load_bars, which every price reader uses (momentum via
  factors, price structure, liquidity, beta, breadth, price zones, compared to what, valuation's close, portfolio,
  scoring, calls, sentinel, backtest, calibrate, scan through the analysts). For each split, bonus, demerger or merger
  with ex-date on or before as_of: closes before the ex-date x (reference price / the stored close before the ex-date),
  so the ex-date's return is close / reference price - 1. TMPV: x 400 / 454.95 = 0.8792. Several events multiply.
  - The extra factor is worked out from the stored close, so if a later download comes fully adjusted the factor
    falls to 1 by itself.
  - Later splits and bonuses (which Kite applies to all stored history) put the reference price on the stored basis:
    x (their reference / previous close), using every registry entry, not only those known on as_of, because they
    describe how the stored rows were written, not what was known. A later demerger is not handled this way (none in
    the registry).
  - Volume is not changed (traded value before an event uses adjusted closes). Dividends are not adjusted (price
    return only). Stored rows are never edited.
  - Raw readers on purpose: review's latest close for market value (the latest close is never before an event that
    counts), data office freshness (dates), `data_cli gaps`, `kite_cli` row counts, the review's evidence row check,
    and the new jump check.
- **Page:** "Prices adjusted for: <type, ex-date, factor and the closes used; source>" in the header of an affected
  stock page (data office Grades.adjusted), only when the event counts as of the page's date.
- **Jump check (no change to data):** `python -m smt.data_cli price-jumps` writes reports/price_jumps_<date>.md (not in
  git): days a stored Nifty 100 member moved more than 10% while the Nifty 50 moved less than 3%, on stored closes,
  leaving out registry ex-dates. Run 25 Dec: 226 days in 55 stocks. Largest: VEDL -32.9% on 2026-04-30, ADANIENT -28.2%
  and -26.7% on 2023-02-01/02, ADANIENT -22.6% on 2024-11-21, ADANIGREEN +21.8% on 2024-11-29, POLYCAB -21.0% on
  2024-01-11, IDEA four days of 20% or more. Whether any is a corporate action is not verified: the chat checks them
  against public sources; each confirmed event goes into the registry.
- **Re-run as of 2026-11-13 (before the registry was loaded, then after; throwaway stores):**
  - TMPV 14 Oct 2025 day return: -13.1% -> -1.1% (395.45 / 400 - 1 = -1.14%).
  - TMPV: 1-year return -27.6% (unchanged: the window starts 13 Nov 2025), 3-year -13.8% -> -10.0% a year, 3-year worst
    fall -67.3% -> -62.9%, 3-year excess vs the auto basket -44.9% -> -41.1%; momentum view negative (unchanged: the
    12-1 window starts after the event).
  - Auto basket members: only their sector-basket figures move (3-year basket return, its excess, beta and volatility,
    rolling 1-year excess), e.g. MARUTI's 3-year excess vs the basket -20.4% -> -21.1%, BAJAJ-AUTO +2.0% -> +1.4%. Their
    own returns and every view are unchanged.
  - All 100 Nifty 100 members' market activity analysts compared: only the 9 auto members changed. Engine on the 9
    stocks with filings: only TMPV's cw_ features changed; no verdict changed.
- **Red team (25 Dec 2026): no BLOCK, five RISK items; two fixed, three logged.**
  1. RISK, fixed: the later-split scaling assumed the stored rows already carry every later registry split or bonus
     (a split added before Kite's history is pulled again would have halved TMPV's reference). Now a later split or
     bonus scales the reference only when the stored closes show it applied: the stored close before its ex-date is
     nearer (in log terms) to previous close x its factor than to the previous close as traded. Test.
  2. RISK, fixed (warning): a later demerger or merger of the same stock is not put on the stored basis; the page line
     now says "warning: a later <type> on <date> is not put on the stored basis, so this factor may be off". Test.
  3. RISK, logged (owner to supply): the registry holds the source sites and what they said, not page URLs (the chat
     did not give them). Field `sources`; add the URLs when known.
  4. RISK, logged (owner's rule): published_at is the ex-date (09:00 India time), not the day the entry was added
     (25 Dec 2026), so back-tests over 14 Oct 2025 to 24 Dec 2026 now use the adjusted TMPV series; calibration runs
     before 25 Dec are not re-runnable byte for byte. No calibration result changed in weight (all 0).
  5. RISK, logged: volume is not adjusted, so traded value over days before an event uses adjusted closes (TMPV about
     12% lower for days before 14 Oct 2025; outside today's 60-day window).


## Corporate actions part 2 (data office, 25 Dec 2026)

Owner's rule: stored data only. Code only.

- **TMPV URLs:** a new registry field `source_urls` (list) holds the two pages the chat gave (autocarpro.in, close
  660.75; plindia.com, discovered 400). Closes red team RISK 3 of 25 Dec. `source_ref` now carries the URLs, and the
  page line shows them.
- **VEDL demerger entry (facts checked by the chat on 25 Dec against thestatesman.com and angelone.in, URLs in the
  registry; not checked by code):**
  - Ex-date 30 Apr 2026 (record date 1 May, a market holiday).
  - Each Vedanta share gets 1 share in each of 4 new companies.
  - Previous close Rs 773.6 on 29 Apr (exchange not verified). Discovered at Rs 289.5 in the special pre-open.
  - Ratio is left empty (1 for each of 4 companies doesn't fit a:b).
  - Stored 29 Apr close 404.90, so the extra factor is 289.5 / 404.90 = 0.7150. If 773.6 is the NSE close (exchange not
    verified), Kite had scaled by 404.90 / 773.6 = 0.523 where 289.5 / 773.6 = 0.374 is needed. The factor itself does
    not use 773.6.
  - Stored VEDL closes 24 Apr to 8 May 2026: before 377.35, 388.60, 386.95, 404.90, **271.55**, 294.65, 303.90,
    316.40, 305.40, 296.45. After: 269.80, 277.85, 276.67, 289.50, 271.55, then unchanged.
  - 30 Apr day return: -32.9% -> **-6.2%** (271.55 / 289.5 - 1).
- **Re-run as of 2026-11-13 (all 100 Nifty 100 members, throwaway stores; TMPV entry loaded in both runs):**
  - VEDL: 1-year return -7.0% -> +30.1%, 3-year +34.4% -> +50.3% a year, 3-year worst fall -45.3% -> -36.4%, 1-year
    excess vs the metals basket -16.6% -> +20.5%. 12-1 momentum -7.3% -> +29.7% (percentile 0.53 -> 0.91), 1-year
    volatility 55% -> 38%, beta 1.08 -> 0.98, 200-day average 307.2 -> 273.5. **Views changed:** momentum neutral ->
    positive; price zones negative -> neutral (the nearest resistance zone above has 1 touch instead of 3, because
    the pre-event closes moved).
  - Metals basket (ADANIENT, HINDALCO, HINDZINC, JINDALSTEL, JSWSTEEL, TATASTEEL; VAML has too little history): their
    own figures and views are unchanged. Only the basket figures move, e.g. HINDALCO's 1-year excess vs the basket
    +9.5% -> +4.4%, TATASTEEL's -3.0% -> -8.2%.
  - Other stocks: 37 move only in `mom_percentile` (the momentum rank, which is cross-sectional, because VEDL moves
    up the ranking). **One view changed: SUNPHARMA momentum positive -> neutral** (percentile 0.670 -> 0.660; the
    view's cut-off lies between them).
  - Engine on the 9 stocks with filings: ASHOKLEY, TITAN and M&MFIN change only `mom_percentile`; no verdict changed.
- **Print only (step 3), stored closes around dates from the chat's memory (dates not verified; no change made):**
  | Stock | Date | Stored close | Day move | Nifty 50 move |
  |---|---|---|---|---|
  | RELIANCE | 2023-07-18 | 1,344.20 | +0.8% | +0.2% |
  | RELIANCE | 2023-07-19 | 1,354.40 | +0.8% | +0.4% |
  | RELIANCE | 2023-07-20 (date given) | 1,309.90 | -3.3% | +0.7% |
  | RELIANCE | 2023-07-21 | 1,269.40 | -3.1% | -1.2% |
  | RELIANCE | 2023-07-24 | 1,243.70 | -2.0% | -0.4% |
  | ITC | 2025-01-02 | 403.30 | +1.1% | +1.9% |
  | ITC | 2025-01-03 | 397.20 | -1.5% | -0.8% |
  | ITC | 2025-01-06 (date given) | 422.05 | +6.3% | -1.6% |
  | ITC | 2025-01-07 | 420.60 | -0.3% | +0.4% |
  | ITC | 2025-01-08 | 428.60 | +1.9% | -0.1% |
  | SIEMENS | 2025-04-03 | 3,998.35 | -0.6% | -0.4% |
  | SIEMENS | 2025-04-04 | 3,754.25 | -6.1% | -1.5% |
  | SIEMENS | 2025-04-07 (date given) | 2,812.45 | -25.1% | -3.2% |
  | SIEMENS | 2025-04-08 | 2,763.45 | -1.7% | +1.7% |
  | SIEMENS | 2025-04-09 | 2,715.85 | -1.7% | -0.6% |
  The numbers only. RELIANCE moves no more than 3.3% on these days; ITC +6.3% on 6 Jan 2025 on a -1.6% index day;
  SIEMENS -25.1% on 7 Apr 2025. The SIEMENS day is not in the jump list because the Nifty 50 fell 3.2% that day (the
  check needs below 3%): a gap in the jump check, logged. Whether any of these is a corporate action, and how Kite
  adjusted it, is not verified. They go in the registry only with checked facts.
- **Guard (red team RISK 1 of 25 Dec, owner's rule):** the 25 Dec closes-based check is replaced. A later split or
  bonus scales the earlier event's reference price only when the stored row used (the close before the earlier
  ex-date) was ingested after that split's ex-date (India date, strictly later, as the owner worded it). Otherwise there is no scaling and a warning
  ("not applied to the reference price: the stored rows were ingested <date>, before it"). Unknown ingestion: warn,
  don't scale. The ingestion time is read from prices_daily (the newest ingestion per day) only when a later split or
  bonus exists, so TMPV and VEDL pay no extra cost.
- **Two price events:** when one stock has two or more demergers or mergers in the registry, every one of its
  adjustments carries a warning on the page and in `corp-actions` output ("this stock has N demergers or mergers in
  the registry ...; a later one is not put on the stored basis, so this factor may be off"). Nothing silent.
- **Red team (25 Dec 2026, part 2): no BLOCK, four RISK items; three fixed, one logged.**
  1. Fixed: the guard used "on or after"; it now uses "after" (India date, strictly later), as the owner asked. On the
     ex-date itself the source may not have rewritten history yet. Test.
  2. Fixed: the guard's lake path (`_ingested_if_needed`) had no test; a test now loads a registry with a later split
     and checks both sides of the date.
  3. Fixed: the agent tree stated stored-close moves as market facts; reworded, with "not verified". DECISIONS'
     0.523 is now conditional on 773.6 being the NSE close (exchange not verified).
  4. Logged: warnings show on the stock page and in `data_cli corp-actions`, not in features, scans, back-tests or the
     portfolio, which use load_bars and apply the factor without a note. The real registry has no later split and
     no stock with two price events today, so nothing is affected now. If one is added, `corp-actions` prints a
     WARNING when it is loaded.


## Corporate actions part 3 (data office, 27 Dec 2026)

Owner's rule: stored data only. Code only. Facts (NSE figures) checked by the chat on 25 Dec against the public reports
whose URLs are in the registry; not checked by code.

- **Event-day close (new optional registry field `event_day_close`, contract corporate_actions v3 `event_close`):**
  when set, the factor on closes before the ex-date T = stored(T) / ((event_day_close / reference price) x
  stored(T-1)), so the stored T return equals event_day_close / reference price - 1. It uses only a ratio of two
  stored closes, so other adjustments in the stored series (later splits, bonuses, demergers, any dividend basis)
  cancel out; no basis scaling and no basis warning. A factor above 1 is valid (the source over-adjusted). When the
  field is absent (or T has no stored close), the 25 Dec method stays (reference price / stored close before T) and
  a warning is shown on the page and in `corp-actions`: "no event-day close in the registry: ... assumes the stored
  series carries no other adjustment between the two days".
- **Contract v3:** adds nullable `event_close`. Migrated with `python -m smt.data.migrate corporate_actions
  --from-version 2` (migrate now supports this dataset): into a scratch copy first (2 raw files, 3 rows, rows
  before 2, after 2, differences 0), then into data/lake (same result); v2 folder kept. Then the registry was loaded.
- **Entries added:** RELIANCE (Jio Financial demerger, ex 20 Jul 2023: previous 2,841.85, discovered 2,580, close
  2,624) and ITC (ITC Hotels, 1 for 10, ex 6 Jan 2025: previous 481.6, other reports 482 / 483.95, discovered 455.6,
  close 442.65). SIEMENS (ex 7 Apr 2025, previous 4,928.15, discovered 2,450) not added: its NSE close on 7 Apr is
  not verified. TMPV and VEDL keep the old method (no verified event-day close); VEDL's public 4 May 2026 close
  294.65 is recorded as a check (stored 294.65).
- **Factors:** RELIANCE 1,309.90 / ((2,624 / 2,580) x 1,354.40) = 0.9509; ITC 422.05 / ((442.65 / 455.6) x 397.20) =
  1.0936 (above 1). TMPV 0.8792 and VEDL 0.7150 unchanged.
- **Before and after, as of 2026-11-13 (all 100 Nifty 100 members, throwaway stores):**
  - Event-day return: RELIANCE 20 Jul 2023 -3.29% -> +1.71%; ITC 6 Jan 2025 +6.26% -> -2.84%.
  - ITC: 3-year return -7.5% -> -10.2% a year, 3-year worst fall -42.2% -> -45.9%, 3-year excess vs the FMCG
    basket -9.1% -> -11.8%; 1-year return -26.5% unchanged; momentum view negative unchanged.
  - RELIANCE: no change (the event is before the 3-year window, which starts Nov 2023); momentum negative.
  - Other stocks: the FMCG basket members (BRITANNIA, GODREJCP, HINDUNILVR, NESTLEIND, TATACONSUM, VBL) move only in
    their 3-year sector-basket figures; oil and gas members BPCL, GAIL and IOC only in one rolling 3-year basket
    figure. No view changed. Engine on the 9 stocks with filings: no feature or verdict changed (against the snapshot
    taken at the end of part 2).
  - A first 9-stock "before" run was invalid: it started after the contract moved to v3 and before the migration,
    so it read no corporate actions at all (TMPV unadjusted). This shows a gap, logged below.
- **Dividend check (print only; public closes from the chat, stored closes from the lake):**
  | Stock | Day | Date | Stored close | Public NSE close | Stored / public |
  |---|---|---|---|---|---|
  | VEDL | T-1 | 2026-04-29 | 404.90 | 773.60 | 0.5234 |
  | VEDL | 4 May | 2026-05-04 | 294.65 | 294.65 | 1.0000 |
  | TMPV | T-1 | 2025-10-13 | 454.95 | 660.75 | 0.6885 |
  | RELIANCE | T-1 | 2023-07-19 | 1,354.40 | 2,841.85 | 0.4766 |
  | RELIANCE | T | 2023-07-20 | 1,309.90 | 2,624.00 | 0.4992 |
  | ITC | T-1 | 2025-01-03 | 397.20 | 481.60 | 0.8248 |
  | ITC | T | 2025-01-06 | 422.05 | 442.65 | 0.9535 |
  Not explained by one rule. RELIANCE's 0.4992 is 0.998 only if a later 1:1 bonus halved the stored series (bonus not
  verified); ITC's 0.953 could be dividends taken out, but VEDL's 1.000 and RELIANCE's 0.998 don't show the same
  thing, and the dividend amounts are not verified. So whether Kite's stored prices take dividends out is **not
  verified**, for every stock. The "Compared to what" label "dividends not included" (an unverified claim) becomes
  "dividend basis not verified (the stored prices may or may not take dividends out)". No return figure changed.
- **Jump check rule B:** a day is also listed when the stock's move minus the Nifty 50's move is more than 10 points
  (catches SIEMENS -25.1% on 7 Apr 2025, Nifty -3.2%, and TRENT -14.8% the same day). A Rule column says A, B or A+B.
  Re-run 27 Dec (RELIANCE and ITC ex-dates now left out): 265 days in 63 stocks (rule A 225, rule B 226, both 186).
- **Agent tree:** the duplicate "Compared to what" entry (not started) under the desks removed.
- **Gap, logged:** while a contract version is bumped and the dataset not yet migrated, `events()` finds no
  corporate_actions folder for the new version and adjusts nothing, silently. Rule: migrate in the same sitting as the
  bump, before any run.
- **Red team (27 Dec 2026, part 3): no BLOCK, three RISK items; two fixed, one logged.**
  1. Fixed: the version-bump gap is now a code check. `events()` stops the run (RuntimeError naming the migrate
     command) when the current corporate_actions folder is empty but an older version has rows. Test.
  2. Fixed: the event-day close method skipped all warnings. It now warns when the stored closes before and on the
     ex-date were downloaded on different sides of a later event's ex-date (or their download dates are unknown),
     and keeps the "two or more demergers or mergers" warning (owner's rule of 25 Dec). Tests. The real registry is
     not affected (no later event for RELIANCE or ITC).
  3. Logged: RELIANCE's stored series is about half the public price (T-1 1,354.40 vs 2,841.85, 0.4766): a later
     basis change, possibly a bonus (not verified), with no registry entry. Its factor is right only because
     event_day_close is set; without it the old method would give 2,580 / 1,354.40 = 1.905. Do not remove that field.


## Corporate actions part 4 (data office, 30 Dec 2026)

Owner's rule: stored data only. Code only. The bonus facts were checked by the chat (URLs in the registry); not checked
by code, and the pages were not opened in this task.

- **RELIANCE 1:1 bonus added as a basis entry:** ex-date and record date 28 Oct 2024, two source URLs. The stored
  prices already carry it: stored / public close 0.4992 on 20 Jul 2023; stored closes 25 Oct 2024 1,327.85 and 28 Oct
  2024 1,334.35 (+0.5%, no halving); rows downloaded in Nov 2026. This gives the cause for the unexplained half in part 3
  (red team item 3); keep the demerger's event_day_close all the same.
- **New registry form, "already_in_stored_prices": true** (split or bonus only): a record, with ratio, URLs and no
  prices. The adapter refuses it with prices, for a demerger or merger, or without ratio or URLs. No contract change:
  prev_close and ref_price were already nullable, and `events()` already skips a row without them, so no factor is
  applied. `corp-actions` prints it as a basis entry, with a WARNING if a stored close before the ex-date was not
  downloaded after it.
- **Why not a normal bonus entry:** it needs the previous close as traded, which was not given (not verified). Tried in a
  throwaway lake with a placeholder of 2 x the stored close: 0 of 1,242 RELIANCE prices changed, but the page gained a
  new warning ("no event-day close in the registry"), which the owner's condition forbids.
- **Before and after (main's code and registry, then this branch's; throwaway lake copies and stores; all 100 Nifty 100
  members):** prices as of 25 Oct 2024, 28 Oct 2024, 15 Nov 2024, 13 Nov 2026 and 30 Dec 2026 (446,966 bars, compared
  exactly): 0 changed. Full engine as of 15 Nov 2024 and 13 Nov 2026: 9,981 features, 0 changed; 200 verdicts, 0
  changed; 5,096 analyst reports identical except their created_at time. "Prices adjusted for" lines and warnings: 0
  changed. RELIANCE demerger factor 0.9509 before and after.
- **SIEMENS stays out of the registry:** its NSE close on 7 Apr 2025 (the ex-date) is not verified. Known: previous
  close 4,928.15 and discovered price 2,450. Its stored -25.1% day on 7 Apr 2025 therefore stays unadjusted, and every
  return, volatility or trend window over that day carries it. Add it when the close is verified.
- **Limit, logged:** because `events()` skips a basis entry, the demerger's page warning about closes downloaded on
  different sides of a later event does not look at it. All RELIANCE rows were downloaded after 28 Oct 2024, so nothing
  is affected; `corp-actions` gives the WARNING if that ever changes.
- **Open:** event-day closes for SIEMENS, TMPV and VEDL; the jump list; whether stored prices take dividends out.
- **Agent tree page repaired:** since commit 5ce5d62 (25 Dec) a typed backslash-n between two LOG entries was a script
  error, so the page's script did not run. Replaced by a real line break; the script parses again. Test.
- **Red team (30 Dec 2026, part 4): no BLOCK, one RISK item; guarded by a test and logged.**
  1. The limit above is wider than the "different sides" warning: a basis entry is also invisible to the reference-price
     method, which neither halves an earlier reference price nor warns about the bonus. If RELIANCE's event_day_close
     were removed, its factor would be 2,580 / 1,354.40 = 1.905 instead of 0.9509, with only the generic "no event-day
     close" warning. No effect today. A test now fails if that field is removed or the factor moves. Rule: a stock with a
     basis entry needs event_day_close on any earlier event.
