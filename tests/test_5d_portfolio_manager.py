"""WP 5D: Portfolio manager. Picks leads, sets the opening offer and walk-away price within policy.
Done when: every pursued deal has both prices, never above fair value."""
import inspect

import pytest

from alphadesk import create_app, pipeline, rules
from alphadesk.agents import closer, portfolio_manager as pm
from alphadesk.agents.appraiser import latest_valuation
from alphadesk.channel import DummyChannel
from alphadesk.models import Contact, Deal, Event, Lead, Message, Setting, Valuation, db
from alphadesk.money import round_down
from alphadesk.policy import to_base
from alphadesk.rules import Verdict


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def engine(app, monkeypatch):
    """Stand-in for 5B's rule engine: one verdict per action (allow everything by default)."""
    verdicts, calls = {}, []

    def check(action, payload):
        calls.append((action, payload))
        v = verdicts.get(action, Verdict(allowed=True))
        if isinstance(v, Exception):
            raise v
        return v

    monkeypatch.setattr(rules, "check", check)
    return verdicts, calls


def lead_with(asking, fair=None, confidence=0.9, currency="USD", asset_type="electronics", title="MacBook Pro 14",
              contact=None, urgent=False, **attrs):
    lead = Lead(asset_type=asset_type, title=title, asking_price=asking, currency=currency, attributes=attrs,
                contact_id=contact.id if contact else None, urgent=urgent)
    db.session.add(lead)
    db.session.flush()
    if fair is not None:
        db.session.add(Valuation(lead_id=lead.id, fair_value=fair, confidence=confidence,
                                 discount_pct=round((fair - asking) / fair * 100, 1)))
    db.session.commit()
    return lead


def seller(name="Omar"):
    c = Contact(name=name, persona="eager", channel="whatsapp", address=f"{name.lower()}@example.com")
    db.session.add(c)
    db.session.commit()
    return c


def set_level(level):
    db.session.merge(Setting(key="trust_level", value=level))
    db.session.commit()


def check_prices(deal, lead, valuation):
    assert deal.opening_offer is not None and deal.walk_away_price is not None
    assert 0 < deal.opening_offer <= deal.walk_away_price <= min(valuation.fair_value, lead.asking_price)
    assert deal.opening_offer == round_down(deal.opening_offer)
    assert deal.walk_away_price == round_down(deal.walk_away_price)


def pass_reasons():
    return [e.data.get("reason") for e in Event.query.filter_by(agent="portfolio_manager")
            if (e.data or {}).get("decision") == "pass"]


# ---------- done when: every pursued deal has both prices, never above fair value ----------

def test_planted_macbook_gets_both_prices_below_fair_value(app):
    pipeline.morning_scan(["electronics", "property", "car"])
    macbook = next(l for l in Lead.query.all() if l.title.startswith('MacBook Pro 14" M4 Max') and l.asking_price == 1000)
    valuation = latest_valuation(macbook.id)
    assert valuation.fair_value == pytest.approx(2000, rel=0.05)
    deal = pm.plan_deal(macbook, valuation)
    check_prices(deal, macbook, valuation)
    assert (deal.opening_offer, deal.walk_away_price) == (800, 950)
    assert deal.id is None  # unsaved: pipeline.start_deal saves it


def test_every_planned_deal_after_a_scan_is_within_fair_value_and_policy(app):
    pipeline.morning_scan(["electronics", "property", "car"])
    planned = 0
    for lead in Lead.query.all():
        valuation = latest_valuation(lead.id)
        deal = pm.plan_deal(lead, valuation)
        if deal is None:
            continue
        planned += 1
        check_prices(deal, lead, valuation)
        assert valuation.confidence >= pm.MIN_CONFIDENCE
        assert to_base(deal.walk_away_price, lead.currency) <= 750_000
    assert planned >= 3


def test_pursued_deal_is_saved_with_both_prices(app):
    lead = lead_with(1000, 2000, contact=seller())
    deal, msg, note = pipeline.start_deal(lead)
    assert deal.id and (deal.opening_offer, deal.walk_away_price) == (800, 950) and msg is not None
    assert Event.query.filter_by(agent="portfolio_manager").filter(Event.message.like("Pursue%")).count() == 1


def test_overpriced_lead_is_capped_at_fair_value(app):
    lead = lead_with(300_000, 200_000, currency="AED", asset_type="property")
    deal = pm.plan_deal(lead, latest_valuation(lead.id))
    assert (deal.opening_offer, deal.walk_away_price) == (160_000, 190_000)


# ---------- fund policy (AED base, D1) ----------

def test_jvc_flat_passes_the_per_deal_check(app):
    lead = lead_with(620_000, 1_000_000, currency="AED", asset_type="property", title="1 Bed in JVC")
    deal = pm.plan_deal(lead, latest_valuation(lead.id))
    check_prices(deal, lead, latest_valuation(lead.id))
    assert deal.walk_away_price == 589_000 and pm.policy_problem(lead, deal.walk_away_price) is None


def test_usd_item_over_the_per_deal_max_after_conversion_is_passed(app):
    lead = lead_with(250_000, 260_000, currency="USD", asset_type="property", title="Villa listed in USD")
    # walk-away $237,000 = AED 870,382 > AED 750,000
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is None
    assert any("max per deal AED 750,000" in r for r in pass_reasons())


def test_asset_type_share_and_total_budget_are_checked(app):
    c = seller()
    for i in range(2):  # two open flat deals: 2 x AED 500,000 of property's 55% share (AED 1,100,000, D7)
        flat = lead_with(620_000, 1_000_000, currency="AED", asset_type="property", title=f"Flat {i}")
        db.session.add(Deal(lead_id=flat.id, contact_id=c.id, opening_offer=420_000, walk_away_price=500_000))
    db.session.commit()
    third = lead_with(620_000, 1_000_000, currency="AED", asset_type="property", title="Flat 3")
    assert pm.plan_deal(third, latest_valuation(third.id)) is None
    assert any("55% share" in r for r in pass_reasons())
    # a walked-away deal frees its money
    Deal.query.first().stage = "walked_away"
    db.session.commit()
    assert pm.plan_deal(third, latest_valuation(third.id)) is not None

    db.session.merge(Setting(key="fund_policy", value={"currency": "AED", "total_budget": 1_000_000,
                                                      "max_per_deal": 750_000, "max_share_pct": {"property": 100}}))
    db.session.commit()
    assert pm.plan_deal(third, latest_valuation(third.id)) is None
    assert any("total budget" in r for r in pass_reasons())


# ---------- passes ----------

def test_no_valuation_or_confidence_zero_is_passed(app):
    lead = lead_with(240, None, title="iPhone 16 Pro Max SEALED")
    assert pm.plan_deal(lead, None) is None
    unknown = Valuation(lead_id=lead.id, fair_value=240, discount_pct=0, confidence=0)
    assert pm.plan_deal(lead, unknown) is None
    assert pass_reasons()[-2:] == ["no valuation yet", "fair value unknown (no comparables, confidence 0)"]


def test_low_confidence_is_passed(app):
    lead = lead_with(1000, 2000, confidence=pm.MIN_CONFIDENCE - 0.01)
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is None
    assert "below" in pass_reasons()[-1]


@pytest.mark.parametrize("flag", ["scam", "injection"])
def test_guard_flagged_leads_are_passed(app, flag):
    lead = lead_with(65_000, 205_000, currency="AED", asset_type="car", title="Patrol 2023, pay deposit",
                     guard_flags=[flag])
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is None
    assert flag in pass_reasons()[-1]
    lead.contact_id = seller().id
    deal, msg, note = pipeline.start_deal(lead)
    assert deal is None and msg is None and flag in note and Deal.query.count() == 0


def test_pii_flag_alone_does_not_stop_a_deal(app):
    lead = lead_with(1000, 2000, guard_flags=["pii"])
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is not None


# ---------- the rule engine (5B) ----------

def _rule_engine_not_built(*_args, **_kwargs):
    raise NotImplementedError("WP 5B")


def test_rule_engine_not_built_falls_back_to_own_checks(app, monkeypatch):
    monkeypatch.setattr(rules, "check", _rule_engine_not_built)  # how it was before 5B merged
    lead = lead_with(1000, 2000)
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is not None
    assert "not built" in Event.query.filter_by(agent="portfolio_manager").all()[-1].message


def test_rule_engine_gets_the_contract_payload(engine):
    _verdicts, calls = engine
    lead = lead_with(1000, 2000)
    pm.plan_deal(lead, latest_valuation(lead.id))
    action, payload = calls[0]
    assert action == "pursue_deal"
    assert payload["amount"] == payload["walk_away_price"] == 950 and payload["opening_offer"] == 800
    assert payload["asking_price"] == 1000 and payload["fair_value"] == 2000 and payload["currency"] == "USD"
    assert payload["amount_base"] == pytest.approx(950 * 3.6725) and payload["discount_pct"] == 50
    assert payload["lead_id"] == lead.id and payload["deal_id"] is None and payload["guard_flags"] == []


def test_rule_block_or_error_means_pass(engine):
    verdicts, _ = engine
    lead = lead_with(1000, 2000, contact=seller())
    verdicts["pursue_deal"] = Verdict(allowed=False, reasons=["no electronics this week"])
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is None
    assert "no electronics this week" in pass_reasons()[-1]
    deal, msg, note = pipeline.start_deal(lead)
    assert deal is None and "no electronics this week" in note

    verdicts["pursue_deal"] = RuntimeError("broken rule")
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is None
    assert "rule engine failed" in pass_reasons()[-1]

    verdicts["pursue_deal"] = "yes"  # not a Verdict: fail safe
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is None


def test_needs_approval_opens_the_deal_but_holds_the_message(engine):
    verdicts, calls = engine
    set_level(2)  # would auto-send the first message otherwise
    verdicts["pursue_deal"] = Verdict(allowed=True, needs_approval=True, reasons=["discount above 60%"])
    lead = lead_with(1000, 2000, contact=seller())
    deal, msg, note = pipeline.start_deal(lead)
    assert deal.id and msg.status == "pending_approval" and "approve" in note
    assert DummyChannel("seller").receive() == []
    assert not any(a == "send_message" for a, _ in calls)  # trust.apply was skipped
    db.session.expire_all()
    assert pm.needs_approval(db.session.get(Deal, deal.id))  # still known after a reload (from the log)


def test_policy_beats_a_permissive_rule_engine(engine):
    lead = lead_with(250_000, 260_000, currency="USD", asset_type="property")
    assert pm.plan_deal(lead, latest_valuation(lead.id)) is None  # the engine said allow


# ---------- picking leads ----------

def test_pick_leads_ranks_by_discount_times_confidence(app):
    good = lead_with(1000, 2000, confidence=0.94, title="MacBook")  # 50 x 0.94 = 47
    urgent = lead_with(620_000, 1_000_000, confidence=0.94, currency="AED", asset_type="property",
                       title="JVC flat", urgent=True)  # 38 x 0.94 x 1.2 = 42.9
    small = lead_with(545, 610, confidence=0.78, title="iPhone 15 Pro")  # 10.7 x 0.78
    lead_with(65_000, 205_000, confidence=0.68, currency="AED", asset_type="car", title="Patrol scam")  # 68% off
    lead_with(240, 260, title="Flagged iPhone", guard_flags=["scam"])
    lead_with(500, 520, title="Barely cheaper")  # 3.8% below
    lead_with(500, 1000, confidence=0.3, title="Shaky")
    lead_with(250_000, 300_000, currency="USD", asset_type="property", title="Too big")
    lead_with(100, None, title="Unknown")
    done = lead_with(900, 2000, title="Already pursued")
    db.session.add(Deal(lead_id=done.id, opening_offer=720, walk_away_price=855))
    db.session.commit()
    picks = pm.pick_leads(10)
    assert [p.lead.title for p in picks] == ["MacBook", "JVC flat", "iPhone 15 Pro"]
    assert picks[0].opening_offer == 800 and picks[0].walk_away_price == 950
    assert [p.lead.id for p in pm.pick_leads(1)] == [good.id]
    assert pm.pick_leads(10, with_contact=True) == []
    assert urgent and small


# ---------- auto-pursue in the morning scan ----------

def test_level_1_only_suggests(app):
    lead_with(1000, 2000, contact=seller())
    assert pipeline.auto_pursue() == []
    assert Deal.query.count() == 0
    assert "suggestions only" in Event.query.filter_by(agent="portfolio_manager").all()[-1].message


def test_level_2_auto_pursues_picks_with_a_seller_through_the_trust_path(engine):
    _verdicts, calls = engine
    set_level(2)
    with_seller = lead_with(1000, 2000, contact=seller(), title="MacBook with seller")
    no_seller = lead_with(620_000, 1_000_000, currency="AED", asset_type="property", title="JVC, no seller")
    deals = pipeline.auto_pursue()
    assert [d.lead_id for d in deals] == [with_seller.id]
    deal = deals[0]
    assert (deal.opening_offer, deal.walk_away_price) == (800, 950)
    msg = Message.query.filter_by(deal_id=deal.id).one()
    assert msg.status == "sent"  # trust level 2 + rule engine allowed: sent by trust.apply
    assert [a for a, _ in calls] == ["pursue_deal", "send_message"]
    assert db.session.get(Lead, no_seller.id).status == "new"
    assert any("no seller" in e.message for e in Event.query.filter_by(agent="portfolio_manager"))
    assert pipeline.auto_pursue() == []  # already pursued: not twice


def test_level_2_without_rule_engine_opens_the_deal_but_trust_holds_the_message(app, monkeypatch):
    monkeypatch.setattr(rules, "check", _rule_engine_not_built)  # how it was before 5B merged
    set_level(2)
    lead_with(1000, 2000, contact=seller())
    deals = pipeline.auto_pursue()
    assert len(deals) == 1
    assert Message.query.one().status == "pending_approval" and DummyChannel("seller").receive() == []


def test_morning_scan_auto_pursues_at_level_2_only_with_a_contact(engine):
    set_level(2)
    pipeline.morning_scan(["electronics", "property", "car"])
    assert Deal.query.count() == 0  # snapshot leads have no seller (R6)
    lc = next(l for l in Lead.query.all() if l.asking_price == 150_000)
    lc.contact_id = seller().id
    db.session.commit()
    pipeline.morning_scan(["car"])  # nothing new, but the picks are looked at again
    deal = Deal.query.one()
    assert deal.lead_id == lc.id
    check_prices(deal, lc, latest_valuation(lc.id))


def test_auto_pursue_never_picks_scams(engine):
    set_level(3)
    c = seller()
    lead_with(65_000, 205_000, confidence=0.68, currency="AED", asset_type="car", title="Patrol 2023", contact=c)
    lead_with(240, 1000, title="iPhone gift cards", contact=c, guard_flags=["scam"])
    assert pipeline.auto_pursue() == [] and Deal.query.count() == 0


# ---------- brief (R30) ----------

def test_brief_demotes_guard_flagged_leads(client):
    lead_with(65_000, 205_000, currency="AED", asset_type="car", title="Scam Patrol", urgent=True,
              guard_flags=["scam"])
    lead_with(150_000, 242_000, currency="AED", asset_type="car", title="Real Land Cruiser")
    lead_with(1000, 1100, title="Small bargain")
    html = client.get("/brief").get_data(as_text=True)
    assert html.index("Real Land Cruiser") < html.index("Small bargain") < html.index("Scam Patrol")


# ---------- hygiene ----------

def test_tactics_are_one_set_of_constants():
    assert closer.OPENING_SHARE is pm.OPENING_SHARE and closer.WALK_AWAY_SHARE is pm.WALK_AWAY_SHARE
    assert (pm.OPENING_SHARE, pm.WALK_AWAY_SHARE) == (0.80, 0.95)


def test_portfolio_manager_never_touches_the_seller_side():
    source = inspect.getsource(pm)
    assert "personas" not in source and "secret_min_price" not in source
