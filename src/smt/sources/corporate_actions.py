"""Adapter: the owner's corporate action registry (src/smt/assumptions/corporate_actions.json) -> corporate_actions.

No network. The file's bytes are the raw payload (kept in the raw layer); parse is pure. published_at is the ex-date
at 09:00 India time (the special pre-open, when the reference price is set): the event is known from then on.

Basis entry (30 Dec 2026): a split or bonus with "already_in_stored_prices": true. The stored history was downloaded
after its ex-date and already carries it, so it is a record only: no prices are given, and the reader (events() skips
rows without prices) applies no factor and gives no warning.
"""

import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from smt.data.prices import BASIS_ACTIONS

REGISTRY = Path(__file__).resolve().parent.parent / "assumptions" / "corporate_actions.json"
IST = timezone(timedelta(hours=5, minutes=30))
NEEDED = ("instrument_id", "ex_date", "type", "previous_close", "reference_price", "added_on")
BASIS_NEEDED = ("instrument_id", "ex_date", "type", "ratio", "source_urls", "added_on")
BASIS_REFUSED = ("previous_close", "reference_price", "event_day_close")  # with prices the reader would apply a factor


class CorporateActionsRegistry:
    name, dataset, raw_ext = "owner_registry", "corporate_actions", "json"

    def __init__(self, path: Path = REGISTRY):
        self.path = Path(path)
        self.context = {"file": self.path.name}

    def fetch(self) -> bytes:
        return self.path.read_bytes()

    def parse(self, payload: bytes) -> list[dict]:
        out = []
        for a in json.loads(payload)["actions"]:
            basis = a.get("already_in_stored_prices") is True
            missing = [k for k in (BASIS_NEEDED if basis else NEEDED) if a.get(k) in (None, "", [])]
            if missing:
                raise ValueError(f"registry entry {a.get('symbol')} {a.get('ex_date')}: missing {', '.join(missing)}")
            if basis and (a["type"] not in BASIS_ACTIONS or any(a.get(k) is not None for k in BASIS_REFUSED)):
                raise ValueError(f"registry entry {a.get('symbol')} {a['ex_date']}: already_in_stored_prices is only for "
                                 "a split or bonus, without prices")
            if not basis and not (a["previous_close"] > 0 and a["reference_price"] > 0):
                raise ValueError(f"registry entry {a.get('symbol')}: prices must be above 0")
            ec = a.get("event_day_close")
            if ec is not None and not ec > 0:
                raise ValueError(f"registry entry {a.get('symbol')}: event_day_close must be above 0")
            num, den = (float(x) for x in a["ratio"].split(":")) if a.get("ratio") else (None, None)
            ex = date.fromisoformat(a["ex_date"])
            out.append({"instrument_id": a["instrument_id"], "ex_date": ex, "action_type": a["type"],
                        "ratio_num": num, "ratio_den": den, "amount": None,
                        "details": f"{a.get('symbol', '')}: {a.get('details', '')} Sources: "
                                   + "; ".join(a.get("sources", []) + a.get("source_urls", []))
                                   + (f" ({a['source_note']})" if a.get("source_note") else ""),
                        "prev_close": None if basis else float(a["previous_close"]),
                        "ref_price": None if basis else float(a["reference_price"]),
                        "added_on": date.fromisoformat(a["added_on"]),
                        "event_close": None if ec is None else float(ec),
                        "source_ref": "; ".join(a.get("source_urls") or a.get("sources", [])) or None,
                        "published_at": datetime.combine(ex, time(9, 0), IST).astimezone(timezone.utc)})
        return out
