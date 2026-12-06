"""The pipeline until WP 7A replaces it with the LangGraph workflow.

morning_scan: Scout -> Appraiser. Used by the Scan now button, `flask scan` and the scheduler.
start_deal:   Portfolio manager (or the Closer's default terms until 5D) -> Closer's opening draft (WP 3C).
market_watch: fetch prices and news -> Market watcher -> suggestions (WP 3E).
"""
from .agents.appraiser import appraise, appraise_many, latest_valuation
from .agents.scout import enabled_asset_types, run_scan
from .models import Contact, Deal, Lead, Message, Suggestion, db, log


def morning_scan(asset_types: list[str] | None = None) -> list[Lead]:
    """Scan, save and value new leads. Returns the new leads, best first."""
    new = run_scan(asset_types if asset_types is not None else enabled_asset_types())
    appraise_many(new)
    return new


def start_deal(lead: Lead, contact: Contact | None = None) -> tuple[Deal | None, Message | None, str]:
    """Open a deal for a lead and draft the opening message. Commits. Returns (deal, message, note).

    `contact` links the lead to a Seller Sim contact first (leads from the plug-ins have none, R6).
    If the lead already has an open deal, its existing opening message is returned instead of a new one.
    The trust level (WP 4D, `trust.apply`) decides: at levels 0–1 the draft waits for a person and 4D's Approve
    sends it; at level 2–3 it may go out by itself when the limits and the rule engine allow it.
    """
    from .agents import closer, portfolio_manager

    if contact is not None:
        lead.contact_id = contact.id
    if lead.contact_id is None:
        return None, None, "No seller to contact for this lead, so it stays a suggestion."

    deal = (Deal.query.filter_by(lead_id=lead.id, contact_id=lead.contact_id)
            .filter(Deal.stage.notin_(["walked_away", "blocked"])).order_by(Deal.id.desc()).first())
    if deal is not None:
        first = Message.query.filter_by(deal_id=deal.id, direction="out").order_by(Message.id).first()
        if first is not None:
            return deal, first, "This lead already has a deal; showing its opening message."
    else:
        valuation = latest_valuation(lead.id) or appraise(lead)
        try:
            deal = portfolio_manager.plan_deal(lead, valuation)
            source = "Portfolio manager"
        except NotImplementedError:  # until WP 5D
            opening, walk_away = closer.default_terms(lead, valuation)
            deal = Deal(lead_id=lead.id, opening_offer=opening, walk_away_price=walk_away)
            source = "Closer default terms (5D not built yet)"
        if deal is None:
            db.session.commit()
            return None, None, "The Portfolio manager decided not to pursue this lead."
        deal.lead_id = lead.id
        deal.contact_id = lead.contact_id
        db.session.add(deal)
        db.session.flush()
        log("pipeline", f"Deal opened for {lead.title[:60]}", deal_id=deal.id, lead_id=lead.id,
            opening_offer=deal.opening_offer, walk_away_price=deal.walk_away_price, terms_from=source)

    lead.status = "pursued"
    message = closer.opening_message(deal)
    from . import trust  # WP 4D: the trust level decides whether the opening goes out by itself

    decision = trust.apply(message, deal, kind="first_contact")
    db.session.commit()
    if decision.auto_send:
        return deal, message, f"Opening message sent automatically (trust level {decision.level})."
    return deal, message, "Opening message drafted."


def market_watch(ingest: bool = True) -> list[Suggestion]:
    """Fetch the latest prices and news (unless ingest=False), then apply the playbook. Returns new suggestions.
    Live news is slow (GDELT allows one request per 5 s), so pages call it with ingest=False."""
    from . import market_data
    from .agents.market_watcher import scan_markets

    if ingest:
        market_data.ingest_all()
        db.session.commit()
    return scan_markets()
