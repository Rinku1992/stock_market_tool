"""EPS hand check on stored filings (data office, 24 Dec 2026).

Each filed EPS line is set against the profit it should come from, divided by the share count:

    implied EPS = profit / shares,   shares = paid-up equity capital / face value (both as filed for the period)

    total         eps_basic / eps_diluted (filed as ...FromContinuingAndDiscontinuedOperations) vs owners' profit
    continuing    xbrl:...EarningsLossPerShareFromContinuingOperations   vs owners' profit - discontinued profit
    discontinued  xbrl:...EarningsLossPerShareFromDiscontinuedOperations vs profit from discontinued operations

When paid-up capital disagrees with the balance-sheet share capital of the same date by more than 2%, the balance-sheet
figure is used (the same rule as valuation's share count; GODREJPROP's Sep 2026 filing gives paid-up capital of Rs 5
crore against Rs 150.61 crore on its balance sheet). The count is the closing count, not the weighted average the
company uses, and the discontinued profit includes any minority share (the filing gives no owners' split for it). So the check is rough on purpose:
a line passes when |filed - implied| <= max(5% of |implied|, Rs 0.10). It finds EPS that is far off (a sign, a
missing gain, a wrong line), not a rounding difference. Filed values are never changed by it; a line not filed, or a
period without capital or face value, is "not checked" (missing is never zero).

Nothing reads EPS today (P/E is market value / owners' profit); the check is for anyone who will.
"""

from __future__ import annotations

REL_TOL = 0.05
ABS_TOL = 0.10  # rupees a share

LINES = {
    "basic": {
        "total": ("eps_basic", "net_profit_owners"),
        "continuing": ("xbrl:BasicEarningsLossPerShareFromContinuingOperations", "owners_continuing"),
        "discontinued": ("xbrl:BasicEarningsLossPerShareFromDiscontinuedOperations",
                         "xbrl:ProfitLossFromDiscontinuedOperationsAfterTax"),
    },
    "diluted": {
        "total": ("eps_diluted", "net_profit_owners"),
        "continuing": ("xbrl:DilutedEarningsLossPerShareFromContinuingOperations", "owners_continuing"),
        "discontinued": ("xbrl:DilutedEarningsLossPerShareFromDiscontinuedOperations",
                         "xbrl:ProfitLossFromDiscontinuedOperationsAfterTax"),
    },
}
DISCONTINUED_PROFIT = "xbrl:ProfitLossFromDiscontinuedOperationsAfterTax"
OWNERS_CONTINUING = "owners_continuing"  # computed here: owners' profit - discontinued profit (or owners' profit)
SHARE_MISMATCH = 0.02
EPS_LINES = {eps for kinds in LINES.values() for eps, _ in kinds.values()}
NEEDED = (EPS_LINES | {p for kinds in LINES.values() for _, p in kinds.values()} | {"paid_up_capital", "face_value",
          "share_capital", "net_profit"}) - {OWNERS_CONTINUING}


def shares(lines: dict) -> float | None:
    cap, face, sc = lines.get("paid_up_capital"), lines.get("face_value"), lines.get("share_capital")
    if sc is not None and sc > 0 and (cap is None or cap <= 0 or abs(cap / sc - 1) > SHARE_MISMATCH):
        cap = sc
    if cap is None or not face or face <= 0 or cap <= 0:
        return None
    return cap / face


def owners_profit(lines: dict, consolidated: bool = True) -> float | None:
    """Owners' profit; a standalone filing has no owners' line, so there it is the profit for the period."""
    own = lines.get("net_profit_owners")
    return own if own is not None or consolidated else lines.get("net_profit")


def owners_continuing(lines: dict, consolidated: bool = True) -> float | None:
    own = owners_profit(lines, consolidated)
    if own is None:
        return None
    disc = lines.get(DISCONTINUED_PROFIT)
    return own - disc if disc is not None else own


def has_discontinued(lines: dict) -> bool:
    v = lines.get(DISCONTINUED_PROFIT)
    return v is not None and v != 0


def check_period(lines: dict, consolidated: bool = True) -> list[dict]:
    """lines: {line_item: value} for one stock, period end, period type and basis. One dict per filed EPS line."""
    n = shares(lines)
    lines = {**lines, OWNERS_CONTINUING: owners_continuing(lines, consolidated),
             "net_profit_owners": owners_profit(lines, consolidated)}
    out = []
    for kind, parts in LINES.items():
        for part, (eps_item, profit_item) in parts.items():
            eps = lines.get(eps_item)
            if eps is None:
                continue
            profit = lines.get(profit_item)
            r = {"kind": kind, "part": part, "eps_item": eps_item, "eps": eps, "profit_item": profit_item,
                 "profit": profit, "shares": n, "implied": None, "ok": None}
            if profit is None or n is None:
                r["note"] = "not checked: " + ("profit not filed" if profit is None else "no capital or face value")
            else:
                implied = profit / n
                r["implied"] = implied
                r["ok"] = abs(eps - implied) <= max(REL_TOL * abs(implied), ABS_TOL)
                r["note"] = (f"{eps:.2f} filed against {implied:.2f} implied "
                             f"(profit {profit / 1e7:,.0f} crore / {n / 1e7:,.2f} crore shares)")
            out.append(r)
    return out


def load_periods(lake, instrument_ids: list[str] | None = None) -> dict[tuple, dict]:
    """{(instrument_id, period_end, period_type, consolidated): {line_item: value}}, latest stored value per line."""
    if lake is None or not lake.has("financials"):
        return {}
    items = sorted(NEEDED)
    cond, params = f"line_item IN ({', '.join('?' * len(items))})", list(items)
    if instrument_ids:
        cond += f" AND instrument_id IN ({', '.join('?' * len(instrument_ids))})"
        params += list(instrument_ids)
    rows = lake.query(
        f"""SELECT instrument_id, period_end, period_type, consolidated, line_item, value FROM (
                SELECT *, row_number() OVER (PARTITION BY instrument_id, period_end, period_type, consolidated,
                                             line_item ORDER BY published_at DESC) rn
                FROM {lake.read_sql('financials')} WHERE {cond}) WHERE rn = 1""", params)
    out: dict[tuple, dict] = {}
    capital = {}
    for iid, pe, pt, cons, item, v in rows:
        if item == "share_capital":
            if pt == "I":
                capital[(iid, pe, cons)] = v
            continue
        out.setdefault((iid, pe, pt, cons), {})[item] = v
    for (iid, pe, pt, cons), lines in out.items():  # balance-sheet share capital of the same date, when filed
        if (iid, pe, cons) in capital:
            lines["share_capital"] = capital[(iid, pe, cons)]
    return out


def scan(lake, instrument_ids: list[str] | None = None) -> list[tuple]:
    """[(key, has_discontinued, results)] for every stored period with at least one EPS line, sorted."""
    res = []
    for key, lines in sorted(load_periods(lake, instrument_ids).items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2], kv[0][3])):
        checks = check_period(lines, consolidated=bool(key[3]))
        if checks:
            res.append((key, has_discontinued(lines), checks))
    return res
