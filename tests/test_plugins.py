"""WP 2A: the lead plug-in interface and the electronics plug-in."""
import statistics
import urllib.request

import pytest

from alphadesk import create_app
from alphadesk.models import Event, Lead, db
from alphadesk.plugins import REGISTRY, electronics, get_source, load_snapshot

MACBOOK = "MacBook Pro 14 M4 Max"


def make_app(**config):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", **config})
    with app.app_context():
        db.create_all()
    return app


@pytest.fixture
def mock_app():
    return make_app(MOCK=True)


@pytest.fixture
def live_app():
    return make_app(MOCK=False, EBAY_CLIENT_ID="test-id", EBAY_CLIENT_SECRET="test-secret")


def fake_ebay(items_by_query):
    """A stand-in for electronics._http that answers the token call and the search calls."""
    calls = []

    def _http(url, *, headers, data=None):
        calls.append(url)
        if "oauth2/token" in url:
            return {"access_token": "tok", "expires_in": 7200}
        assert headers["Authorization"] == "Bearer tok"
        query = next((q for q in items_by_query if f"q={q.replace(' ', '+')}" in url), None)
        return {"itemSummaries": items_by_query.get(query, [])}

    _http.calls = calls
    return _http


def test_electronics_is_registered():
    assert "electronics" in REGISTRY
    assert get_source("electronics").asset_type == "electronics"


def test_mock_mode_returns_snapshot_with_planted_macbook(mock_app, monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("mock mode must not use the network"))
    with mock_app.app_context():
        leads = get_source("electronics").fetch("Dubai")
        assert any(e.agent == "plugin:electronics" for e in db.session.new if isinstance(e, Event))  # step logged
        assert leads and all(isinstance(lead, Lead) for lead in leads)
        assert all(lead.asset_type == "electronics" and lead.currency == "USD" for lead in leads)

        planted = [lead for lead in leads if lead.attributes["model"] == MACBOOK and lead.asking_price == 1000]
        assert len(planted) == 1

        # Comparables put fair value near $2,000, so the Appraiser (WP 3B) can find "about 50% below".
        comps = [lead.asking_price for lead in leads if lead.attributes["model"] == MACBOOK and lead.asking_price != 1000]
        assert len(comps) >= 4
        assert 1900 <= statistics.median(comps) <= 2100

        assert Lead.query.count() == 0  # fetch() returns fresh leads, it does not save them


def test_snapshot_marker_is_not_a_lead_field():
    planted = load_snapshot("electronics", planted_only=True)
    assert {lead.attributes["model"] for lead in planted} >= {MACBOOK}
    assert all("planted" not in lead.attributes for lead in planted)


def test_missing_snapshot_is_empty():
    assert load_snapshot("no-such-type") == []


def test_live_mode_maps_ebay_items_and_keeps_planted(live_app, monkeypatch):
    item = {
        "itemId": "v1|123|0",
        "title": "Apple MacBook Pro 14 M4 Max 36GB 1TB",
        "price": {"value": "1985.00", "currency": "USD"},
        "condition": "Used",
        "itemWebUrl": "https://www.ebay.com/itm/123",
        "image": {"imageUrl": "https://i.ebayimg.com/123.jpg"},
        "itemLocation": {"city": "Austin", "stateOrProvince": "Texas", "country": "US"},
        "categories": [{"categoryName": "Apple Laptops"}],
        "seller": {"feedbackPercentage": "99.8"},
    }
    no_price = {"itemId": "v1|999|0", "title": "Broken listing"}
    fake = fake_ebay({"macbook pro 14": [item, item, no_price]})  # duplicate + unusable item
    monkeypatch.setattr(electronics, "_http", fake)

    with live_app.app_context():
        leads = get_source("electronics").fetch("Dubai")

    live = [lead for lead in leads if lead.sources[0]["name"] == "eBay"]
    assert len(live) == 1
    lead = live[0]
    assert lead.asking_price == 1985.0 and lead.currency == "USD"
    assert lead.location == "Austin, Texas, US"
    assert lead.sources == [{"name": "eBay", "url": "https://www.ebay.com/itm/123"}]
    assert lead.attributes["ebay_item_id"] == "v1|123|0"
    assert any(lead.asking_price == 1000 for lead in leads)  # the planted MacBook is still there
    assert sum("oauth2/token" in url for url in fake.calls) == 1  # one token for the whole scan
    assert sum("item_summary/search" in url for url in fake.calls) == len(electronics.SEARCH_QUERIES)


def test_live_failure_falls_back_to_snapshot(live_app, monkeypatch):
    def broken(url, *, headers, data=None):
        raise OSError("network down")

    monkeypatch.setattr(electronics, "_http", broken)
    with live_app.app_context():
        leads = get_source("electronics").fetch("Dubai")
        events = [e for e in db.session.new if isinstance(e, Event)]

    assert len(leads) == len(load_snapshot("electronics"))
    assert any("network down" in e.data.get("error", "") for e in events)


def test_no_keys_uses_snapshot_even_when_not_mock(monkeypatch):
    app = make_app(MOCK=False, EBAY_CLIENT_ID="", EBAY_CLIENT_SECRET="")
    monkeypatch.setattr(electronics, "_http", lambda *a, **k: pytest.fail("no keys: must not call eBay"))
    with app.app_context():
        assert len(get_source("electronics").fetch("Dubai")) == len(load_snapshot("electronics"))
