"""Risk agent (WP 5C). An AI that WRITES and updates rules; rules.py ENFORCES them.
Stricter rules go active at once; looser rules get status pending_approval.
Learns from outcomes and summaries only, never raw seller text. Can't exceed the fund policy."""
from ..models import Rule


def review() -> list[Rule]:
    """Looks at recent deal outcomes and guard flags; returns new or changed rules."""
    raise NotImplementedError("WP 5C")
