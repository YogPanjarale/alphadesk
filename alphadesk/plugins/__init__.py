"""Asset-type plug-ins (WP 2A, 2B, 5E). One module per asset type, each a LeadSource.

Rule: never scrape a site whose terms forbid it (see docs/research). Every plug-in can also load
a saved snapshot from data/snapshots/, so the demo runs even if a site is down.
"""
from typing import Protocol

from ..models import Lead


class LeadSource(Protocol):
    asset_type: str  # one of config.ASSET_TYPES

    def fetch(self, location: str) -> list[Lead]:
        """Return fresh leads (not yet saved)."""
        ...


REGISTRY: dict[str, LeadSource] = {}  # asset_type -> plug-in; filled as plug-ins are built
