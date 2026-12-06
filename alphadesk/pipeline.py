"""The pipeline until WP 7A replaces it with the LangGraph workflow.

morning_scan: Scout -> Appraiser -> Portfolio manager's picks (auto-pursued at trust level >= 2, WP 5D).
              Used by the Scan now button, `flask scan` and the scheduler.
start_deal:   Portfolio manager (WP 5D) -> Closer's opening draft (WP 3C) -> trust level (WP 4D).
market_watch: fetch prices and news -> Market watcher -> suggestions (WP 3E).
"""
from .agents.appraiser import appraise, appraise_many, latest_valuation
from .agents.scout import enabled_asset_types, run_scan
from .models import Contact, Deal, Lead, Message, Suggestion, db, log

PM = "portfolio_manager"  # pipeline decisions about pursuing are logged under the Portfolio manager


def morning_scan(asset_types: list[str] | None = None) -> list[Lead]:
    """Scan, save and value new leads, then let the Portfolio manager pick (and, at trust level >= 2,
    pursue) the best ones. Returns the new leads, best first."""
    new = run_scan(asset_types if asset_types is not None else enabled_asset_types())
    appraise_many(new)
    auto_pursue()
    return new


def auto_pursue(limit: int | None = None) -> list[Deal]:
    """The Portfolio manager's picks after a scan. At trust level >= 2 (SPEC §4) it pursues the top picks
    that already have a seller (lead.contact_id; most plug-in leads don't, R6) through start_deal, so the
    opening goes out only by the trust path (trust.apply). Below level 2 the picks are only logged.
    Never raises: a failure on one lead is logged and the scan goes on. Returns the deals opened."""
    from . import trust
    from .agents import portfolio_manager as pm

    limit = pm.AUTO_PURSUE_LIMIT if limit is None else limit
    try:
        level = trust.trust_level()
        picks = pm.pick_leads(limit=5)
        targets = pm.pick_leads(limit=limit, with_contact=True) if level >= 2 else []
    except Exception as exc:  # never break the morning scan
        db.session.rollback()
        log(PM, f"Picking leads failed ({type(exc).__name__}: {exc}); nothing pursued", error=str(exc))
        db.session.commit()
        return []
    names = [f"{p.lead.title[:40]} ({p.discount_pct:.0f}% below, score {p.score:g})" for p in picks]
    if level < 2:
        if picks:
            log(PM, f"Top picks (suggestions only at trust level {level}): " + "; ".join(names),
                lead_ids=[p.lead.id for p in picks], level=level, auto_pursue=False)
            db.session.commit()
        return []

    with_seller = targets
    without = [p for p in picks if p.lead.contact_id is None]
    if not with_seller and not picks:
        return []
    log(PM, f"Trust level {level}: auto-pursuing {len(with_seller)} pick(s) with a seller"
        + (f"; {len(without)} of the top picks have no seller to contact yet (R6)" if without else ""),
        lead_ids=[p.lead.id for p in with_seller], skipped_no_contact=[p.lead.id for p in without],
        level=level, auto_pursue=True)
    db.session.commit()
    deals = []
    for p in with_seller:
        try:
            deal, _msg, note = start_deal(p.lead)
        except Exception as exc:  # fail safe: nothing more for this lead
            db.session.rollback()
            log(PM, f"Auto-pursue failed for {p.lead.title[:60]} ({type(exc).__name__}: {exc})",
                lead_id=p.lead.id, error=str(exc))
            db.session.commit()
            continue
        log(PM, f"Auto-pursue {p.lead.title[:60]}: {note}", deal_id=deal.id if deal else None,
            lead_id=p.lead.id, auto_pursue=True)
        db.session.commit()
        if deal is not None:
            deals.append(deal)
    return deals


def start_deal(lead: Lead, contact: Contact | None = None) -> tuple[Deal | None, Message | None, str]:
    """Open a deal for a lead and draft the opening message. Commits. Returns (deal, message, note).

    `contact` links the lead to a Seller Sim contact first (leads from the plug-ins have none, R6).
    If the lead already has an open deal, its existing opening message is returned instead of a new one.
    The Portfolio manager (5D) sets both prices or passes (the note says why). The trust level (WP 4D,
    `trust.apply`) decides: at levels 0–1 the draft waits for a person and 4D's Approve sends it; at level 2–3
    it may go out by itself when the limits and the rule engine allow it. If a rule asked a person to approve
    the pursuit, the draft always waits.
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
            plan = portfolio_manager.plan(lead, valuation)
        except Exception as exc:  # fail safe: an error never opens a deal
            log(PM, f"Pass on {lead.title[:60]}: planning failed ({type(exc).__name__}: {exc})",
                lead_id=lead.id, decision="pass", error=str(exc))
            plan = portfolio_manager.Plan(None, "planning failed")
        if plan.deal is None:
            db.session.commit()
            return None, None, f"The Portfolio manager decided not to pursue this lead: {plan.reason}."
        deal = plan.deal
        deal.lead_id = lead.id
        deal.contact_id = lead.contact_id
        db.session.add(deal)
        db.session.flush()
        log("pipeline", f"Deal opened for {lead.title[:60]}", deal_id=deal.id, lead_id=lead.id,
            opening_offer=deal.opening_offer, walk_away_price=deal.walk_away_price, terms_from="Portfolio manager",
            needs_approval=plan.needs_approval)
        if plan.needs_approval:
            log(PM, "A rule asks a person to approve this deal: " + "; ".join(plan.reasons), deal_id=deal.id,
                lead_id=lead.id, needs_approval=True, reasons=plan.reasons)

    lead.status = "pursued"
    message = closer.opening_message(deal)
    from . import trust  # WP 4D: the trust level decides whether the opening goes out by itself

    if portfolio_manager.needs_approval(deal):
        level = trust.trust_level()
        message.status = "draft" if level == 0 else "pending_approval"
        log(PM, "Held for a person: a rule asks for approval to pursue this deal", deal_id=deal.id,
            message_id=message.id, needs_approval=True, level=level)
        db.session.commit()
        return deal, message, "Opening message drafted; a rule asks a person to approve this deal first."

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
