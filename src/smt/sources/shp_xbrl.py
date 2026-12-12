"""Shareholding pattern XBRL (SEBI LODR regulation 31, filed each quarter) -> the shareholding dataset.

The owner downloads the XBRL file BY HAND (nseindia.com is never fetched; bseindia.com gave no readable robots.txt or
terms on 12 Dec 2026, so it is not fetched either). The owner gives the symbol, the quarter end and the filing date.

    elements(payload)  every element and category member name holding share counts, %, or pledged shares (print first)
    parse(payload, map) one row per group: promoter, fpi, mf, other_dii, retail_other, total

Rules (DECISIONS.md, 12 Dec 2026):
- The element and member names come from src/smt/sources/shp_map.json. Each group is the sum of its listed members'
  share counts; pct = shares / total shares x 100 (code). The filing's own % is kept as filed_pct, not used.
- Pledged or otherwise encumbered shares: the promoter members' sum, stored on the promoter row.
- Sum check: the five groups add up to 100% +/- 0.1 point of total shares; else every row of the quarter is stored with
  quarter_ok = false and the reason, and the quarter is never used.
- Every fact of a mapped element must be dated at the quarter end (instant or period end); otherwise the file is
  refused. Total shares not filed: refused. A member's value is the first listed element filed for it (two elements
  are never added up); only facts whose context carries exactly that one member count.
- The adapter refuses to store while the map is not verified on a real filing.
- Missing is never zero: a group with no fact is not stored as 0 shares; the sum check then fails and says which.
- published_at = the end of the filing day, India time (the owner's date, never guessed): a pattern filed on day D is
  used from D + 1.
"""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

MAP = Path(__file__).with_name("shp_map.json")
GROUPS = ("promoter", "fpi", "mf", "other_dii", "retail_other")
SUM_TOL = 0.1  # percentage points
IST = timezone(timedelta(hours=5, minutes=30))
_KEYS = re.compile(r"share|pledg|encumb|promoter|institution|foreign|mutual|public|holding", re.I)


def load_map(path: Path | None = None) -> dict:
    return json.loads((path or MAP).read_text())


def _local(tag: str) -> str:
    return tag.split("}", 1)[-1].split(":", 1)[-1]


@dataclass
class Fact:
    name: str
    members: tuple[str, ...]  # local names of the context's explicit members ("" when none)
    end: date | None
    value: float


def read(payload: bytes) -> list[Fact]:
    """Every numeric fact with its context's members and date."""
    root = ET.fromstring(payload)
    ctx = {}
    for c in root.iter():
        if _local(c.tag) != "context":
            continue
        mem = tuple(sorted(_local((m.text or "").strip()) for m in c.iter() if _local(m.tag) == "explicitMember"))
        end = None
        for d in c.iter():
            if _local(d.tag) in ("instant", "endDate") and d.text:
                end = date.fromisoformat(d.text.strip()[:10])
        ctx[c.get("id")] = (mem or ("",), end)
    out = []
    for e in root.iter():
        ref = e.get("contextRef")
        if ref is None or ref not in ctx or e.text is None:
            continue
        try:
            v = float(e.text.strip().replace(",", ""))
        except ValueError:
            continue
        out.append(Fact(_local(e.tag), *ctx[ref], v))
    return out


def elements(payload: bytes) -> list[str]:
    """Lines for the owner: element name, members, date and value of every fact that looks like a share count, a %, a
    category or a pledge."""
    lines = []
    for f in read(payload):
        if _KEYS.search(f.name) or any(_KEYS.search(m) for m in f.members):
            lines.append(f"{f.name} | members: {', '.join(m or '(none)' for m in f.members)} | {f.end} | {f.value:,.4f}")
    return sorted(set(lines))


def _member_value(facts: list[Fact], names: list[str], member: str, end: date) -> float | None:
    """One member's value: the FIRST listed element that is filed for it (never two elements added up). Only facts whose
    context carries this one member and no other dimension count, so a fact is never counted under two members."""
    for n in names:
        vals = [f.value for f in facts if f.name == n and f.end == end and f.members == (member,)]
        if len(vals) > 1:
            raise ValueError(f"{n} is filed {len(vals)} times for {member or 'no member'} on {end}")
        if vals:
            return vals[0]
    return None


def _sum(facts: list[Fact], names: list[str], members: list[str], end: date) -> float | None:
    vals = [v for v in (_member_value(facts, names, m, end) for m in members) if v is not None]
    return sum(vals) if vals else None


def parse(payload: bytes, instrument_id: str, period_end: date, filed_on: date, m: dict | None = None) -> list[dict]:
    """One row per group and one total row (shareholding v2)."""
    m = m or load_map()
    facts = read(payload)
    el, mem = m["elements"], m["members"]
    used = [f for f in facts if f.name in el["shares"] + el["pct"] + el["pledged"]]
    if not used:
        raise ValueError("no share count, % or pledge element of the map in this file (print `elements` and fix the map)")
    wrong = sorted({str(f.end) for f in used if f.end != period_end})
    if wrong:  # every fact of a mapped element must be dated at the quarter end
        raise ValueError(f"the file has facts dated {', '.join(wrong)}, not the quarter end {period_end}; refused")
    # total shares: the first listed total member that is filed (a sum would count a dimensionless copy twice)
    total = next((v for v in (_sum(facts, el["shares"], [t], period_end) for t in mem["total"]) if v is not None), None)
    doc = hashlib.sha256(payload).hexdigest()
    published = datetime(filed_on.year, filed_on.month, filed_on.day, 23, 59, 59, tzinfo=IST).astimezone(timezone.utc)
    shares = {g: _sum(facts, el["shares"], mem[g], period_end) for g in GROUPS}
    filed = {g: _sum(facts, el["pct"], mem[g], period_end) for g in GROUPS}
    pledged = _sum(facts, el["pledged"], mem["promoter"], period_end)
    missing = [g for g in GROUPS if shares[g] is None and g != "promoter"]
    if total is None or total <= 0:  # nothing to divide by: the file is refused, no row stored with a made-up %
        raise ValueError("total shares not filed in this file; refused")
    if missing:
        ok, note = False, f"no share count for {', '.join(missing)} (missing is never zero)"
    else:
        s = sum((shares[g] or 0.0) for g in GROUPS) / total * 100  # promoter missing = widely held (no promoter group)
        ok = abs(s - 100) <= SUM_TOL
        note = (f"groups add up to {s:.2f}% of total shares {total:,.0f} (must be 100% +/- {SUM_TOL} point)"
                + ("" if shares["promoter"] is not None else "; no promoter group filed"))
    rows = []
    for g in GROUPS + ("total",):
        n = total if g == "total" else shares[g]
        if n is None:
            continue
        rows.append({"instrument_id": instrument_id, "period_end": period_end, "holder_category": g, "shares": n,
                     "pct": n / total * 100, "filed_pct": None if g == "total" else filed[g],
                     "pledged_shares": pledged if g == "promoter" else None, "quarter_ok": ok, "check_note": note,
                     "doc_id": doc, "published_at": published})
    return rows


class ShpXbrlFile:
    """Adapter (shareholding): a shareholding pattern XBRL file the owner downloaded by hand."""

    name = "nse_manual_file"
    dataset = "shareholding"
    raw_ext = "xml"

    def __init__(self, path: str | Path, instrument_id: str, period_end: date, filed_on: date, m: dict | None = None,
                 allow_unverified: bool = False):
        self.path, self.instrument_id, self.period_end, self.filed_on = Path(path), instrument_id, period_end, filed_on
        self.m = m or load_map()
        if not self.m.get("verified_on_real_filing") and not allow_unverified:  # tests only may pass allow_unverified
            raise ValueError("shp_map.json is not verified on a real filing: nothing may be stored yet")

    @property
    def context(self) -> dict:
        return {"instrument_id": self.instrument_id, "file": self.path.name, "period_end": str(self.period_end),
                "filed_on": str(self.filed_on)}

    def fetch(self) -> bytes:
        return self.path.read_bytes()

    def parse(self, payload: bytes) -> list[dict]:
        return parse(payload, self.instrument_id, self.period_end, self.filed_on, self.m)
