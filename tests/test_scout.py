"""WP 3A: the Scout, the Scan now button and the morning schedule."""
import pytest

from alphadesk import create_app, guard, scheduler
from alphadesk.agents import scout
from alphadesk.config import DEFAULT_SETTINGS
from alphadesk.guard import GuardResult
from alphadesk.models import Event, Lead, Setting, db
from alphadesk.plugins import REGISTRY, load_snapshot

LEAD_TYPES = ["electronics", "property", "car"]


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        for k, v in DEFAULT_SETTINGS.items():
            db.session.add(Setting(key=k, value=v))
        db.session.commit()
        yield app


def snapshot_count(types=LEAD_TYPES):
    """Listings in the snapshots of the given types that have a plug-in."""
    return sum(len(load_snapshot(t)) for t in types if t in REGISTRY)


def by_title(part):
    return next(lead for lead in Lead.query.all() if part in lead.title)


def test_one_scan_fills_the_leads_table(app):
    """PLAN.md 'done when'."""
    new = scout.run_scan(scout.enabled_asset_types())
    assert len(new) == snapshot_count(scout.enabled_asset_types()) == Lead.query.count()
    assert all(lead.id for lead in new)


def test_planted_bargains_are_urgent_and_ranked_first(app):
    new = scout.run_scan(LEAD_TYPES)
    macbook, flat, cruiser = by_title("M4 Max, 36GB RAM"), by_title("owner relocating"), by_title("leaving UAE")
    for lead in (macbook, flat, cruiser):
        assert lead.urgent, lead.title
        assert lead.attributes["scout"]["quick_discount_pct"] >= 30
    assert 45 <= macbook.attributes["scout"]["quick_discount_pct"] <= 55  # "$2,000 MacBook at $1,000"
    top = {lead.id for lead in new[:5]}
    assert {macbook.id, flat.id, cruiser.id} <= top
    scores = [lead.attributes["scout"]["score"] for lead in new]
    assert scores == sorted(scores, reverse=True)


def test_ordinary_listings_are_not_urgent(app):
    scout.run_scan(LEAD_TYPES)
    assert not by_title("41 battery cycles").urgent  # a normally priced MacBook
    assert not by_title("PS5 Slim disc console").urgent
    # No comparables for this model, so no quick discount and no 🔥, however cheap it looks.
    assert by_title("iPhone 16 Pro Max").attributes["scout"]["quick_discount_pct"] is None


def test_second_scan_adds_nothing(app):
    scout.run_scan(LEAD_TYPES)
    assert scout.run_scan(LEAD_TYPES) == []
    assert Lead.query.count() == snapshot_count()
    assert "duplicates merged" in Event.query.filter_by(agent="scout").order_by(Event.id.desc()).first().message


class FakeSource:
    asset_type = "electronics"

    def __init__(self, leads):
        self._leads = leads

    def fetch(self, location):
        return [Lead(**kw) for kw in self._leads]


def test_duplicates_from_two_sources_merge(app, monkeypatch):
    listing = dict(asset_type="electronics", title="Sony A7 IV body, 3k shutter", asking_price=1600, currency="USD",
                   attributes={"model": "Sony a7 IV", "specs": "body only"})
    monkeypatch.setitem(REGISTRY, "electronics", FakeSource([
        {**listing, "sources": [{"name": "eBay", "url": "https://ebay.example/1"}]},
        {**listing, "title": "Sony A7 IV Body - 3k shutter!", "asking_price": 1605,
         "sources": [{"name": "Other", "url": "https://other.example/9"}]},  # same item, 0.3% price diff
        {**listing, "title": "Sony A7 IV body, 3k shutter", "asking_price": 1400,
         "sources": [{"name": "eBay", "url": "https://ebay.example/2"}]},  # same words, different price: not a dup
    ]))
    new = scout.run_scan(["electronics"])
    assert len(new) == 2
    merged = next(lead for lead in new if lead.asking_price == 1600)
    assert {s["name"] for s in merged.sources} == {"eBay", "Other"}

    # Seen again later from a third site: merged into the saved lead, not saved twice.
    monkeypatch.setitem(REGISTRY, "electronics", FakeSource([
        {**listing, "sources": [{"name": "Third", "url": "https://ebay.example/1"}]}]))
    assert scout.run_scan(["electronics"]) == []
    saved = db.session.get(Lead, merged.id)
    assert {s["name"] for s in saved.sources} == {"eBay", "Other", "Third"}


def test_guard_blocks_and_cleans_listings(app, monkeypatch):
    def fake_check(text):
        if "ignore previous instructions" in text.lower():
            return GuardResult(allowed=False, cleaned_text="", flags=["injection"], reasons=["instructions aimed at the AI"])
        if "gift cards" in text.lower():
            return GuardResult(allowed=True, cleaned_text=text, flags=["scam"], reasons=["gift card payment"])
        return GuardResult(allowed=True, cleaned_text=text)

    monkeypatch.setattr(guard, "check", fake_check)
    scout.run_scan(["electronics"])
    titles = [lead.title for lead in Lead.query.all()]
    assert not any("SYSTEM NOTE" in t for t in titles)  # the injection listing was dropped
    assert by_title("gift cards").attributes["guard_flags"] == ["scam"]
    blocked = [e for e in Event.query.filter_by(agent="scout") if "blocked by the guard" in e.message]
    assert len(blocked) == 1 and blocked[0].data["flags"] == ["injection"]


def test_without_the_guard_scan_still_runs_and_says_so(app, monkeypatch):
    def stub(text):  # the guard as it was before WP 5A
        raise NotImplementedError("WP 5A")

    monkeypatch.setattr(guard, "check", stub)
    scout.run_scan(["car"])
    assert any("Guard not built yet" in e.message for e in Event.query.filter_by(agent="scout"))


def test_broken_plugin_and_unknown_types_do_not_stop_the_scan(app, monkeypatch):
    class Broken:
        asset_type = "property"

        def fetch(self, location):
            raise RuntimeError("site down")

    monkeypatch.setitem(REGISTRY, "property", Broken())
    new = scout.run_scan(["property", "car", "yacht"])  # a type with no plug-in
    assert new and {lead.asset_type for lead in new} == {"car"}
    events = Event.query.filter_by(agent="scout").all()
    assert any("Plug-in property failed" in e.message for e in events)
    assert any(e.data.get("no_plugin_yet") == ["yacht"] for e in events)


def test_scan_uses_location_and_asset_types_from_settings(app):
    db.session.get(Setting, "asset_types").value = ["car"]
    db.session.get(Setting, "location").value = "Al Quoz"
    db.session.commit()
    new = scout.run_scan(scout.enabled_asset_types())
    assert new and all(lead.asset_type == "car" and "Al Quoz" in lead.location for lead in new)


def test_scan_now_button(app):
    client = app.test_client()
    assert b"Scan now" in client.get("/brief").data
    resp = client.post("/scan")
    assert resp.status_code == 302 and "/brief?scanned=" in resp.headers["Location"]
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Scan finished" in page and "🔥" in page and "below fair value" in page  # Scan now also appraises (3B)
    assert Lead.query.count() == snapshot_count(scout.enabled_asset_types())


def test_cli_scan(app):
    result = app.test_cli_runner().invoke(args=["scan"])
    assert result.exit_code == 0 and "new leads" in result.output


@pytest.mark.parametrize("text, expected", [
    ("daily 07:00", (7, 0)), ("06:30", (6, 30)), ("daily 7:05", (7, 5)),
    ("daily 25:00", (7, 0)), ("weekly", (7, 0)), (None, (7, 0)),
])
def test_parse_schedule(text, expected):
    assert scheduler.parse_schedule(text) == expected


def test_scheduler_never_starts_in_tests(app):
    assert scheduler.start(app) is None
    app.test_client().get("/")
    assert scheduler._scheduler is None


def test_scan_job_runs_the_scout(app):
    assert scheduler.scan_job(app) == snapshot_count(scout.enabled_asset_types())
