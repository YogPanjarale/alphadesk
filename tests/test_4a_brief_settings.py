"""WP 4A: the morning brief (Pursue / Watch / Dismiss, sorting by the Appraiser) and the Settings form."""
import pytest

from alphadesk import create_app, scheduler
from alphadesk.config import DEFAULT_SETTINGS
from alphadesk.models import Contact, Deal, Event, Lead, Setting, Valuation, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        for k, v in DEFAULT_SETTINGS.items():
            db.session.add(Setting(key=k, value=v))
        db.session.commit()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


def _lead(title, price=1000, urgent=False, status="new", contact_id=None, valuation=None):
    lead = Lead(asset_type="electronics", title=title, asking_price=price, currency="USD", urgent=urgent,
                status=status, contact_id=contact_id)
    db.session.add(lead)
    db.session.flush()
    if valuation is not None:
        fair, discount, confidence = valuation
        db.session.add(Valuation(lead_id=lead.id, fair_value=fair, discount_pct=discount, confidence=confidence))
    db.session.commit()
    return lead


def _order(html, *titles):
    return [html.index(t) for t in titles]


def test_lead_card_has_pursue_watch_dismiss_and_valuation(client):
    lead = _lead("MacBook Pro 14 M4 Max", urgent=True, valuation=(2000, 50, 0.8))
    html = client.get("/brief").get_data(as_text=True)
    assert "MacBook Pro 14 M4 Max" in html
    assert "🔥 Urgent" in html  # a word, not colour alone
    assert "50% below fair value" in html and "$2,000" in html and "confidence 80%" in html  # WP 11A money format
    assert f'action="/leads/{lead.id}/pursue"' in html
    assert "👁 Watch" in html and "✕ Dismiss" in html
    assert "Built in work package" not in html  # the todo() placeholder is gone


def test_confidence_zero_is_fair_value_unknown_and_sorted_after_bargains(client):
    _lead("Unknown gadget", valuation=(1000, 0, 0.0))
    _lead("Small bargain", valuation=(1100, 10, 0.6))
    _lead("Big bargain", valuation=(2000, 50, 0.7))
    _lead("Overpriced thing", valuation=(800, -25, 0.9))
    _lead("Urgent thing", urgent=True, valuation=(1000, 5, 0.5))
    html = client.get("/brief").get_data(as_text=True)
    assert "Fair value unknown" in html
    pos = _order(html, "Urgent thing", "Big bargain", "Small bargain", "Unknown gadget", "Overpriced thing")
    assert pos == sorted(pos)
    assert "25% above fair value" in html


def test_guard_flags_show_as_words(client):
    lead = _lead("iPhone 16 Pro Max, gift cards only")
    lead.attributes = {"guard_flags": ["scam"]}
    db.session.commit()
    assert "⚠ scam" in client.get("/brief").get_data(as_text=True)


def test_watch_dismiss_restore(client, app):
    lead = _lead("Land Cruiser GXR 2022")
    r = client.post(f"/leads/{lead.id}/status", data={"status": "watching"})
    assert r.status_code == 302
    assert db.session.get(Lead, lead.id).status == "watching"
    html = client.get("/brief").get_data(as_text=True)
    assert "👁 Watching" in html and "Stop watching" in html

    client.post(f"/leads/{lead.id}/status", data={"status": "dismissed"})
    assert db.session.get(Lead, lead.id).status == "dismissed"
    html = client.get("/brief").get_data(as_text=True)
    assert "Dismissed (1)" in html and "↺ Restore" in html

    client.post(f"/leads/{lead.id}/status", data={"status": "new"})
    assert db.session.get(Lead, lead.id).status == "new"
    assert Event.query.filter_by(agent="human").count() == 3


def test_status_route_rejects_bad_values_and_keeps_pursued(client):
    lead = _lead("JVC 1-bed")
    assert client.post(f"/leads/{lead.id}/status", data={"status": "pursued"}).status_code == 400
    assert client.post(f"/leads/{lead.id}/status", data={"status": "bogus"}).status_code == 400
    assert client.post("/leads/9999/status", data={"status": "watching"}).status_code == 404
    lead.status = "pursued"
    db.session.commit()
    client.post(f"/leads/{lead.id}/status", data={"status": "dismissed"})
    assert db.session.get(Lead, lead.id).status == "pursued"


def test_pursue_button_opens_a_deal(client):
    c = Contact(name="Ahmed", persona="eager", address="ahmed@example.com")
    db.session.add(c)
    db.session.commit()
    lead = _lead("MacBook Pro 14", contact_id=c.id, valuation=(2000, 50, 0.8))
    r = client.post(f"/leads/{lead.id}/pursue")
    assert r.status_code == 302
    assert Deal.query.filter_by(lead_id=lead.id).count() == 1
    assert db.session.get(Lead, lead.id).status == "pursued"
    html = client.get("/brief").get_data(as_text=True)
    assert "✉ Pursued" in html and "Open deal" in html


def test_settings_page_explains_trust_levels(client):
    html = client.get("/settings").get_data(as_text=True)
    for name in ("Suggest", "Approve each", "Auto first contact", "Autonomous"):
        assert name in html
    assert 'value="07:00"' in html and 'value="Dubai"' in html
    assert "Fund policy" in html and "AED 2,000,000" in html


def test_save_settings_stores_values_and_reschedules(client, monkeypatch):
    calls = []
    monkeypatch.setattr(scheduler, "reschedule_scan", lambda text: calls.append(text) or True)
    r = client.post("/settings", data={"asset_types": ["car", "property"], "location": "  Abu  Dhabi ",
                                       "scan_time": "06:30", "trust_level": "2"})
    assert r.status_code == 302
    assert db.session.get(Setting, "asset_types").value == ["property", "car"]
    assert db.session.get(Setting, "location").value == "Abu Dhabi"
    assert db.session.get(Setting, "scan_schedule").value == "daily 06:30"
    assert db.session.get(Setting, "trust_level").value == 2
    assert calls == ["daily 06:30"]
    assert Event.query.filter_by(agent="human").count() == 1
    # same values again: nothing changes, no reschedule
    client.post("/settings", data={"asset_types": ["car", "property"], "location": "Abu Dhabi",
                                   "scan_time": "06:30", "trust_level": "2"})
    assert calls == ["daily 06:30"]
    from alphadesk.agents.scout import enabled_asset_types
    assert enabled_asset_types() == ["property", "car"]


@pytest.mark.parametrize("data", [
    {"asset_types": ["car"], "location": "Dubai", "scan_time": "07:00", "trust_level": "4"},
    {"asset_types": ["car"], "location": "", "scan_time": "07:00", "trust_level": "1"},
    {"asset_types": ["car"], "location": "Dubai", "scan_time": "25:00", "trust_level": "1"},
    {"asset_types": ["yachts"], "location": "Dubai", "scan_time": "07:00", "trust_level": "1"},
])
def test_save_settings_rejects_bad_input(client, data):
    r = client.post("/settings", data=data)
    assert r.status_code == 400
    assert "Not saved" in r.get_data(as_text=True)
    assert db.session.get(Setting, "trust_level").value == 1
    assert db.session.get(Setting, "asset_types").value == DEFAULT_SETTINGS["asset_types"]
