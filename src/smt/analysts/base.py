"""What an analyst is: a plain function from context to report."""

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from smt.data.lake import Lake
from smt.llm import LLMClient
from smt.schema import AnalystReport, LimitTest
from smt.store import FeatureStore


@dataclass(frozen=True)
class AnalystContext:
    symbol: str
    as_of: date
    store: FeatureStore
    llm: LLMClient | None = None
    stock_type: str | None = None
    lake: Lake | None = None
    instrument_id: str | None = None  # ISIN, or IDX:<NAME>


Analyst = Callable[[AnalystContext], AnalystReport]


@dataclass
class LimitBook:
    """Collects an analyst's limit tests. check() records one comparison as the analyst makes it and returns whether it
    fired, so the Check line and its test can never disagree:

        if book.check("net_debt_ebitda_max", "Net debt / EBITDA", x, "above", "x", above(x, lim), text):
            checks.append(text)
    """

    settings: dict
    path: Path
    tests: list[LimitTest] = field(default_factory=list)

    def check(self, name: str, label: str, value: float, direction: str, unit: str, fired: bool, text: str,
              limit: float | None = None) -> bool:
        self.tests.append(LimitTest(name=name, label=label, value=float(value),
                                    limit=float(self.settings["limits"][name] if limit is None else limit),
                                    direction=direction, unit=unit, fired=bool(fired),
                                    limits_file=self.path.name, version=str(self.settings["version"]),
                                    check=text if fired else None))
        return bool(fired)

    def attach(self, report: AnalystReport) -> AnalystReport:
        report.limit_tests = list(self.tests)
        return report
