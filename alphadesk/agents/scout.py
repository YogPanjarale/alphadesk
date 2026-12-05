"""Scout (WP 3A). Runs every enabled asset-type plug-in, merges duplicates, ranks, flags urgent leads.
Can't: contact anyone or buy anything."""
from ..models import Lead


def run_scan(asset_types: list[str]) -> list[Lead]:
    """Called by the 07:00 schedule and by the "Scan now" button. Saves and returns new leads."""
    raise NotImplementedError("WP 3A")
