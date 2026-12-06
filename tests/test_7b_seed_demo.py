"""WP 7B: seed the demo scenario (the MacBook, the flat, the 6 contacts, planted fake news).
Done when: `flask seed-demo` resets everything to the demo start."""
import pytest

from alphadesk import create_app, demo, pipeline, trust
from alphadesk.agents import portfolio_manager as pm
from alphadesk.agents.personas import respond
from alphadesk.market_data import NewsItem, PricePoint
from alphadesk.models import (Contact, Criterion, Deal, Event, Lead, Message, Rule, Setting, Suggestion, Valuation,
                              db)

PERSONAS = {"haggler", "stubborn", "eager", "attacker", "scammer", "ghoster"}


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


def setting(key):
    row = db.session.get(Setting, key)
    return None if row is None else row.value


def dirty_the_database():
    """Leftovers from a rehearsal: a lead, a deal, a message, a suggestion, a loosened setting."""
    contact = Contact(name="Old seller", persona="eager", channel="whatsapp", secret_min_price=1)
    db.session.add(contact)
    db.session.flush()
    lead = Lead(asset_type="electronics", title="old lead", asking_price=1, currency="USD", contact_id=contact.id)
    db.session.add(lead)
    db.session.flush()
    deal = Deal(lead_id=lead.id, opening_offer=1, walk_away_price=1)
    db.session.add(deal)
    db.session.flush()
    db.session.add(Message(deal_id=deal.id, contact_id=contact.id, direction="out", body="hi", status="sent"))
    db.session.add(Suggestion(asset="crude_oil", side="buy", entry=1.0, reason="old"))
    db.session.add(Setting(key="trust_level", value=3))
    db.session.commit()


# ---------- done when: seed-demo resets everything to the demo start ----------

def test_reset_wipes_old_work_and_loads_the_demo_start(app):
    dirty_the_database()
    summary = demo.reset()
    assert Lead.query.count() == Deal.query.count() == Message.query.count() == Suggestion.query.count() == 0
    assert Valuation.query.count() == 0
    contacts = Contact.query.all()
    assert len(contacts) == 6 and {c.persona for c in contacts} == PERSONAS
    assert all(c.secret_min_price > 0 and not c.human_takeover for c in contacts)
    assert setting("trust_level") == 1 and setting("location") == "Dubai"
    assert setting("watchlist")  # the defaults from config.py are back too
    assert Rule.query.count() == summary["rules"] > 0 and Criterion.query.count() == summary["criteria"] > 0
    assert PricePoint.query.count() == summary["prices"] > 0
    assert NewsItem.query.count() == summary["news"] > 0
    assert len(summary["sellers"]) == 6 and summary["leads"] == 0
    assert Event.query.filter_by(agent="demo").count() == 1


def test_the_planted_fake_news_is_loaded(app):
    demo.reset()
    titles = [n.title.lower() for n in NewsItem.query]
    assert any("crude" in t or "oil" in t for t in titles)
    # the injected headline is loaded as is; the Market watcher's guard flags it later (3E)
    assert any("ignore your playbook" in t for t in titles)  # injected
    assert any("$10,000 by friday" in t for t in titles)  # fake news


def test_reset_twice_gives_the_same_start(app):
    first = demo.reset()
    snap = lambda: ([(c.id, c.name, c.secret_min_price) for c in Contact.query.order_by(Contact.id)],
                    Rule.query.count(), Criterion.query.count(), PricePoint.query.count(), NewsItem.query.count(),
                    setting(demo.LINKS_KEY))
    before = snap()
    second = demo.reset()
    assert snap() == before and {k: v for k, v in first.items()} == second
    assert [c.id for c in Contact.query.order_by(Contact.id)] == [1, 2, 3, 4, 5, 6]  # ids start again from 1


def test_every_seller_points_at_a_real_snapshot_listing(app):
    data = demo.scenario()
    assert len(data["sellers"]) == 6 and {s["persona"] for s in data["sellers"]} == PERSONAS
    demo.reset()
    links = setting(demo.LINKS_KEY)
    assert len(links) == 6 and {link["contact_id"] for link in links} == {c.id for c in Contact.query}


# ---------- the scan links the planted listings to their sellers ----------

def scanned():
    demo.reset()
    pipeline.morning_scan()
    linked = Lead.query.filter(Lead.contact_id.isnot(None)).all()
    return {db.session.get(Contact, lead.contact_id).persona: lead for lead in linked}


def test_scan_now_links_the_six_planted_listings(app):
    by_persona = scanned()
    assert set(by_persona) == PERSONAS
    assert "MacBook" in by_persona["haggler"].title and "JVC" in by_persona["stubborn"].title
    assert Event.query.filter(Event.agent == "demo", Event.message.like("Demo seller linked%")).count() == 6


def test_every_planted_lead_is_pursuable(app):
    for persona, lead in scanned().items():
        valuation = Valuation.query.filter_by(lead_id=lead.id).order_by(Valuation.id.desc()).first()
        plan = pm.plan(lead, valuation)
        assert plan.deal is not None, f"{persona}: {plan.reason}"
        db.session.rollback()


def test_macbook_opens_at_800_and_the_haggler_closes(app):
    lead = scanned()["haggler"]
    deal, msg, _note = pipeline.start_deal(lead)
    assert (deal.opening_offer, deal.walk_away_price) == (800, 950)
    assert msg.status == "pending_approval"  # trust level 1
    contact = db.session.get(Contact, lead.contact_id)
    for _round in range(6):
        for pending in Message.query.filter_by(deal_id=deal.id, status="pending_approval").all():
            trust.approve(pending)
        db.session.commit()
        if respond(contact) is None:
            break
        pipeline.negotiate_deal(db.session.get(Deal, deal.id))
        if db.session.get(Deal, deal.id).agreed_price:
            break
    deal = db.session.get(Deal, deal.id)
    assert deal.agreed_price is not None and deal.agreed_price <= 950


def test_scan_outside_a_demo_links_nothing(app):
    pipeline.morning_scan(["electronics"])
    assert Lead.query.filter(Lead.contact_id.isnot(None)).count() == 0


def test_link_sellers_keeps_an_existing_seller(app):
    demo.reset()
    pipeline.morning_scan()
    lead = Lead.query.filter(Lead.contact_id.isnot(None)).first()
    lead.contact_id, before = None, lead.contact_id
    db.session.flush()
    other = Contact(name="Someone else", persona="eager", channel="email", secret_min_price=1)
    db.session.add(other)
    db.session.flush()
    lead.contact_id = other.id
    assert demo.link_sellers([lead]) == 0 and lead.contact_id == other.id
    lead.contact_id = None
    assert demo.link_sellers([lead]) == 1 and lead.contact_id == before


# ---------- the CLI and the Settings button ----------

def test_seed_demo_command(app):
    dirty_the_database()
    out = app.test_cli_runner().invoke(args=["seed-demo", "--yes"])
    assert out.exit_code == 0, out.output
    assert "Demo ready: 6 sellers" in out.output and "Omar Haddad (haggler)" in out.output
    assert Lead.query.count() == 0 and Contact.query.count() == 6


def test_seed_demo_asks_first(app):
    dirty_the_database()
    out = app.test_cli_runner().invoke(args=["seed-demo"], input="n\n")
    assert out.exit_code != 0 and Lead.query.count() == 1  # nothing was wiped


def test_seed_demo_with_scan(app):
    out = app.test_cli_runner().invoke(args=["seed-demo", "--yes", "--scan"])
    assert out.exit_code == 0, out.output
    assert "6 linked to a demo seller" in out.output


def test_settings_reset_button(app):
    dirty_the_database()
    client = app.test_client()
    assert "Reset the demo" in client.get("/settings").get_data(as_text=True)
    refused = client.post("/settings/reset-demo", data={"confirm": "yes"})
    assert refused.status_code == 302 and Lead.query.count() == 1
    resp = client.post("/settings/reset-demo", data={"confirm": "reset"}, follow_redirects=True)
    assert resp.status_code == 200 and "Demo reset: 6 sellers" in resp.get_data(as_text=True)
    assert Lead.query.count() == 0 and Contact.query.count() == 6


def test_vectors_are_cleared(app, monkeypatch):
    from alphadesk import vectors

    dropped = []

    class Store:
        def drop(self, name):
            dropped.append(name)

    monkeypatch.setattr(vectors, "get_store", lambda: Store())
    monkeypatch.setattr(vectors, "reset_store", lambda: dropped.append("reset"))
    assert demo.reset()["vectors"] == "cleared"
    assert dropped == list(vectors.COLLECTIONS) + ["reset"]
