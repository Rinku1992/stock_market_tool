"""Pure maths for market breadth and price zones. No I/O. Rules in DECISIONS.md (25 Dec 2026), fixed before any run."""

from dataclasses import dataclass

SWING_HALF = 10  # a swing is the highest (lowest) close of the 21-day window centred on it
ZONE_MERGE = 0.02  # a level joins a zone within 2% above the zone's lowest level
ZONE_LOOKBACK = 500  # trading days of closes used for swings (about 2 years)
NEAR = 0.03  # "within 3%" of a zone
MIN_TOUCHES = 3
BREADTH_UP, BREADTH_DOWN = 0.60, 0.40
BREADTH_LOOKBACK = 20  # trading days for "rising" / "falling" and the advance-decline change
HIGH_LOW_DAYS = 250


def swings(closes: list[float], half: int = SWING_HALF) -> list[tuple[int, float, str]]:
    """(index, close, "high" or "low") for each swing. Only days with a full window on both sides (no look-ahead);
    equal closes inside one window: the first one counts."""
    out = []
    for i in range(half, len(closes) - half):
        w = closes[i - half:i + half + 1]
        c = closes[i]
        first = w.index(c) == half  # no equal close earlier in the window
        if c == max(w) and first:
            out.append((i, c, "high"))
        elif c == min(w) and first:
            out.append((i, c, "low"))
    return out


@dataclass(frozen=True)
class Zone:
    price: float  # average of its levels
    low: float
    high: float
    touches: int


def zones(levels: list[float], merge: float = ZONE_MERGE) -> list[Zone]:
    """Levels sorted by price; one joins the current zone when within `merge` above the zone's lowest level."""
    out, cur = [], []
    for x in sorted(levels):
        if cur and x <= cur[0] * (1 + merge):
            cur.append(x)
            continue
        if cur:
            out.append(Zone(sum(cur) / len(cur), cur[0], cur[-1], len(cur)))
        cur = [x]
    if cur:
        out.append(Zone(sum(cur) / len(cur), cur[0], cur[-1], len(cur)))
    return out


def nearest(zs: list[Zone], close: float) -> tuple[Zone | None, Zone | None]:
    """(support: highest zone at or below the close, resistance: lowest zone above it)."""
    below = [z for z in zs if z.price <= close]
    above = [z for z in zs if z.price > close]
    return (max(below, key=lambda z: z.price) if below else None, min(above, key=lambda z: z.price) if above else None)


def zone_view(close: float, zs: list[Zone], near: float = NEAR, min_touches: int = MIN_TOUCHES) -> str:
    """positive: close 0% to 3% above a support with 3+ touches; negative: close above 0% and up to 3% below a
    resistance with 3+ touches; both or neither: neutral."""
    up = any(z.touches >= min_touches and z.price <= close <= z.price * (1 + near) for z in zs)
    down = any(z.touches >= min_touches and close < z.price <= close * (1 + near) for z in zs)
    return "positive" if up and not down else "negative" if down and not up else "neutral"


def share_above(series: list[list[float]], n: int) -> tuple[float | None, int]:
    """Share of series (closes, oldest first) with n+ closes whose last close is above their n-day average."""
    ok = [s for s in series if len(s) >= n]
    if not ok:
        return None, 0
    return sum(s[-1] > sum(s[-n:]) / n for s in ok) / len(ok), len(ok)


def breadth_view(pct_now: float | None, pct_before: float | None) -> str:
    if pct_now is None or pct_before is None:
        return "neutral"
    if pct_now > BREADTH_UP and pct_now > pct_before:
        return "positive"
    if pct_now < BREADTH_DOWN and pct_now < pct_before:
        return "negative"
    return "neutral"
