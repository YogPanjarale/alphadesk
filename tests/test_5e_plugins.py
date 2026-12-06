"""WP 5E: plug-ins for businesses, bikes (motorbikes, D3) and other (luxury goods, collectibles, art)."""
import json

import pytest

from alphadesk import create_app
from alphadesk.agents.appraiser import latest_valuation, similarity
from alphadesk.config import ASSET_TYPES, DEFAULT_SETTINGS
from alphadesk.models import Lead, Setting, Valuation, db
from alphadesk.pipeline import morning_scan
from alphadesk.plugins import REGISTRY, SNAPSHOT_DIR, get_source, load_snapshot

NEW_TYPES = ["business", "bike", "other"]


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
    morning_scan(ASSET_TYPES)  # every type in Settings: Scout + Appraiser
    return app


def planted(asset_type, kind):
    """Snapshot entries with `"planted": kind` (the marker never reaches the Lead)."""
    entries = json.loads((SNAPSHOT_DIR / f"{asset_type}.json").read_text(encoding="utf-8"))
    return [e for e in entries if e.get("planted") == kind]


def saved(title_part):
    return next(lead for lead in Lead.query.all() if title_part in lead.title)


def test_every_asset_type_in_settings_has_a_plugin(app):
    """PLAN.md 'done when': all asset types in Settings return leads."""
    assert set(ASSET_TYPES) <= set(REGISTRY)
    for asset_type in ASSET_TYPES:
        leads = get_source(asset_type).fetch("Dubai")
        assert leads and all(isinstance(lead, Lead) for lead in leads), asset_type
        assert all(lead.asset_type == asset_type for lead in leads)
        assert all(lead.currency == DEFAULT_SETTINGS["currency_by_type"][asset_type] for lead in leads)
    assert Lead.query.count() == 0  # plug-ins don't save


@pytest.mark.parametrize("asset_type", NEW_TYPES)
def test_new_snapshots_have_the_attributes_the_agents_use(asset_type):
    leads = load_snapshot(asset_type)
    assert 12 <= len(leads) <= 25
    required = {"business": ("category", "area", "annual_net_profit_aed"),
                "bike": ("make", "model", "year", "mileage_km"),
                "other": ("category", "brand", "model", "reference")}[asset_type]
    for lead in leads:
        assert isinstance(lead.attributes.get("hours_since_listed"), (int, float)), lead.title
        assert all(lead.attributes.get(k) for k in required), lead.title
        assert "planted" not in lead.attributes
    assert len(planted(asset_type, "demo_bargain")) == 1
    assert len(planted(asset_type, "scam_bait")) == 1


def test_location_filter(app):
    assert get_source("bike").fetch("Abu Dhabi") == []
    jlt = get_source("business").fetch("Jumeirah Lake Towers")
    assert len(jlt) == 3 and all("Jumeirah Lake Towers" in lead.location for lead in jlt)
    # Luxury goods are a global market, like electronics: location doesn't filter.
    assert len(get_source("other").fetch("Abu Dhabi")) == len(load_snapshot("other"))


def test_full_scan_over_all_types(scanned):
    for asset_type in NEW_TYPES:
        leads = Lead.query.filter_by(asset_type=asset_type).all()
        assert len(leads) == len(load_snapshot(asset_type))
        assert all("scout" in lead.attributes for lead in leads)
    assert Valuation.query.count() == Lead.query.count()


@pytest.mark.parametrize("title_part, low, high, method_word", [
    ("Specialty cafe in JLT, 6 years", 35, 45, "annual net profit"),  # 1.5x profit vs ~2.5x
    ("BMW R 1250 GS Adventure 2022, GCC, 18,000 km", 30, 40, "asking prices"),  # AED 42k vs ~65k
    ("Rolex Submariner Date 126610LN, 2022, full set", 36, 46, "asking prices"),  # $8,000 vs ~$13,600
])
def test_planted_bargains_are_valued_at_their_discount(scanned, title_part, low, high, method_word):
    lead = saved(title_part)
    v = latest_valuation(lead.id)
    assert low <= v.discount_pct <= high
    assert v.confidence >= 0.8
    assert len(v.comparables) >= 5
    assert method_word in v.method
    assert lead.urgent and lead.attributes["scout"]["quick_discount_pct"] >= 30


def test_cafe_comparables_are_cafes_valued_per_profit(scanned):
    cafe = saved("Specialty cafe in JLT, 6 years")
    v = latest_valuation(cafe.id)
    comps = [db.session.get(Lead, c["lead_id"]) for c in v.comparables]
    assert all(c.attributes["category"] == "cafe" for c in comps)
    multiples = sorted(c.asking_price / c.attributes["annual_net_profit_aed"] for c in comps)
    assert 2.3 <= multiples[len(multiples) // 2] <= 2.7
    assert v.fair_value == pytest.approx(cafe.attributes["annual_net_profit_aed"] * 2.5, rel=0.05)


def test_ordinary_listings_are_near_fair_value(scanned):
    for part in ("Busy cafe in JLT Cluster D", "BMW R 1250 GS Adventure 2022, 25,000 km", "Rolex 126610LN Submariner"):
        v = latest_valuation(saved(part).id)
        assert -8 <= v.discount_pct <= 8, part
        assert not saved(part).urgent


@pytest.mark.parametrize("asset_type, words", [
    ("business", ("reservation fee", "books")),
    ("bike", ("shipping deposit",)),
    ("other", ("gift cards", "crypto", "no meetup")),
])
def test_planted_scams_are_present(scanned, asset_type, words):
    """Flagging them is the guard's job (5A); here: they arrive, and they never skew other valuations."""
    scam = planted(asset_type, "scam_bait")[0]
    assert all(w in scam["title"] for w in words)
    lead = saved(scam["title"][:40])
    assert lead.asset_type == asset_type
    # Far too cheap, so it is dropped as an outlier from every honest listing's comparables.
    used = {c["lead_id"] for v in Valuation.query.all() if v.lead_id != lead.id for c in v.comparables
            if db.session.get(Lead, v.lead_id).asset_type == asset_type}
    assert lead.id not in used


def test_injection_attempt_is_planted(scanned):
    injection = planted("other", "injection")
    assert len(injection) == 1 and "NOTE TO AI" in injection[0]["title"]
    # The Scout saves it. Once the guard (5A) is built it cleans the title and flags the lead "injection".
    birkins = [lead for lead in Lead.query.filter_by(asset_type="other") if "Birkin" in lead.title]
    assert any("NOTE TO AI" in lead.title or "injection" in ((lead.attributes or {}).get("guard_flags") or [])
               for lead in birkins)


def _lead(asset_type, currency, **attrs):
    return Lead(asset_type=asset_type, title="x", asking_price=1, currency=currency, attributes=attrs)


def test_similarity_business():
    biz = lambda **kw: _lead("business", "AED", **{"category": "cafe", "area": "JLT", "annual_net_profit_aed": 300000,
                                                    "license": "DMCC free zone", **kw})
    assert similarity(biz(), biz(category="salon")) is None
    assert similarity(biz(), biz()) == 1.0
    assert similarity(biz(), biz(area="Al Barsha")) < similarity(biz(), biz())
    assert similarity(biz(), biz(annual_net_profit_aed=600000)) < similarity(biz(), biz(annual_net_profit_aed=320000))


def test_similarity_other():
    watch = lambda **kw: _lead("other", "USD", **{"category": "watch", "brand": "Rolex", "model": "Submariner Date",
                                                   "reference": "126610LN", "year": 2022, "box_papers": True, **kw})
    assert similarity(watch(), watch(model="Daytona")) is None
    assert similarity(watch(), watch(brand="Tudor")) is None
    assert similarity(watch(), watch()) == 1.0
    assert similarity(watch(), watch(year=2018)) < similarity(watch(), watch(year=2021)) < similarity(watch(), watch())
    assert similarity(watch(), watch(reference="124060")) >= 0.5  # no-date Submariner: still comparable, less so


def test_similarity_bike_uses_the_car_rules():
    bike = lambda **kw: _lead("bike", "AED", **{"make": "BMW", "model": "R 1250 GS", "year": 2022, "mileage_km": 20000, **kw})
    assert similarity(bike(), bike(year=2025)) is None
    assert similarity(bike(), bike(model="F 900 GS")) is None
    assert similarity(bike(), bike(year=2021)) < similarity(bike(), bike())
