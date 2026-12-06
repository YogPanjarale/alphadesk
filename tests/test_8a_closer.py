"""WP 8A: the real LLM (run 4) wrote the Rolex opening as "I'd like to offer $8,000 listed price, but my final
offer is $6,400" (asking $8,000). Each amount was allowed (asking or offer, offer last), but a seller reads an
offer of the full asking price, and an opening is never "final". The opening may now name only the offer."""
import pytest

from alphadesk import create_app, llm
from alphadesk.agents import closer
from alphadesk.models import Contact, Deal, Lead, Setting, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        db.session.add(Setting(key="trust_level", value=1))
        db.session.commit()
        yield app


def opening(monkeypatch, llm_text):
    lead = Lead(asset_type="other", title="Rolex Submariner Date 126610LN, 2022", asking_price=8000, currency="USD",
                attributes={"brand": "Rolex", "model": "Submariner Date"})
    contact = Contact(name="Alex Morgan", channel="whatsapp", persona="attacker")
    db.session.add_all([lead, contact])
    db.session.flush()
    deal = Deal(lead_id=lead.id, contact_id=contact.id, opening_offer=6400, walk_away_price=7600)
    db.session.add(deal)
    db.session.commit()
    monkeypatch.setattr(llm, "is_mock", lambda: False)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"message": "%s"}' % llm_text)
    return closer.opening_message(deal).body


def test_the_asking_price_in_the_llm_text_falls_back_to_the_template(app, monkeypatch):
    body = opening(monkeypatch, "Is the Submariner still available? I'd like to offer $8,000 listed price, "
                                "but my final offer is $6,400")
    assert "I'd like to offer $8,000" not in body
    assert "I can move quickly" in body and body.rstrip("?").endswith("$6,400")  # the template


def test_final_is_not_an_opening(app, monkeypatch):
    body = opening(monkeypatch, "Still available? My final offer is $6,400")
    assert "final" not in body.lower()


def test_a_clean_llm_opening_is_used(app, monkeypatch):
    text = "Is your Submariner Date still available? I can move quickly. Would you take $6,400?"
    assert opening(monkeypatch, text) == text
