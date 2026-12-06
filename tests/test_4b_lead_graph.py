"""WP 4B: the lead detail page shows fair value and the comparables graph visually."""
import pytest
from flask import template_rendered

from alphadesk import create_app
from alphadesk.config import DEFAULT_SETTINGS
from alphadesk.models import Lead, Setting, Valuation, db
from alphadesk.pipeline import morning_scan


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
def scanned(app):
    morning_scan(["electronics", "property", "car"])
    return app


def render(app, url):
    """GET a page and return (html, template context)."""
    seen = {}

    def grab(sender, template, context, **extra):
        if template.name == "fund/lead.html":
            seen.update(context)

    template_rendered.connect(grab, app)
    try:
        resp = app.test_client().get(url)
    finally:
        template_rendered.disconnect(grab, app)
    assert resp.status_code == 200
    return resp.get_data(as_text=True), seen


def lead_with(part):
    return next(lead for lead in Lead.query.all() if part in lead.title)


def test_macbook_shows_price_scale_and_graph(scanned):
    """PLAN.md 'done when': fair value and comparables are shown visually."""
    macbook = lead_with("M4 Max, 36GB RAM")
    page, ctx = render(scanned, f"/leads/{macbook.id}")

    # Fair value picture: asking vs fair value vs comparable dots, in words too.
    assert "Asking price vs fair value" in page and "◆ Fair value" in page and "▲ Asking" in page
    assert "below fair value" in page and "50.0% below fair value" in page
    scale = ctx["price_scale"]
    assert 0 <= scale["asking"] < scale["fair"] <= 100  # the planted MacBook sits left of fair value
    assert len(scale["comps"]) == 5 and all(0 <= c["pos"] <= 100 for c in scale["comps"])
    assert scale["comp_lo"] <= scale["fair"] <= scale["comp_hi"]
    assert page.count("Comparable: ") == 5
    assert 'role="meter"' in page and "Confidence" in page

    # Graph: Cytoscape loads graph.json; legend in words.
    assert "cytoscape" in page and f'data-src="/leads/{macbook.id}/graph.json"' in page
    assert "This lead" in page and "Shared attribute" in page and "Thicker line = more similar" in page
    assert sorted(ctx["used_ids"]) == sorted(c["lead_id"] for c in ctx["valuation"].comparables)

    # The 4B placeholder is gone; 3C's deal box is still there.
    assert "Built in work package" not in page
    assert "Pursue: draft the opening message" in page or "Seller Sim" in page


def test_graph_json_matches_page(scanned):
    macbook = lead_with("M4 Max, 36GB RAM")
    data = scanned.test_client().get(f"/leads/{macbook.id}/graph.json").json
    nodes = [n["data"] for n in data["elements"]["nodes"]]
    target = [n for n in nodes if n.get("is_target")]
    assert len(target) == 1 and target[0]["lead_id"] == macbook.id
    comps = {n["lead_id"] for n in nodes if n["kind"] == "lead" and not n["is_target"]}
    used = {c["lead_id"] for c in Valuation.query.filter_by(lead_id=macbook.id).first().comparables}
    assert used <= comps  # every comparable in the table is a node in the graph
    assert all(isinstance(n["price"], (int, float)) for n in nodes if n["kind"] == "lead")


def test_page_without_valuation_or_graph(app):
    lead = Lead(asset_type="other", title="Vintage typewriter", asking_price=120, currency="USD")
    db.session.add(lead)
    db.session.commit()
    page, ctx = render(app, f"/leads/{lead.id}")
    assert "Not valued yet" in page and ctx["price_scale"] is None and ctx["used_ids"] is None
    assert "Asking price vs fair value" not in page
    assert "No photo in the listing" in page and "📦" in page
    assert "Comparables graph" in page  # drawn client-side; shows "no comparables" by itself
    graph = app.test_client().get(f"/leads/{lead.id}/graph.json").json
    assert [n["data"]["is_target"] for n in graph["elements"]["nodes"]] == [True]
    assert graph["elements"]["edges"] == []


def test_confidence_zero_means_fair_value_unknown(app):
    lead = Lead(asset_type="car", title="Rare kit car", asking_price=50_000, currency="AED", photo_url="https://example.com/car.jpg")
    db.session.add(lead)
    db.session.flush()
    db.session.add(Valuation(lead_id=lead.id, fair_value=50_000, discount_pct=0, confidence=0, comparables=[],
                             method="no comparables found: fair value unknown (asking price shown)"))
    db.session.commit()
    page, ctx = render(app, f"/leads/{lead.id}")
    assert "Fair value unknown" in page and ctx["price_scale"] is None and ctx["used_ids"] == []
    assert "Asking price vs fair value" not in page and "below fair value" not in page
    assert 'src="https://example.com/car.jpg"' in page and "No photo" not in page


def test_photo_url_must_be_a_web_address(app):
    lead = Lead(asset_type="electronics", title="Phone", asking_price=300, photo_url="javascript:alert(1)")
    db.session.add(lead)
    db.session.commit()
    page, _ = render(app, f"/leads/{lead.id}")
    assert "javascript:alert" not in page and "No photo in the listing" in page


def test_overpriced_lead_points_the_other_way(app):
    lead = Lead(asset_type="electronics", title="iPhone 15", asking_price=1200, currency="USD")
    db.session.add(lead)
    db.session.flush()
    db.session.add(Valuation(lead_id=lead.id, fair_value=1000, discount_pct=-20.0, confidence=0.6, method="test",
                             comparables=[{"lead_id": 999, "title": "iPhone 15 128GB", "price": 1000, "similarity": 0.9}]))
    db.session.commit()
    page, ctx = render(app, f"/leads/{lead.id}")
    assert "20.0% above fair value" in page and "medium" in page
    assert ctx["price_scale"]["fair"] < ctx["price_scale"]["asking"] and ctx["price_scale"]["gap"] == 200


def test_outcome_note_is_a_banner_at_the_top(app):
    lead = Lead(asset_type="electronics", title="Phone", asking_price=300)
    db.session.add(lead)
    db.session.commit()
    page, _ = render(app, f"/leads/{lead.id}?note=Approved+and+sent+to+the+seller.")
    assert page.count("Approved and sent to the seller.") == 1  # shown once, not again inside the deal box
    assert page.index("Approved and sent to the seller.") < page.index("Asking")  # above the numbers
    assert 'role="status"' in page
    page, _ = render(app, f"/leads/{lead.id}")
    assert 'role="status"' not in page
