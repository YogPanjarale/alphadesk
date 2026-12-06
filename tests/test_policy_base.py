"""Shared session 5 base: currency peg and fund policy helpers (decision D1)."""
import pytest

from alphadesk import create_app
from alphadesk.models import Setting, db
from alphadesk.money import AED_PER_USD, convert
from alphadesk.policy import base_currency, bucket_for, fund_policy, to_base


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


def test_convert_at_the_peg():
    assert convert(100, "USD", "AED") == pytest.approx(367.25)
    assert convert(3672.5, "AED", "USD") == pytest.approx(1000)
    assert convert(5, "AED", "AED") == 5
    assert convert(None, "USD", "AED") is None
    assert AED_PER_USD == 3.6725
    with pytest.raises(ValueError):
        convert(1, "EUR", "AED")


def test_default_policy_is_aed_and_fits_the_demo_flat(app):
    p = fund_policy()
    assert p["currency"] == "AED" == base_currency()
    assert p["total_budget"] == 2_000_000 and p["max_per_deal"] == 750_000
    assert p["sim_starting_cash"] == 100_000  # USD
    assert to_base(620_000, "AED") <= p["max_per_deal"]
    assert to_base(1_000, "USD") == pytest.approx(3672.5)


def test_old_policy_without_currency_is_ignored(app):
    db.session.add(Setting(key="fund_policy", value={"total_budget": 500_000, "max_per_deal": 100_000}))
    db.session.commit()
    assert fund_policy()["max_per_deal"] == 750_000


def test_stored_policy_in_usd(app):
    db.session.add(Setting(key="fund_policy", value={"currency": "USD", "total_budget": 600_000,
                                                     "max_per_deal": 200_000}))
    db.session.commit()
    assert base_currency() == "USD"
    assert to_base(367_250, "AED") == pytest.approx(100_000)


def test_buckets():
    assert bucket_for("property") == "property"
    assert bucket_for("car") == "vehicles" and bucket_for("other") == "marketplace"
    assert bucket_for("markets") == "markets"
