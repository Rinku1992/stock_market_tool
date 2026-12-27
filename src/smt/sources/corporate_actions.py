"""Adapter: the owner's corporate action registry (src/smt/assumptions/corporate_actions.json) -> corporate_actions.

No network. The file's bytes are the raw payload (kept in the raw layer); parse is pure. published_at is the ex-date
at 09:00 India time (the special pre-open, when the reference price is set): the event is known from then on.
"""

import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

REGISTRY = Path(__file__).resolve().parent.parent / "assumptions" / "corporate_actions.json"
IST = timezone(timedelta(hours=5, minutes=30))
NEEDED = ("instrument_id", "ex_date", "type", "previous_close", "reference_price", "added_on")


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
            missing = [k for k in NEEDED if a.get(k) in (None, "")]
            if missing:
                raise ValueError(f"registry entry {a.get('symbol')} {a.get('ex_date')}: missing {', '.join(missing)}")
            if not (a["previous_close"] > 0 and a["reference_price"] > 0):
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
                        "prev_close": float(a["previous_close"]), "ref_price": float(a["reference_price"]),
                        "added_on": date.fromisoformat(a["added_on"]),
                        "event_close": None if ec is None else float(ec),
                        "source_ref": "; ".join(a.get("source_urls") or a.get("sources", [])) or None,
                        "published_at": datetime.combine(ex, time(9, 0), IST).astimezone(timezone.utc)})
        return out
