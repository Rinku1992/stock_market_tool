"""Registry: which analysts sit in which research unit.

Real analysts replace the dummies here, one at a time.
"""

from smt.analysts.base import Analyst
from smt.analysts.business_model import business_model
from smt.analysts.capital_allocation import capital_allocation
from smt.analysts.compared import compared_to_what
from smt.analysts.credit import credit
from smt.analysts.dummy import make_dummy
from smt.analysts.earnings_quality import earnings_quality
from smt.analysts.equity_research import financial_trend
from smt.analysts.forensic_notes import forensic_notes
from smt.analysts.market_activity import breadth, liquidity, market_beta, momentum, price_structure, price_zones
from smt.analysts.ownership import ownership
from smt.analysts.portfolio import holding_context, overlap, position_size, thesis_tracker
from smt.analysts.reverse_valuation import reverse_valuation
from smt.analysts.say_do import say_do
from smt.analysts.valuation import capital_returns, earnings_power, relative_valuation
from smt.schema import AnalystKind

DESKS: dict[str, list[Analyst]] = {
    "equity_research": [business_model, financial_trend, earnings_power, capital_allocation, credit, earnings_quality,
                        forensic_notes, capital_returns, relative_valuation,
                        reverse_valuation, say_do],
    "market_activity": [price_structure, momentum, liquidity, market_beta, ownership, breadth, price_zones,
                        compared_to_what],
    "market_news": [make_dummy("event_clusterer", "market_news", AnalystKind.BOTH)],
    "industry_geo": [make_dummy("sector_cycle", "industry_geo", AnalystKind.BOTH)],
    "event_catalyst": [make_dummy("calendar", "event_catalyst")],
    "portfolio": [position_size, overlap, holding_context, thesis_tracker],
}
