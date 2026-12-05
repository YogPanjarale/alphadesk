"""Asset-type plug-ins (WP 2A, 2B, 5E). One module per asset type, each a LeadSource.

Rule: never scrape a site whose terms forbid it (see docs/research). Every plug-in can also load
a saved snapshot from data/snapshots/, so the demo runs even if a site is down.

How to add a plug-in (WP 2B, 5E):
  1. Write `data/snapshots/<asset_type>.json`: a list of objects with the `Lead` fields
     (see `electronics.json`). An optional top-level `"planted": "<why>"` marks a demo item
     that must always be returned; it is not stored on the Lead.
  2. Write `plugins/<asset_type>.py` with a class that has `asset_type` and `fetch(location)`,
     decorated with `@register`. Return `load_snapshot(...)` when there is no live source.
  3. Import the module at the bottom of this file.

Plug-ins return listing text as-is. Listings are UNTRUSTED: the Scout (WP 3A) must pass titles and
descriptions through `guard.check()` before any agent reads them.
"""
import json
from pathlib import Path
from typing import Protocol

from flask import current_app, has_app_context

from ..config import Config
from ..models import Lead, log

SNAPSHOT_DIR = Path(__file__).resolve().parents[2] / "data" / "snapshots"

# Lead columns a snapshot entry may set. Everything else in an entry is ignored.
_LEAD_FIELDS = ("asset_type", "title", "asking_price", "currency", "location", "attributes", "photo_url", "sources", "urgent")


class LeadSource(Protocol):
    asset_type: str  # one of config.ASSET_TYPES

    def fetch(self, location: str) -> list[Lead]:
        """Return fresh leads (not yet saved)."""
        ...


REGISTRY: dict[str, LeadSource] = {}  # asset_type -> plug-in; filled as plug-ins are built


def register(cls):
    """Class decorator: create one instance of the plug-in and add it to REGISTRY."""
    instance = cls()
    REGISTRY[instance.asset_type] = instance
    return cls


def get_source(asset_type: str) -> LeadSource | None:
    return REGISTRY.get(asset_type)


def setting(key: str, default=None):
    """A config value from the running app, or from .env when there is no app context."""
    if has_app_context():
        return current_app.config.get(key, default)
    return getattr(Config, key, default)


def plugin_log(asset_type: str, message: str, **data) -> None:
    """Log a plug-in step to the Event table (only inside an app context; never commits)."""
    if has_app_context():
        log(f"plugin:{asset_type}", message, **data)


def load_snapshot(asset_type: str, planted_only: bool = False) -> list[Lead]:
    """Leads from `data/snapshots/<asset_type>.json`, not saved. Missing file -> empty list."""
    path = SNAPSHOT_DIR / f"{asset_type}.json"
    if not path.exists():
        return []
    entries = json.loads(path.read_text(encoding="utf-8"))
    leads = []
    for entry in entries:
        if planted_only and not entry.get("planted"):
            continue
        fields = {k: entry[k] for k in _LEAD_FIELDS if k in entry}
        fields.setdefault("asset_type", asset_type)
        fields["asking_price"] = float(fields["asking_price"])
        fields.setdefault("sources", [{"name": "snapshot", "url": None}])
        leads.append(Lead(**fields))
    return leads


# Plug-ins register themselves on import.
from . import electronics  # noqa: E402,F401
