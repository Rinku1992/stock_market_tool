# Blueprint

Source of truth for what we are building. Update this file when the design changes.

## Goal

Help the owner decide if a given stock is good to invest in or not, for three horizons:
short (3-5 months), mid (6-12 months), long (2 years).

Reference products: BlackRock Aladdin (portfolio and risk), Bloomberg Terminal and FactSet
(company research and data). We borrow their structure and features. We cannot match their
data depth.

### What the product must do

1. **Verdict.** For any stock: consider / avoid / no call for each horizon, with the reasons,
   the main risks, and what would change the view.
2. **Company research page.** All key facts in one place: financials, valuation, ownership,
   news, filings, peers. Each one linked to its source. (FactSet / Bloomberg style)
3. **Peer and sector comparison.** The stock against its peers and its own history.
4. **Screening.** Rank the whole universe to find candidates, not only judge one name.
5. **Portfolio view (Zerodha).** Hold / add / trim / exit for each holding, plus
   concentration, overlap and "what if" tests such as a 10% market fall. (Aladdin style)
6. **Monitoring.** Alerts when the conditions behind a view break.

### The benchmark is reliability

- Right numbers. Code computes. The LLM never does maths.
- Traceable. Every claim links to a source.
- Consistent. Same input, same verdict.
- Tested. Backtest and forward test before trusting a rule.
- Honest. Shows confidence. Says "no call" when signals disagree.

## Flow

    data office -> (grade C: refuse) -> stock type router -> desks in parallel
      -> independent review -> scoring engine -> three horizon verdicts

## Units and roles

Type: C = code, L = LLM, B = both.

**0. Data office (gatekeeper)**
symbol and corporate action resolver (C), reconciler (C), freshness clerk (C),
coverage grader (C), point-in-time librarian (C), input guard (C)

**Router**
stock type router (C), sector playbooks (C): bank/NBFC, insurer, IT services, pharma,
commodity, real estate, holding company, loss-making new-age

**1. Market news research**
event clusterer (B), news credibility (B), sentiment shift (B), news impact (C),
priced-in (C), silence analyst (B)

**2. Equity research**
business model (L), financial trend (C), forensic accounts (B), management say-do (B; part 1 built 12 Dec 2026, testing:
promises from earnings call transcripts against filed figures; waits for the owner's transcript downloads),
capital allocation (B; code part built 9 Dec 2026), credit (B; code part built 9 Dec 2026, testing), legal and regulatory action (B).
Valuation (see docs/VALUATION.md): accounting adjustments (B: annual report facts by LLM with quotes, adjustments by code), earnings power (C),
capital returns / ROIC (C), relative valuation (C), reverse valuation (C), value range (C)

**3. Industry and geopolitical research**
sector cycle (B), input cost mapper (C), policy (L), geopolitical exposure (B),
macro regime (C), peer read-through (B)

**4. Market activity and ownership research**
price structure (C), market breadth (C; built 25 Dec 2026, testing, no edge), price zones (C; built 25 Dec 2026, testing, no edge), compared to what (C; built 25 Dec 2026, testing, facts only: price record against the Nifty 50 and a sector basket), liquidity (C), ownership (C; part 1 built 12 Dec 2026, testing: shareholding pattern and
promoter pledge, parser not verified on a real filing, waits for the owner's downloads), insider and deal (C),
derivatives positioning (C), surveillance (C), crowding (B), promoter group (B),
market beta (C)

**5. Event and catalyst desk**
calendar (C), supply (B), index flow (C)

**6. Portfolio and position desk (Zerodha)**
holding context (C), overlap (C), position size (C), thesis tracker (B)

**7. Independent research review (has veto)**
evidence auditor (B), number re-checker (C), bear advocate (L), contradiction finder (L),
pre-mortem (L)

**Judgement**
base rate (C), "compared to what" (C), scenario (B)

**8. Track record office**
call logger (C), calibration officer (C)

**System**
sentinel (C; part 1 built 16 Dec 2026, testing: on demand, what changed for each holding since its last stored run), depth controller (C; built 16 Dec 2026, testing: quick or full per stock, rules in assumptions/depth_rules.json)

## Hard rules

1. An analyst is a plain Python function: `AnalystContext -> AnalystReport`.
2. Only `src/smt/graph.py` imports LangGraph. A test enforces this.
3. The graph is fixed. No LLM decides which analyst runs next.
4. All LLM calls go through `src/smt/llm.py`. Every call is recorded with its tokens, and a budget guard stops any call that would pass the run or day token cap (see DECISIONS.md, 14 Nov 2026).
5. LLM extracts facts with exact quotes. Code decides what facts mean.
6. Every feature has `known_at` and `origin` (code or llm). Reads are point-in-time.
7. Scoring engine and backtest engine are plain code with no LLM.
8. Backtests before the model cutoff date use `code` features only.
9. A rule enters the scoring engine only if a backtest or forward test supports it.
10. No keys in the repo.

## Phases

| Phase | Builds | Done when | Status |
|---|---|---|---|
| 0. Foundation | Schema, feature store, LLM wrapper, graph skeleton | Dummy run gives a valid verdict | Done |
| 1a. Data contract | Vendor-free schemas, validation gate, raw + Parquet storage, adapter interface (see DATA_CONTRACT.md) | A fake vendor loads end to end | Done |
| 1b. Kite adapter | Login, daily prices, holdings | Runs on live data for 5 stocks | Prices run live for RELIANCE. Holdings not yet run live |
| 1c. Data office | Fundamentals adapter, corporate action fix, reconciler, data grade | 5 test stocks load with a grade | Part 1 built 24 Nov 2026 (`smt.data_office`): freshness clerk and coverage grader (price grade, fundamentals grade, overall); replaces the placeholder grade. Corporate action resolver part 1 built 25 Dec 2026, testing (owner registry `assumptions/corporate_actions.json` -> dataset corporate_actions v2; prices adjusted on read in `smt.data.prices.load_bars` for split, bonus, demerger and merger, point in time; `python -m smt.data_cli corp-actions` and `price-jumps`). Part 4 (30 Dec 2026): RELIANCE 1:1 bonus as a basis entry (record only, no factor); SIEMENS left out, close not verified; done for now. Fundamentals vendor, symbol mapping and reconciler still to come |
| 2a. Price analysts | Price structure, liquidity, market beta (rules not backtested, confidence capped) | Reports for RELIANCE on live data | Built, awaiting live run. Market breadth and price zones built 25 Dec 2026, testing (stored data only; calibration: neither passes, weights not written) |
| 2c. Momentum factor | Risk-adjusted 12-1 momentum, ranked across loaded stocks, terciles | Backtest on holdings | Built, awaiting live run |
| 2d. Desk lead | DeskReport schema, weighted combine from versioned weights, LLM summary checked by code | Market activity desk returns a DeskReport | Built |
| 2e. Calibration (learning loop) | Re-score analysts on outcomes, by regime; write new weight versions | Weights change only when evidence does | Built (`python -m smt.calibrate`). Nifty 100 run: no market activity analyst passes, all weights 0. Regime reported only. Recorded as market_activity weights version 2026-11-13.2 |
| 2g. Call logger | "calls" dataset, record command (today only, after 15:30 IST, no duplicates, prices must be current), update-prices | Calls recorded for holdings and Nifty 100 | Built. First day recorded 13 Nov 2026: 115 stocks, 4,830 calls. Needs a run every trading day |
| 2f. Financial trend | NSE results XBRL reader (both formats), point-in-time financials, financial trend analyst | Real Reliance filings load and report | Built. Needs filings for more stocks and quarters |
| 2b. Other code desks | Router, financial trend, valuation, ownership | Each returns a report for the 5 stocks | Router built (lender / real estate / general, from filing tags, segment names and index industry; banks not verified). Lender playbook for financial trend built. Valuation stage A built from NSE filings (earnings power, capital returns, relative valuation; views neutral). Stage B step 1 built: lease, R&D and ESOP figures from annual reports (dataset report_facts, LLM quotes checked by code, owner review). Step 2 built: EV and ROIC including leases, rough ROIC with R&D capitalised (adjustments.py), gold on loan as debt for jewellers (exact date rule), R&D materiality line. Stage C step 1 built: cost of capital from owner-entered inputs (smt.assumptions) and ROIC (lenders: ROE) against it, analyst reverse_valuation. Step 2 built: what the price assumes (no-growth share, implied growth over 10 and 15 years, lenders' implied ROE). Earnings quality built 26 Nov 2026 (code part of forensic accounts: exceptional items, other income and tax rate against profit before tax; working capital days; limits in assumptions/earnings_quality.json). Value range built 30 Nov 2026 (stage D step 1: what-if value per share by growth case and WACC, lenders by lasting ROE and cost of equity; owner scenarios in assumptions/scenarios.json, empty; never picks a case). Forensic notes built 1 Dec 2026 (notes part of forensic accounts: contingent liabilities, related-party loans, purchases and sales, borrowing costs capitalised, auditor opinion, emphasis of matter, Other Matter, unquantified contingent matter, audit firm, from verified annual report rows; limits in assumptions/forensic_limits.json; analyst forensic_notes). One-off items built 7 Dec 2026; core profit second version 8 Dec 2026 (report_facts v4 item one_off_item with three classes: one_time, non_operating, management_excluded; owner-entered from results notes or the press release, confirmed only when every code check passes, management_excluded only with a reconciliation within Rs 2 crore; exceptional items from the filed line, rows there are labels; core profit, P/E, earnings yield and ROE on core profit with a direction row; EBIT and lead ROIC with items excluded by management removed; adjusted other income share; reverse valuation maths unchanged, with a Check). Business model part 1 built 7 Dec 2026 (segments from the results filings: dataset segment_values, reconciled quarters only, segment shares, margins and profit concentration; limits in assumptions/business_model_limits.json; analyst business_model; Business mix block on the page). Business model part 2 built 9 Dec 2026 (annual report segment note: revenue by region, LLM rows with quotes checked and reconciled by code to the printed total and filed revenue within 0.5%; the major-customer sentence found by code; report_facts items geography_revenue and major_customer; region shares, change in share, India share; Check lines in business_model_limits.json v2026-12-09; owner's decisions 9 Dec 2026: a table on revenue including other income reconciles to revenue + other income, a year without filed revenue only to the printed total exactly). Capital allocation built 9 Dec 2026 (analyst capital_allocation, code only: sources and uses from the filed cash flow statements that add up within Rs 1 crore, free cash flow before and after lease payments, payout, net new borrowing, share count and net debt change for the latest 12 months and the last full year; lenders dividends, buybacks and share count only; limits in assumptions/capital_allocation_limits.json; Where the cash went block on the page). Credit analyst built 9 Dec 2026, testing (analyst credit, code only: leverage per debt view, cover on EBIT, EBITDA and cleaned EBIT, fixed charge cover, liquidity, jeweller line, two stress cases, change against a year ago, contingent note; existing definitions reused; lenders not applicable; limits in assumptions/credit_limits.json; Financial health block on the page). Management say-do part 1 built 12 Dec 2026, testing (analyst say_do: promises from earnings call transcripts the owner downloads by hand, pre-filtered by code, read by the LLM with exact quotes checked by code, matched by code to filed figures on the same basis and period: met / missed / not due yet / not checked; score only when met + missed >= 3; datasets documents v2 and promises; no weight; company sites refuse automated access, site register 12 Dec 2026). Ownership part 1 built 12 Dec 2026, testing (analyst ownership: shareholding pattern groups, changes against the previous quarter and a year earlier, promoter pledge, Check lines at starting values; shareholding v2; the XBRL names are not verified on a real filing and nothing is stored until they are; bseindia.com unclear, so not fetched). The rest of C and D, and the other ownership parts to come |
| 3a. Backtest engine | Monthly point-in-time replay, scored on return versus Nifty 50 | Runs on live prices | Built. Only meaningful once many stocks are loaded |
| 3b. Scoring engine | Turns analyst views into a verdict, using weights that backtests support | First real verdict | Built 23 Nov 2026 (`smt.scoring`, weights file desks/weights/verdict.json, all desk weights 0, thresholds score 0.10 and confidence 0.30). Gives no call, with reasons, until desk views are scored on outcomes. Open: review veto, data grade, kill criteria |
| 4. LLM desks | News, credibility, extraction, forensic reading, input guard | Every claim carries a quote | |
| 5. Review + verdict | Review unit, three horizon committees | One full verdict page | Code part of the review built 24 Nov 2026 (`smt.review`): evidence auditor, number re-checker, consistency check, review veto in scoring; Checks section on the stock page. LLM reviewers and committees not built. The three LLM reviewers built 12 Dec 2026, testing (`smt.review_llm`: bear advocate, contradiction finder, pre-mortem on the page's own facts; text only, every point checked by code; `python -m smt.report SYMBOL --case-against`) Horizon committees built 14 Dec 2026, testing (`smt.committees`, code only; map in assumptions/committee_map.json, starting values): per horizon the scoring engine's call unchanged, reasons for and against from the mapped analysts' views, main risks, what would change the view (limit tests within 10% of their limit, missing inputs), analysts not available; Verdict by horizon block on the stock page and the portfolio page. AnalystReport.limit_tests added (7 analysts). |
| 6. Zerodha | Holdings pull, portfolio desk, sentinel | Holdings show hold/add/trim/exit | Holdings pull built (phase 1b). Portfolio desk built 26 Nov 2026, facts only (no hold/add/trim/exit): position size, overlap and risk share, holding context, thesis store (code part); `python -m smt.report --portfolio`. Sentinel part 1 built 16 Dec 2026, testing (`python -m smt.sentinel [--as-of DATE]` and the web page /sentinel, on demand only, no schedule or notifications): for every stored holding, the engine as of the date against the last stored run before it (a sentinel run or a recorded call day): Check lines fired or cleared, limit tests newly within 10% of their limit or 2 points or more closer, call changes, portfolio limits breached or cleared, newly refused stocks, with both values and both dates, a code version change on the line, the owner's latest thesis; first run "baseline recorded". New dataset sentinel_runs (calls unchanged; calls rows written too when record.py's rules allow). Stale prices stop the run with the latest close date and store nothing (the real run of 16 Dec stopped: latest close 13 Nov) |
| 4s. Screening | Universe quick scan with a depth controller | The universe screened on stored data with no LLM | Part 1 built 16 Dec 2026, testing (`python -m smt.scan [--index NIFTY100] [--as-of DATE] [--full SYMBOL ...]` and the web page /scan; `smt.depth`: quick = code analysts on stored data, no LLM, web or Kite, for the universe; full = the engine run with llm=None, for holdings and named stocks; plan with measured time and 0 tokens printed first). Per member: data grade (C listed with the reason, not scanned), stock type, fired Check lines, near-limit items, missing data; sorted by grade, Checks, near items; no score. Real run as of 13 Nov 2026: 100 scanned in 126 s, 0 tokens; only 4 members have filings, so most show no Checks |
| 7. App | Web UI | Type a name, get the report | First step built 23 Nov 2026: `python -m smt.report SYMBOL` writes one page per stock (reports/, Markdown and HTML, not in git) from one engine run. Web app part 1 built 12 Dec 2026, testing: `python -m smt.web` (127.0.0.1 only) shows the same stock and portfolio pages as the command line, with symbol search, as-of date, 15-minute reuse with Rebuild, and the case against only after a confirm page with the dry-run token estimate. No Kite call from the app |

## Weight learning (planned)

Owner's direction of 10 and 11 Dec 2026. **Not built.**

- Weights are learned from history, per sector, not set by hand.
- Walk-forward tests across market periods (each model is fitted on the past and tested on the period after it, never
  on data it was fitted on).
- Every stock in a sector is used, including delisted ones (no survivorship).
- Stages, each one only when the one before is understood:
  1. single-signal tests (does one analyst's view, alone, beat the median stock?);
  2. a linear model;
  3. a tree model;
  4. a neural network built as one block per agent plus a combining layer.
- The page shows the call before and after the network, and whether it changed.
- "Models disagree" is a valid result, printed as such.
- Needs the history load first (many years of filings and prices for whole sectors).

## Defaults in use

Data sources allowed (owner's call, 2026-11-12): paid licensed APIs; official public sources
(NSE and BSE filings, company investor pages, rating agency notes); and other sites only where
their terms allow automated access. No getting around logins, paywalls or anti-bot blocks, and
no unofficial API wrappers. Collected data carries a lower trust tag and is cross-checked.
Fundamentals vendor choice is still open.
Runs on a laptop. Universe: Nifty 100.
