"""The demo scenario (WP 7B): `flask --app alphadesk seed-demo` resets everything to the start of the demo.

    reset(scan=False) -> dict      wipe every table, then load the demo start (below); commits
    link_sellers(leads) -> int     give scanned leads their demo seller (used by the scan, R6)
    scenario() -> dict             data/demo.json

The demo start (SPEC §10, scene 0:00):
  - Settings: the defaults from config.py plus the scenario's (trust level 1, Dubai, the 30 s demo clock).
  - The starting rulebook (5B) and playbook (3E), exactly as `flask init-db` makes them.
  - The 6 Seller Sim contacts, one per persona, each with a secret lowest price, and a "seller_links" setting
    that says which snapshot listing each one sells. No leads yet: "Scan now" (scene 0:30) finds them, and the
    scan links each planted listing to its seller.
  - Market prices and headlines from the snapshot, including the planted fake news, the injected headline and
    the crude oil spike (R3). Always the snapshot, even with live keys, so every rehearsal starts the same.
    No suggestions yet: "Check markets now" makes them (scene 3:30).
  - An empty vector DB (6E): its ids point at rows that no longer exist after a reset.
  - With scan=True (`seed-demo --scan`) it also runs the morning scan, to rehearse the scenes after 0:30.

Nothing outside the app's own database and vector store is touched. Row ids start again from 1.
"""
import json
from pathlib import Path

from .config import DEFAULT_SETTINGS
from .models import (Contact, Criterion, Deal, Event, Lead, Message, Rule, Setting, Suggestion, Valuation, db,
                     log)

AGENT = "demo"
SCENARIO_FILE = Path(__file__).resolve().parents[1] / "data" / "demo.json"
LINKS_KEY = "seller_links"  # Setting: [{"asset_type", "title", "contact_id"}]
SELLER_FIELDS = ("name", "persona", "channel", "address", "secret_min_price")


def scenario() -> dict:
    return json.loads(SCENARIO_FILE.read_text(encoding="utf-8"))


def _tables():
    """Every table, children before parents (SQLite doesn't enforce the foreign keys, other databases do)."""
    from .market_data import NewsItem, PricePoint

    return [Message, Valuation, Event, Suggestion, Deal, Lead, Contact, Rule, Criterion, PricePoint, NewsItem,
            Setting]


def _clear_vectors() -> str:
    from . import vectors

    try:
        store = vectors.get_store()
        if store is None:
            return "off"
        for name in vectors.COLLECTIONS:
            store.drop(name)
        vectors.reset_store()
        return "cleared"
    except Exception as exc:  # the demo must still reset; the next sync rebuilds what it needs
        return f"not cleared ({type(exc).__name__})"


def reset(scan: bool = False) -> dict:
    """Wipe and load the demo start. Returns a summary for the CLI and the Settings page.
    WP 7E: holds the pipeline's locks, so a scheduler job can't run halfway through a reset (R49)."""
    from . import pipeline

    with pipeline.SCAN_LOCK, pipeline.NEGOTIATION_LOCK, pipeline.MARKETS_LOCK:
        return _reset(scan)


def _reset(scan: bool) -> dict:
    from . import market_data
    from .agents.market_watcher import seed_playbook
    from .rules import seed_rulebook

    data = scenario()
    db.create_all()  # an old database may miss newer tables
    for model in _tables():
        db.session.query(model).delete()
    db.session.commit()
    vectors_state = _clear_vectors()

    settings = {**DEFAULT_SETTINGS, **data.get("settings", {})}
    for key, value in settings.items():
        db.session.add(Setting(key=key, value=value))
    db.session.flush()
    seed_rulebook()
    seed_playbook()

    links, names = [], []
    for s in data["sellers"]:
        contact = Contact(**{k: s[k] for k in SELLER_FIELDS if k in s}, human_takeover=False)
        db.session.add(contact)
        db.session.flush()
        links.append({"asset_type": s["listing"]["asset_type"], "title": s["listing"]["title"], "contact_id": contact.id})
        names.append(f"{contact.name} ({contact.persona})")
    db.session.add(Setting(key=LINKS_KEY, value=links))
    db.session.commit()

    watchlist = settings["watchlist"]
    prices = market_data._load_snapshot_prices(watchlist, "demo start")
    news = market_data._load_snapshot_news(watchlist, "demo start")
    log(AGENT, f"Demo reset: {len(names)} sellers, {prices} prices, {news} headlines; vector DB {vectors_state}",
        sellers=names, prices=prices, news=news, vectors=vectors_state)
    db.session.commit()

    summary = {"sellers": names, "prices": prices, "news": news, "rules": Rule.query.count(),
               "criteria": Criterion.query.count(), "vectors": vectors_state, "leads": 0, "linked": 0}
    if scan:
        from .pipeline import morning_scan

        new = morning_scan()
        summary["leads"] = len(new)
        summary["linked"] = Lead.query.filter(Lead.contact_id.isnot(None)).count()
    return summary


def link_sellers(leads: list[Lead]) -> int:
    """Give each lead that a demo seller sells (same asset type and title) that seller. Doesn't commit.
    Returns how many leads were linked. Does nothing outside a seeded demo (no seller_links setting)."""
    row = db.session.get(Setting, LINKS_KEY)
    if row is None or not row.value:
        return 0
    wanted = {(link["asset_type"], link["title"]): link["contact_id"] for link in row.value}
    linked = 0
    for lead in leads:
        contact_id = wanted.get((lead.asset_type, lead.title))
        if contact_id is None or lead.contact_id is not None or db.session.get(Contact, contact_id) is None:
            continue
        lead.contact_id = contact_id
        linked += 1
        log(AGENT, f"Demo seller linked: {lead.title[:60]}", lead_id=lead.id, contact_id=contact_id)
    return linked
