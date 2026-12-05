"""Market analyst (WP 6C). Writes and updates the playbook (what counts as an opportunity)
from simulator results. Reviews daily; changes only when results justify it, and logs why."""
from ..models import Criterion


def review_playbook() -> list[Criterion]:
    raise NotImplementedError("WP 6C")
