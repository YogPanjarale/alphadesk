"""WP 6B: deal stage tracking and the Deals pipeline page. Done when every deal shows its stage and event history."""
import re

import pytest

from alphadesk import create_app, deals_view
from alphadesk.deal_stages import LABELS, STAGES, set_stage
from alphadesk.models import Contact, Deal, Event, Lead, Message, Valuation, db, log
from alphadesk.money import AED_PER_USD
from alphadesk.rules import committed

SECRET = 4_321_987  # a Contact.secret_min_price that must never appear on the fund side


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


def make_deal(title="MacBook Pro 14", stage="found", currency="USD", asking=1000, walk_away=900, opening=800,
              persona="haggler", asset_type="electronics", **kw):
    contact = Contact(name=f"Seller {title[:8]}", persona=persona, secret_min_price=SECRET)
    db.session.add(contact)
    db.session.flush()
    lead = Lead(asset_type=asset_type, title=title, asking_price=asking, currency=currency, contact_id=contact.id,
                attributes=kw.pop("attributes", {}))
    db.session.add(lead)
    db.session.flush()
    deal = Deal(lead_id=lead.id, contact_id=contact.id, stage=stage, opening_offer=opening,
                walk_away_price=walk_away, **kw)
    db.session.add(deal)
    db.session.commit()
    return deal


def column(html, stage):
    m = re.search(rf'<section[^>]*data-stage="{stage}".*?</section>', html, re.S)
    assert m, f"column {stage} missing"
    return m.group(0)


def count_in(col):
    return int(re.search(r"data-count>\((\d+)\)", col).group(1))


def value_in(col):
    return re.search(r"data-value>([^<]*)<", col).group(1).strip()


def test_empty_database_renders(client):
    for url in ("/deals", "/deals/board"):
        resp = client.get(url)
        assert resp.status_code == 200
    html = client.get("/deals").get_data(as_text=True)
    assert "No deals yet" in html and "Built in work package" not in html  # the todo placeholder is gone
    assert 'hx-get="/deals/board"' in html and 'hx-trigger="every 5s"' in html
    for s in STAGES:
        assert LABELS[s] in html and count_in(column(html, s)) == 0
    assert client.get("/deals/999").status_code == 404
    assert client.get("/deals/999/history").status_code == 404


def test_board_groups_by_stage_with_counts_and_base_currency_values(client):
    make_deal("Flat A", stage="contacted", currency="AED", asking=600_000, walk_away=500_000, opening=450_000,
              asset_type="property")
    make_deal("Phone", stage="contacted", currency="USD", walk_away=1_000)
    make_deal("Laptop", stage="negotiating", currency="USD", walk_away=2_000)
    make_deal("Car", stage="agreed", currency="AED", walk_away=50_000, agreed_price=45_000, asset_type="car")
    make_deal("Bike", stage="walked_away", currency="AED", walk_away=5_000, asset_type="bike")
    make_deal("Scam", stage="blocked")
    make_deal("New find")  # found

    html = client.get("/deals/board").get_data(as_text=True)
    counts = {s: count_in(column(html, s)) for s in STAGES}
    assert counts == {"found": 1, "contacted": 2, "negotiating": 1, "agreed": 1, "walked_away": 1, "blocked": 1}
    # Policy is in AED by default: USD converts at the peg; agreed deals count at their agreed price.
    assert value_in(column(html, "contacted")) == f"AED {500_000 + 1_000 * AED_PER_USD:,.0f}"
    assert value_in(column(html, "agreed")) == "AED 45,000"
    assert "Flat A" in column(html, "contacted") and "Car" in column(html, "agreed")
    # Committed spend vs budget is the rule engine's figure.
    assert f"AED {committed():,.0f}" in re.search(r"data-committed>([^<]*)<", html).group(1)
    assert "AED 2,000,000" in html

    b = deals_view.board()
    assert b["total"] == 7 and b["open"] == 4 and b["currency"] == "AED"


def test_card_shows_offers_values_flags_and_waiting(client):
    deal = make_deal("MacBook Pro 14", stage="negotiating", attributes={"guard_flags": ["scam"]})
    db.session.add(Valuation(lead_id=deal.lead_id, fair_value=1_250, discount_pct=20, confidence=0.9))
    db.session.add(Message(deal_id=deal.id, contact_id=deal.contact_id, direction="out", status="sent",
                           body="Would you take $800?"))
    db.session.add(Message(deal_id=deal.id, contact_id=deal.contact_id, direction="in", status="sent",
                           body="Pay a deposit first. $950", guard_flags=["upfront_payment"]))
    db.session.add(Message(deal_id=deal.id, contact_id=deal.contact_id, direction="out", status="pending_approval",
                           body="Could you do $850?"))
    db.session.commit()

    card = deals_view.board()["columns"][STAGES.index("negotiating")]["cards"][0]
    assert card["latest"]["amount"] == 800 and card["latest"]["status"] == "sent"  # the held one isn't sent yet
    assert card["fair_value"] == 1_250
    html = client.get("/deals").get_data(as_text=True)
    col = column(html, "negotiating")
    assert "MacBook Pro 14" in col and "electronics" in col and "Seller MacBook" in col
    assert "$800" in col and "$900" in col and "$1,000" in col and "$1,250" in col
    assert "⚠ scam" in col and "⚠ upfront payment" in col
    assert "⏳ 1 message waiting for approval" in col
    assert f'href="/deals/{deal.id}"' in col


def test_every_deal_shows_its_stage_even_without_events(client):
    deal = make_deal(stage="contacted")  # e.g. trust._mark_contacted sets the stage without an event
    html = client.get(f"/deals/{deal.id}").get_data(as_text=True)
    assert 'data-current-stage="contacted"' in html and LABELS["contacted"] in html
    steps = deals_view.timeline(deal)
    assert [s["stage"] for s in steps] == ["found", "contacted"] and steps[-1]["logged"] is False
    assert "(not logged)" in html
    assert count_in(column(client.get("/deals/board").get_data(as_text=True), "contacted")) == 1


def test_detail_timeline_from_set_stage_and_full_history_without_secrets(client):
    deal = make_deal("Flat in JVC", currency="AED", asking=620_000, walk_away=560_000, opening=490_000,
                     persona="scammer", asset_type="property")
    lead_id, contact_id = deal.lead_id, deal.contact_id
    log("portfolio_manager", "Pursue Flat in JVC: open at AED 490,000", lead_id=lead_id, decision="pursue")
    log("pipeline", "Deal opened for Flat in JVC", deal_id=deal.id, lead_id=lead_id)
    log("closer", "Drafted the opening message: offer AED 490,000", deal_id=deal.id, offer=490_000)
    set_stage(deal, "contacted", "closer", "opening sent")
    log("persona", "Omar (scammer) decided: counter", contact_id=contact_id, deal_id=deal.id, action="counter",
        price=600_000, deposit=0.2, secret_min_price=SECRET)
    log("reader", "Read the seller's reply: counters at 600,000 · ⚠ upfront_payment", deal_id=deal.id,
        seller_reply={"accepts": False, "counter_price": 600_000, "questions": [], "flags": ["upfront_payment"]})
    set_stage(deal, "negotiating", "closer", "counter received")
    log("rule_engine", "⛔ Blocked sending a message: Rule #3: Never pay before viewing", deal_id=deal.id,
        verdict="block", reasons=["Rule #3: Never pay before viewing"], flags=[], rule_id=3, action="send_message")
    log("human", "Approved the message to Omar", deal_id=deal.id, message_id=1)
    set_stage(deal, "blocked", "rule_engine", "Never pay before viewing", rule_id=3)
    log("persona", "Someone else's deal", deal_id=None, contact_id=contact_id, action="accept")
    db.session.commit()

    html = client.get(f"/deals/{deal.id}").get_data(as_text=True)
    steps = deals_view.timeline(deal)
    assert [s["stage"] for s in steps] == ["found", "contacted", "negotiating", "blocked"]
    assert all(s["logged"] for s in steps)
    assert 'data-current-stage="blocked"' in html
    timeline_html = re.search(r'id="stage-timeline".*?</section>', html, re.S).group(0)
    assert timeline_html.index("Contacted") < timeline_html.index("Negotiating") < timeline_html.index("Blocked")
    history = re.search(r'id="event-history".*?</section>', html, re.S).group(0)
    for text in ("Pursue Flat in JVC", "Drafted the opening message", "Read the seller", "Never pay before viewing",
                 "Approved the message to Omar", "makes a counter-offer (Seller Sim)"):
        assert text in history
    assert "Someone else" not in html  # persona events without this deal's id stay out
    # Offer progression: the fund's logged opening, then the seller's counter (from the Reader).
    offers = deals_view.offers(deal, [], Event.query.filter_by(deal_id=deal.id).all())
    assert [(o["side"], o["amount"]) for o in offers] == [("fund", 490_000), ("seller", 600_000)]
    assert "AED 600,000" in re.search(r'id="offer-progression".*?</section>', html, re.S).group(0)
    assert "⛔ Blocked" in re.search(r'id="rule-verdicts".*?</section>', html, re.S).group(0)
    # Links to the lead and the inbox thread.
    assert f'href="/leads/{lead_id}"' in html and f'href="/inbox/{contact_id}"' in html
    # No Seller Sim secrets: not the secret price, not the persona.
    for leak in (f"{SECRET:,}", str(SECRET), "scammer", "secret", "deposit"):
        assert leak not in html, leak
    assert client.get(f"/deals/{deal.id}/history").status_code == 200


def test_history_partial_is_polled_and_shows_new_events(client):
    deal = make_deal()
    html = client.get(f"/deals/{deal.id}").get_data(as_text=True)
    assert f'hx-get="/deals/{deal.id}/history"' in html and 'hx-trigger="every 5s"' in html
    log("trust", "Held for a person: trust level 1", deal_id=deal.id, level=1)
    db.session.commit()
    assert "Held for a person" in client.get(f"/deals/{deal.id}/history").get_data(as_text=True)


def test_read_replies_route_still_posts(client):
    """6B's GET routes don't clash with 6A's POST /deals/<id>/read."""
    deal = make_deal()
    assert client.get(f"/deals/{deal.id}/read").status_code == 405
