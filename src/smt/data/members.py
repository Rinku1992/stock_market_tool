"""Reads of stored index membership."""

from smt.data.lake import Lake


def index_members(lake: Lake, index_id: str) -> list[tuple[str, str | None]]:
    """(ISIN, symbol) of the most recently stored member list of an index."""
    if not lake.has("index_members"):
        return []
    src = lake.read_sql("index_members")
    return lake.query(
        f"""SELECT instrument_id, source_ref FROM {src}
            WHERE index_id = ? AND valid_from = (SELECT max(valid_from) FROM {src} WHERE index_id = ?)
            ORDER BY source_ref""",
        [index_id, index_id],
    )


def symbol_to_isin(lake: Lake) -> dict[str, str]:
    """Symbol -> ISIN from your stored holdings and the Nifty 100 list."""
    from smt.data.holdings import latest_holdings

    known = {}
    for isin, sym in latest_holdings(lake) + index_members(lake, "IDX:NIFTY100"):
        if sym:
            known[sym.upper()] = isin
    return known


def members_asof(lake: Lake, index_id: str, as_of) -> list[tuple[str, str | None]]:
    """(ISIN, symbol) of the latest stored list of the index that starts on or before as_of (a stock dropped from a
    later list is not carried on), less any member whose valid_to has passed. A date before the first stored list
    gives no members (never today's list used for the past)."""
    if not lake.has("index_members"):
        return []
    src = lake.read_sql("index_members")
    return lake.query(
        f"""SELECT DISTINCT instrument_id, source_ref FROM {src}
            WHERE index_id = ? AND (valid_to IS NULL OR valid_to > ?)
              AND valid_from = (SELECT max(valid_from) FROM {src} WHERE index_id = ? AND valid_from <= ?)
            ORDER BY source_ref, instrument_id""",
        [index_id, as_of, index_id, as_of],
    )
