"""The morning pipeline until WP 7A replaces it with the LangGraph workflow: Scout -> Appraiser.

Used by the Scan now button, `flask scan` and the scheduler, so all three do the same thing.
"""
from .agents.appraiser import appraise_many
from .agents.scout import enabled_asset_types, run_scan
from .models import Lead


def morning_scan(asset_types: list[str] | None = None) -> list[Lead]:
    """Scan, save and value new leads. Returns the new leads, best first."""
    new = run_scan(asset_types if asset_types is not None else enabled_asset_types())
    appraise_many(new)
    return new
