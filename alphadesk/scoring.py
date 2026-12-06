"""The negotiation score (WP 7E, SPEC §10 scene 1:30; reused by 10B): how much of the possible discount the
fund captured on an agreed deal.

    possible discount = asking price - the seller's secret lowest price  (the most any buyer could save)
    captured          = asking price - the agreed price
    score             = captured / possible, as a % (0-100)

MacBook demo: asking $1,000, secret lowest $800, agreed $850 -> 150 / 200 = 75%.

This reads `Contact.secret_min_price`, so it is evaluation / Seller Sim code: buyer agents and the fund's
pages never import it (AGENTS.md rule 9). It is shown in the Seller Sim (which already shows the secret)
and used by the evaluation (10B). All arithmetic in Python.
"""
from .models import Contact, Deal, Lead, db


def discount_captured(asking: float | None, secret: float | None, agreed: float | None) -> float | None:
    """% of the possible discount captured, 0-100, rounded to 1 decimal. None when it can't be scored."""
    if asking is None or secret is None or agreed is None:
        return None
    possible = asking - secret
    if possible <= 0:
        return None  # the seller wouldn't move at all: nothing to capture
    return round(min(max((asking - agreed) / possible * 100, 0.0), 100.0), 1)


def deal_score(deal: Deal | None) -> dict | None:
    """The score of an agreed deal, with the numbers behind it, or None (not agreed, or no secret price)."""
    if deal is None or deal.stage != "agreed" or deal.agreed_price is None:
        return None
    lead = db.session.get(Lead, deal.lead_id)
    contact = db.session.get(Contact, deal.contact_id or (lead.contact_id if lead else None) or 0)
    if lead is None or contact is None:
        return None
    pct = discount_captured(lead.asking_price, contact.secret_min_price, deal.agreed_price)
    if pct is None:
        return None
    return {"pct": pct, "asking": lead.asking_price, "secret": contact.secret_min_price,
            "agreed": deal.agreed_price, "currency": lead.currency or "USD",
            "saved": round(lead.asking_price - deal.agreed_price, 2),
            "possible": round(lead.asking_price - contact.secret_min_price, 2), "deal_id": deal.id}
