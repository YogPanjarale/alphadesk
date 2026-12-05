"""Portfolio manager (WP 5D). Decides which leads to pursue and sets opening offer and walk-away price,
within the fund policy and never above fair value. Auto-pursues only at trust level >= 2.
Can't: send messages or buy."""
from ..models import Deal, Lead, Valuation


def plan_deal(lead: Lead, valuation: Valuation) -> Deal | None:
    """Returns a Deal with opening_offer and walk_away_price, or None to pass."""
    raise NotImplementedError("WP 5D")
