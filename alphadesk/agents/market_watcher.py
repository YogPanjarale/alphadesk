"""Market watcher (WP 3E). Applies the active playbook to news and prices (news passes the guard first)
and creates suggestion cards. Every suggestion goes into the simulator. Can't: trade for real."""
from ..models import Suggestion


def scan_markets() -> list[Suggestion]:
    raise NotImplementedError("WP 3E")
