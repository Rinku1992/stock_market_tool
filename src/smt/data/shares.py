"""Share count from filed numbers: the one rule shared by valuation and the review's number re-checker (24 Dec 2026).

Moved here from smt.analysts.valuation unchanged, so the re-checker (which imports no analyst helper) uses the same
count as valuation (owner's decision 24 Dec 2026: one shared function, no copy). The trade-off: the market value
re-check is no longer independent on the share count; a fault in this rule would pass both.

    1. count = paid-up capital / face value from each filing's quarter.
    2. Where the filing also has a balance sheet, its share capital must agree within 2%; if not, the
       balance-sheet figure is used and the filing is flagged.
    3. June and December filings have no balance sheet: if paid-up capital disagrees by more than 2%
       with the nearest balance sheet, the filing is flagged and its count is not used.
    4. A change of more than 20% between filings is a likely split or bonus: only counts from after it are used.

`by` is {(period_end, period_type, line_item): value}. A capital, face value or share capital of 0 or less is an
unfilled tag, not a value (read as missing).
"""

from datetime import date

SHARE_MISMATCH = 0.02  # paid-up capital vs balance-sheet share capital
SHARE_JUMP = 0.20  # change in share count between filings that means a likely split or bonus
_POSITIVE = {"paid_up_capital", "face_value", "share_capital"}


def _get(by: dict, d: date, pt: str, item: str) -> float | None:
    v = by.get((d, pt, item))
    return None if v is None or (item in _POSITIVE and v <= 0) else v


def _cr(v: float) -> str:
    return f"Rs {v / 1e7:,.0f} crore"


def share_counts(by: dict) -> tuple[list[tuple[date, float]], list[str]]:
    """Every usable (filing date, share count), oldest first, and flags."""
    flags, counts = [], []
    bs_dates = sorted({e for (e, pt, item) in by if pt == "I" and item in ("equity", "total_assets")})
    sc_dates = [d for d in bs_dates if _get(by, d, "I", "share_capital") is not None]
    for e in sorted({e for (e, pt, i) in by if pt == "Q" and i == "paid_up_capital"}):
        pu, fv = _get(by, e, "Q", "paid_up_capital"), _get(by, e, "Q", "face_value")
        if pu is None or fv is None:
            continue
        sc = _get(by, e, "I", "share_capital")
        if sc is not None:
            if abs(pu / sc - 1) > SHARE_MISMATCH:
                flags.append(f"filing for {e}: paid-up capital {_cr(pu)} disagrees with balance-sheet share capital "
                             f"{_cr(sc)}; the balance-sheet figure is used")
                pu = sc
        elif sc_dates:
            near = min(sc_dates, key=lambda d: abs((d - e).days))
            ref = _get(by, near, "I", "share_capital")
            if abs(pu / ref - 1) > SHARE_MISMATCH:
                flags.append(f"filing for {e}: paid-up capital {_cr(pu)} disagrees with share capital {_cr(ref)} on the "
                             f"nearest balance sheet ({near}); this filing's share count is not used")
                continue
        counts.append((e, pu / fv))
    for (d0, n0), (d1, n1) in zip(counts, counts[1:]):
        if abs(n1 / n0 - 1) > SHARE_JUMP:
            flags.append(f"share count changed {n1 / n0 - 1:+.0%} between {d0} and {d1}: likely a split or bonus, "
                         f"so only share counts from {d1} on are used")
            counts = [(d, n) for d, n in counts if d >= d1]
    return counts, flags


def share_count(by: dict) -> tuple[float | None, date | None, list[str]]:
    """Latest usable share count, its filing date, and flags."""
    counts, flags = share_counts(by)
    if not counts:
        return None, None, flags
    return counts[-1][1], counts[-1][0], flags
