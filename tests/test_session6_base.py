"""Shared session 6 base: vehicles share (D7), D5 tactic constants, deal stages, scheduler hooks."""
import pytest

from alphadesk import create_app, scheduler
from alphadesk.agents import portfolio_manager as pm
from alphadesk.deal_stages import set_stage
from alphadesk.models import Deal, Event, Lead, Setting, db
from alphadesk.policy import bucket_for, fund_policy


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


def test_vehicles_have_their_own_share(app):
    assert bucket_for("car") == bucket_for("bike") == "vehicles"
    assert fund_policy()["max_share_pct"]["vehicles"] == 15


def test_old_stored_shares_get_the_new_bucket(app):
    db.session.add(Setting(key="fund_policy", value={"currency": "AED", "total_budget": 2_000_000,
                                                     "max_share_pct": {"property": 60, "marketplace": 10}}))
    db.session.commit()
    shares = fund_policy()["max_share_pct"]
    assert shares["property"] == 60 and shares["vehicles"] == 15


def test_balanced_tactics():
    assert (pm.OPENING_SHARE, pm.WALK_AWAY_SHARE, pm.CONCESSION_SHARE) == (0.80, 0.95, 0.40)
    assert (pm.MAX_ROUNDS, pm.FOLLOW_UP_AFTER_SIM_DAYS, pm.MAX_FOLLOW_UPS) == (5, 2, 3)


def test_set_stage_logs_and_stops_at_final(app):
    lead = Lead(asset_type="car", title="x", asking_price=1, currency="AED")
    db.session.add(lead); db.session.commit()
    deal = Deal(lead_id=lead.id); db.session.add(deal); db.session.commit()
    assert set_stage(deal, "contacted", "closer", "opening sent")
    assert set_stage(deal, "walked_away", "closer")
    assert not set_stage(deal, "negotiating", "closer")  # final stays final
    ev = Event.query.filter_by(deal_id=deal.id).all()
    assert [e.data["stage"] for e in ev] == ["contacted", "walked_away"] and ev[0].data["old_stage"] == "found"
    with pytest.raises(ValueError):
        set_stage(deal, "won", "closer")


def test_session6_jobs_do_nothing_until_built(app):
    assert scheduler.playbook_job(app) in (None, [])  # nothing to review yet (None while 6C is a stub)
