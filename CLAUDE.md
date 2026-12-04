# Rules for any Claude session working in this repo

Read `docs/BLUEPRINT.md`, `docs/ANALYST_CHECKLIST.md`, `docs/DATA_CONTRACT.md` and `DECISIONS.md` first. They are the source of truth.

## Hard rules

1. Never read, print, commit or upload `.env`, `data/.kite_token.json`, or any key or token.
2. Never place, modify or cancel orders. Kite is used read-only.
3. Data sources allowed: paid licensed APIs; official public sources (NSE and BSE filings, company
   investor pages, rating agency notes); and other sites as below. No unofficial API wrappers.
   Other sites may be read by code unless their terms of use or robots.txt forbid automated
   access. Before automating a site: read both, and record the site, the two URLs, what they say,
   and the date in the site register. Re-check every 90 days. If either forbids it, or a login,
   paywall, CAPTCHA or block appears, stop: never get around it. Fetch slowly (no more than one
   request every 5 seconds per site) and identify the client honestly. Collected data keeps a
   lower trust tag and must be cross-checked before it can move a verdict.
   (Site register: `src/smt/sources/site_register.json`; every such fetch calls
   `smt.sources.site_guard.before_fetch` first. Owner's decision, 1 Dec 2026.)
4. Only `src/smt/graph.py` may import LangGraph. Analysts are plain functions.
5. All LLM calls go through `src/smt/llm.py`.
6. All data enters through an adapter and the contract in `src/smt/data/contract.py`.
   Never write to `data/lake/canonical` by hand.
7. Code computes numbers. The LLM extracts facts with exact quotes. It never does maths or gives verdicts.
8. Do not state anything about a vendor, an API or a data value that you have not checked. Say "not verified" instead.

## Working rules

- Before any plan or build, run docs/ANALYST_CHECKLIST.md (Part A always,
  the Part B modules and Part C sector playbook that fit, Part D for code). Put the 'Checklist result'
  block at the top of your reply. The standard is what a great analyst or fund manager would build,
  not a generic solution. Follow its stop rules.
- Run `git pull` before starting. Work on a branch, run `pytest`, then merge to `main`.
- Every change needs tests. `pytest` must pass before a push.
- GitHub runs all tests on every push (`.github/workflows/tests.yml`). After a push, check the run passed:
  `gh run list --limit 1`. A red run on `main` is fixed before any new work.
- After a push, check that new files are really in git: `git ls-files <path>`.
- Log each design choice in `DECISIONS.md` with the reason.
- Before merging any branch, run the red-team agent on it. Fix every BLOCK item or stop and ask the
  owner. Log RISK items in DECISIONS.md. End your reply with a 'Red team note' that prints the
  agent's output as it is.
- Update the status table in `docs/BLUEPRINT.md` when a phase step is done.
- Keep `docs/agent_tree.html` current: the PROGRESS block (now, next, waiting on the owner), the
  LOG list, and each analyst's status code. It is the owner's view of what is being built.
- Start each reply about build work with one line: "Working on: <analyst> (<unit>)".
- Keep answers to the owner short, in simple English.
- Commands that need the Kite login (`python -m smt.kite_cli ...`) only work on the owner's machine.
