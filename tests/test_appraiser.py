"""WP 3B: the Appraiser and the comparables knowledge graph."""
import pytest

from alphadesk import create_app
from alphadesk.agents import appraiser
from alphadesk.agents.appraiser import appraise, build_graph, comparables, graph_for, latest_valuation, similarity
from alphadesk.config import DEFAULT_SETTINGS
from alphadesk.models import Event, Lead, Setting, Valuation, db
from alphadesk.pipeline import morning_scan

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


@pytest.fixture
def scanned(app):
    morning_scan(LEAD_TYPES)
    return app


def lead_with(part):
    return next(lead for lead in Lead.query.all() if part in lead.title)


def test_planted_macbook_is_about_half_fair_value(scanned):
    """PLAN.md 'done when': the planted MacBook shows about 50% below fair value."""
    v = latest_valuation(lead_with("M4 Max, 36GB RAM").id)
    assert 1950 <= v.fair_value <= 2050
    assert 48 <= v.discount_pct <= 52
    assert v.confidence >= 0.8
    assert len(v.comparables) == 5 and all(c["price"] >= 1890 for c in v.comparables)


def test_cheap_flat_uses_price_per_sqft(scanned):
    flat = lead_with("owner relocating")
    v = latest_valuation(flat.id)
    assert "per sq ft" in v.method
    assert 30 <= v.discount_pct <= 45
    assert all(c["title"] for c in v.comparables)
    comp_ids = {c["lead_id"] for c in v.comparables}
    assert all(db.session.get(Lead, i).attributes["area"] == "Jumeirah Village Circle" for i in comp_ids)


def test_land_cruiser_and_normal_listings(scanned):
    cruiser = latest_valuation(lead_with("leaving UAE").id)
    assert 30 <= cruiser.discount_pct <= 45 and cruiser.confidence >= 0.7
    normal = latest_valuation(lead_with("41 battery cycles").id)  # an ordinary MacBook at $1,950
    assert -5 <= normal.discount_pct <= 5  # close to fair value, not a bargain


def test_every_new_lead_gets_a_valuation(scanned):
    assert Valuation.query.count() == Lead.query.count()
    assert Event.query.filter_by(agent="appraiser").count() == Lead.query.count()


def test_no_comparables_means_zero_confidence(scanned):
    v = latest_valuation(lead_with("iPhone 16 Pro Max").id)  # only one of its kind
    assert v.confidence == 0 and v.discount_pct == 0 and v.comparables == []
    assert "no comparables" in v.method


def test_scam_flagged_listings_are_not_used_as_comparables(app):
    def add(title, price, flags=None):
        lead = Lead(asset_type="electronics", title=title, asking_price=price, currency="USD",
                    attributes={"model": "Pixel 9", "specs": "128GB", **({"guard_flags": flags} if flags else {})})
        db.session.add(lead)
        return lead

    target = add("Pixel 9 128GB", 400)
    for price in (500, 520, 480):
        add("Pixel 9 128GB good", price)
    add("Pixel 9 128GB scam", 499, flags=["scam"])
    db.session.commit()
    v = appraise(target)
    assert len(v.comparables) == 3 and all("scam" not in c["title"] for c in v.comparables)
    assert v.fair_value == 500


def test_outliers_are_dropped(app):
    def add(price, title="Camry SE 2022"):
        lead = Lead(asset_type="car", title=title, asking_price=price, currency="AED",
                    attributes={"make": "Toyota", "model": "Camry", "year": 2022, "mileage_km": 60000})
        db.session.add(lead)
        return lead

    target = add(70000)
    for price in (80000, 82000, 84000, 400000):  # one typo'd listing
        add(price)
    db.session.commit()
    v = appraise(target)
    assert 400000 not in [c["price"] for c in v.comparables]
    assert 80000 <= v.fair_value <= 84000


@pytest.mark.parametrize("a, b, expected", [
    ({"model": "MacBook Pro 14 M4 Max", "specs": "36GB / 1TB"}, {"model": "MacBook Pro 14 M4 Max", "specs": "36GB / 1TB"}, "high"),
    ({"model": "MacBook Pro 14 M4 Max"}, {"model": "iPhone 15 Pro"}, None),
])
def test_similarity_electronics(a, b, expected):
    la = Lead(asset_type="electronics", title="x", asking_price=1, currency="USD", attributes=a)
    lb = Lead(asset_type="electronics", title="y", asking_price=1, currency="USD", attributes=b)
    s = similarity(la, lb)
    assert (s is None) if expected is None else s >= 0.9


def test_similarity_rules():
    car = lambda **kw: Lead(asset_type="car", title="c", asking_price=1, currency="AED",
                            attributes={"make": "Toyota", "model": "Land Cruiser", "year": 2022, "mileage_km": 50000, **kw})
    assert similarity(car(), car(year=2025)) is None  # more than 2 years apart
    assert similarity(car(), car(year=2021)) < similarity(car(), car())
    assert similarity(car(), car(model="Camry")) is None
    usd = Lead(asset_type="car", title="c", asking_price=1, currency="USD", attributes=car().attributes)
    assert similarity(car(), usd) is None  # never compare across currencies
    other = lambda t: Lead(asset_type="other", title=t, asking_price=1, currency="USD", attributes={})
    assert similarity(other("Vintage Rolex Submariner watch"), other("Rolex Submariner vintage watch box")) > 0.5
    assert similarity(other("Rolex watch"), other("Garden chairs")) is None


def test_knowledge_graph_and_cytoscape_export(scanned):
    macbook = lead_with("M4 Max, 36GB RAM")
    g = build_graph("electronics", "USD")
    assert f"model:MacBook Pro 14 M4 Max" in g
    assert g.nodes[f"lead:{macbook.id}"]["kind"] == "lead"
    assert len(comparables(g, macbook)) == 5

    data = graph_for(macbook)
    nodes = data["elements"]["nodes"]
    edges = data["elements"]["edges"]
    assert sum(n["data"]["kind"] == "lead" for n in nodes) == 6  # the MacBook + 5 comparables
    assert any(n["data"].get("is_target") for n in nodes)
    assert any(e["data"]["kind"] == "similar" for e in edges)
    assert all("lead" not in n["data"] for n in nodes)  # no ORM objects leak into the JSON


def test_lead_page_and_graph_endpoint(scanned):
    client = scanned.test_client()
    macbook = lead_with("M4 Max, 36GB RAM")
    page = client.get(f"/leads/{macbook.id}").get_data(as_text=True)
    assert "Fair value" in page and "50.0% below fair value" in page and "Comparables" in page
    resp = client.get(f"/leads/{macbook.id}/graph.json")
    assert resp.status_code == 200 and resp.json["elements"]["nodes"]
    assert client.get("/leads/9999/graph.json").status_code == 404
    brief = client.get("/brief").get_data(as_text=True)
    assert "50% below fair value" in brief


def test_cli_appraise_values_again(scanned):
    before = Valuation.query.count()
    result = scanned.test_cli_runner().invoke(args=["appraise"])
    assert result.exit_code == 0 and "Valued" in result.output
    assert Valuation.query.count() == 2 * before


def test_weighted_median():
    assert appraiser._weighted_median([1, 2, 3], [1, 1, 1]) == 2
    assert appraiser._weighted_median([1, 2, 100], [0.1, 0.1, 1.0]) == 100
