# Valuation

How the equity research desk judges whether a price is fair. Code computes every number. The LLM
never does maths. Rules here are fixed before they are run on outcomes (see DECISIONS.md).

## The five questions

| # | Question | Analyst | Metrics |
|---|---|---|---|
| 1 | Are the numbers clean? | accounting adjustments (stage B) | exceptional items, other income share, related-party and auditor notes, restatements |
| 2 | Is the profit backed by cash? | earnings power (stage A) | 12-month reported and core profit, operating cash, capex, free cash flow, owner earnings, cash conversion, accruals |
| 3 | Does the business earn more than its capital costs? | capital returns (stage A) | ROE, ROIC (EBIT x (1 - tax rate) / invested capital); lenders: ROE, return on assets, credit cost |
| 4 | What does the price assume? | relative valuation (stage A), reverse valuation (stage C) | market value, P/E, core P/E, earnings yield, P/B, dividend yield, EV, EV/EBITDA, EV/Sales, FCF yield; implied growth |
| 5 | What is it worth, with a margin of safety? | value range (stage D) | low / base / high value from the above, margin of safety against the price |

## Rules for every analyst

- Plain code, no LLM. Views stay neutral until a backtest supports a rule.
- Point in time: only filings published by the 15:30 IST close of the as-of date, and prices up to that date.
- Missing is never zero. Shares, face value, equity, revenue and total assets of zero count as missing.
  A filed 0 is real for dividends and minority interest. A missing quarter is named, not filled.
- 12 months (TTM) = the last 4 quarters. Cash flow (filed half-yearly) = half year to this September
  + full year to March - half year to last September. Averages use the balance sheet one year before.
- Consolidated figures first; standalone only when no consolidated filing exists. The basis is stated.
- Share count = paid-up capital / face value, checked against share capital on the balance sheet (2%
  tolerance). A jump above 20% is taken as a split or bonus: only counts from then on are used.
- Cash = cash, bank balances and current investments. Lease liabilities are not in quarterly filings:
  they come from verified annual report facts (report_facts). Where they exist, EV and invested capital
  "including leases" lead and the stage A figure follows as "before leases"; otherwise figures are
  before leases and the report says so.
- Lease figure for a balance sheet date = current + non-current lease liabilities (both verified) for the
  latest fiscal year end on or before it, at most 400 days earlier. EBIT and EBITDA are not changed for
  leases: lease interest is inside finance costs (checked per stock: lease interest <= the fiscal year's
  finance costs), right-of-use depreciation inside depreciation.
- R&D (rough, consolidated only): 3-year life, straight line. Research asset = R0 + 2/3 R1 + 1/3 R2,
  amortisation = (R1 + R2 + R3) / 3; years before the earliest known year are assumed equal to it.
  Narrow (R&D) leads, wide (R&D and innovation) is shown next to it. Under 1% of 12-month revenue to the
  ROIC date: one short "not material" line (features still stored).
- Gold on loan (jewellers): treated as debt, from a verified balance sheet line for the SAME date only
  (no carry forward). Where it exists for every date needed, EV and ROIC including leases and gold on loan
  lead, then including leases, then before leases. Otherwise one fact line and the reason. Half-year
  figures come from the results PDF balance sheet (TITAN: Mar and Sep 2025, Mar and Sep 2026 added 21 Nov
  2026; borrowings checked against the lake on each date so gold is never counted twice).
- EBIT = profit before tax and exceptional items + finance costs - other income.
- A loss means no P/E. Negative EBITDA means EV/EBITDA is "not meaningful".

## Core profit: company-identified items (stage B; 7 Dec 2026, second version 8 Dec 2026)

- Source: report_facts item `one_off_item`, owner-entered from a results filing (quarter end, amount before tax,
  + gain, - loss; the after-tax amount only when the filing states it, or worked out from a stated profit after tax
  excluding the item; the line booked in; the line the filed XBRL puts it in; exact quote and page). Stored as
  proposed (not verified); confirmed only when every code check passes.
- Three classes, each with the company's own words as the quote; the engine stores and prints the class, the quote,
  the document (results notes or press release) and the line, it does not judge:
  - one_time: the filing calls it one-time, non-recurring or exceptional;
  - non_operating: the company calls it non-operational, or it is a fair value or remeasurement gain or loss on its own
    line outside operating profit;
  - management_excluded: the company's results release removes it from operating profit or EBIT, and it is booked
    inside an operating line. Confirmed only when a reconciliation in the filing proves the amount: a stated
    "excluding" figure = reported figure - the items, within Rs 2 crore (the quote alone is not enough).
- Checks for every row: the quote is on the page word for word; the amount is in the quote; the class words are in the
  quote; booked in (or filed in XBRL inside) other income: not larger than that quarter's other income.
- Exceptional items: the filed quarterly exceptional items line gives the amount and the timing. A row booked in
  exceptional items is a label and explanation only, never removed again. Check when the labels and the filed line
  differ for the 12 months by more than Rs 1 crore.
- Core profit (company-identified items removed), 12 months = reported owners' profit - filed exceptional items
  (before tax effect) - the after-tax amounts of the other verified rows in those 4 quarters. When an after-tax amount
  is not stated: a range. One end removes the full pre-tax amount (no tax on it), the other removes amount x
  (1 - 12-month effective tax rate); low and high are the smaller and larger profit.
- Used for: P/E and earnings yield on core profit (relative_valuation), ROE on core profit (capital_returns), each
  directly under the reported one, with a direction row (reported -> core, up or down). EBIT and lead ROIC with
  management_excluded items inside operating lines removed (pre-tax; same invested capital and tax rate), under the
  lead figures. Other income share leaving out non_operating rows the filed XBRL puts inside other income
  (earnings_quality; its Check uses this share). Company-identified items (all three classes) as a share of 12-month
  profit before tax (sum of the absolute pre-tax amounts; Check above 5%, starting value).
- Not changed: the reported EBIT, ROIC, EV, and the reverse valuation maths. The reverse valuation adds a Check when
  NOPAT includes a management_excluded item (the amount, and that implied growth is understated for a gain). A row in
  an operating line that is not management_excluded gives a Check (EBIT not adjusted).
- Example, TITAN, 12 months to Sep 2026 (page as of 9 Dec 2026): owners' profit Rs 7,033 crore; filed exceptional
  items -101; NCI put option gain +671 (after tax 671); customs duty gain +536 (after tax not stated, tax rate 23.8%):
  core profit Rs 5,927 to 6,055 crore, P/E 61.3x reported, 71.2x to 72.7x core.

## Cost of capital (stage C step 1)

- Inputs are entered by the owner (`python -m smt.assumptions set ...`), versioned in
  src/smt/assumptions/cost_of_capital.json with history/. A run on date D uses the latest version entered on
  or before D. Never guessed, never fetched. Stale: G-sec older than 45 days, the other three older than 400.
- Risk-free = 10-year G-sec yield - India default spread (default risk is in the bond yield and in the
  country risk premium; taken off once).
- Beta = 0.67 x raw 1-year beta to Nifty 50 + 0.33 (Blume), kept inside 0.6 to 1.5; range +/- 0.2. Rough:
  one year of prices; an industry beta needs peers (later).
- Cost of equity = risk-free + beta x (mature market ERP + India country risk premium); low, base, high.
- Cost of debt (before tax) = 12-month finance costs / average debt, debt = borrowings (+ leases) (+ gold on
  loan) as the lead ROIC view, same dates. Used only inside 4% to 15%; else cost of equity only.
- WACC at market value weights (debt on the latest date), tax rate as ROIC. Spread = lead ROIC - WACC.
  Lenders: no WACC; ROE against cost of equity.

## What the price assumes (stage C step 2)

Never a forecast, a fair value or a verdict. Lead view of capital_returns; WACC low/base/high from step 1.
- No-growth share = (NOPAT0 / WACC) / lead EV, NOPAT0 = 12-month EBIT x (1 - tax rate).
- Implied growth: NOPAT grows at g for N years (10; lead also 15); reinvestment = NOPAT x g / R, free cash
  flow = NOPAT x (1 - g / R); terminal value at N = NOPAT(N+1) / WACC (new capital then earns only the cost of
  capital, so no terminal growth input). Solved for value = lead EV, g from -10% to +60%; none in range:
  said, no number. R = lead ROIC, and each other ROIC view; R <= WACC: growth adds no value, not solved.
- Lenders: implied lasting ROE = g + P/B x (cost of equity - g), for g = 0 and g = risk-free.
- Flags: real estate (lumpy profit, not reliable); EBIT <= 0 (not computed); price more than 7 days old.

## Value range (stage D step 1)

What-if value under stated assumptions. Not a forecast. The engine never picks a case and never prints one
number as the answer.
- Companies: growth 0, 5, 10, 15, 20, 30, 40, 50% a year for 10 years x WACC low / base / high, same model as
  step 2 (return on new capital = lead ROIC, then only the cost of capital). Value per share = (model EV - lead-view
  debt - minority interest + cash, bank balances and current investments) / share count (relative_valuation's).
  Each cell shows today's price as a % of the value; the row nearest the price (base WACC) is marked; implied
  growth printed under it. Return on new capital <= WACC: that column shows only the 0% row. Equity <= 0: "no
  positive value".
- Owner scenarios (src/smt/assumptions/scenarios.json, owner-entered only, versioned, as-of): bear, base, bull
  with growth, years (10 or 15) and return on new capital (number or lead ROIC). All three needed. Value at base
  WACC and the WACC range; margin of safety against the bear case = 1 - price / bear value.
- Lenders: lasting ROE 10% to 22% x cost of equity low / base / high, growth = risk-free; P/B = (ROE - g) /
  (cost of equity - g); value per share = P/B x book value per share. Cost of equity or ROE <= g: not computed.
- Flags as step 2 (real estate not reliable; EBIT <= 0 not computed; stale price).

## Sector rules

| Type | Router rule | What changes |
|---|---|---|
| Lender | Loans, or interest income with credit cost, in its filings | ROE, return on assets and credit cost replace ROIC. P/B leads. No EV, EV/EBITDA, EV/Sales, FCF yield, owner earnings, cash conversion or accruals (lending is operating cash outflow; debt is raw material) |
| Real estate | Index industry "Realty", or a filing segment named "Real Estate" / "Realty" | P/B leads. P/E carries a warning (profit is booked on handover, so it is lumpy). EBIT and EBITDA lead WITH other income, also shown without; ROIC uses the version with other income. Other income may include interest from joint ventures and project partners (not verified) |
| General | Everything else with filings | All metrics |
| Unknown | No filings | No report numbers |

Banks, insurers and holding companies get their own rules later.

## Build stages

| Stage | Builds | Status |
|---|---|---|
| A | earnings power, capital returns, relative valuation; lender and real estate rules; split, basis and loss traps | Built 13 Nov 2026 |
| B | accounting adjustments: clean-up of exceptional and one-off items, lease liabilities and R&D from annual reports | Leases and R&D built 20 Nov 2026 (facts extracted and reviewed for TCS, TITAN); gold on loan and R&D materiality built 20 Nov 2026; one-off items built 7 Dec 2026; core profit second version 8 Dec 2026 (three classes of company-identified items, reconciliation rule, exceptional items from the filed line; core profit, P/E, earnings yield and ROE; EBIT and lead ROIC with items excluded by management removed) |
| C | reverse valuation: growth and returns the price implies; multiples against own history and peers | Step 1 built 23 Nov 2026: cost of capital (owner-entered inputs) and ROIC against it. Step 2 built 23 Nov 2026: no-growth share, implied growth (10 and 15 years), lenders' implied ROE. Multiples against history and peers planned |
| D | value range and margin of safety; first directional views, only after a backtest | Value range built 30 Nov 2026: what-if table by growth case and WACC (lenders: lasting ROE and cost of equity), owner scenarios with margin of safety against the bear case. Directional views planned (only after a backtest) |
