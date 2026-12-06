"""WP 5B: the rule engine, the rulebook and the fund policy page.
Done when: an action over the policy limit is blocked and logged."""
import urllib.request

import pytest

from alphadesk import create_app, pipeline, rules, simulator
from alphadesk.channel import DummyChannel
from alphadesk.models import Contact, Deal, Event, Lead, Message, Rule, Setting, Suggestion, Valuation, db
from alphadesk.money import AED_PER_USD
from alphadesk.policy import fund_policy


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("no network in tests"))
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


def engine_events(verdict=None):
    return [e for e in Event.query.filter_by(agent="rule_engine").order_by(Event.id)
            if verdict is None or (e.data or {}).get("verdict") == verdict]


def make_deal(asset_type="property", currency="AED", asking=620_000, walk_away=600_000, stage="contacted",
              discount=40, confidence=0.9):
    lead = Lead(asset_type=asset_type, title=f"{asset_type} lead", asking_price=asking, currency=currency)
    db.session.add(lead)
    db.session.flush()
    db.session.add(Valuation(lead_id=lead.id, fair_value=asking * 1.5, discount_pct=discount, confidence=confidence))
    contact = Contact(name="Seller", persona="eager")
    db.session.add(contact)
    db.session.flush()
    deal = Deal(lead_id=lead.id, contact_id=contact.id, stage=stage, opening_offer=walk_away * 0.9,
                walk_away_price=walk_away)
    db.session.add(deal)
    db.session.commit()
    return deal, lead


def set_policy(**changes):
    policy = {**fund_policy(), **changes}
    row = db.session.get(Setting, "fund_policy")
    if row is None:
        db.session.add(Setting(key="fund_policy", value=policy))
    else:
        row.value = policy
    db.session.commit()


# ---------- done when: an action over the policy limit is blocked and logged ----------

def test_pursue_over_the_per_deal_max_is_blocked_and_logged(app):
    v = rules.check("pursue_deal", {"asset_type": "property", "currency": "AED", "walk_away_price": 800_000})
    assert not v.allowed and "maximum per deal" in v.reasons[0]
    [e] = engine_events("block")
    assert e.data["flags"] == ["policy_max_per_deal"] and e.data["amount_base"] == 800_000
    assert "Blocked" in e.message
    ok = rules.check("pursue_deal", {"asset_type": "property", "currency": "AED", "walk_away_price": 600_000})
    assert ok.allowed and not ok.needs_approval and len(engine_events()) == 1  # allows aren't logged


def test_usd_deal_is_converted_against_the_aed_policy(app):
    # $210,000 = AED 771,225 > AED 750,000; $200,000 = AED 734,500 passes
    v = rules.check("pursue_deal", {"asset_type": "car", "currency": "USD", "walk_away_price": 210_000,
                                    "asking_price": 250_000})
    assert not v.allowed
    assert engine_events("block")[0].data["amount_base"] == round(210_000 * AED_PER_USD, 2)
    set_policy(max_share_pct={"property": 60, "business": 20, "vehicles": 50, "marketplace": 50, "markets": 10})
    assert rules.check("pursue_deal", {"asset_type": "car", "currency": "USD", "walk_away_price": 200_000}).allowed


def test_total_budget_counts_committed_spend_of_live_deals(app):
    make_deal(walk_away=700_000)
    make_deal(walk_away=650_000)
    make_deal(walk_away=700_000, stage="walked_away")  # closed deals don't count
    assert rules.committed() == 1_350_000
    # property share is 60% of 2,000,000 = 1,200,000: already above, so a new property deal is blocked
    v = rules.check("pursue_deal", {"asset_type": "property", "currency": "AED", "walk_away_price": 100_000})
    assert not v.allowed and any("share" in r for r in v.reasons)
    # business has its own share, but the total budget (2,000,000) is still respected
    v = rules.check("pursue_deal", {"asset_type": "business", "currency": "AED", "walk_away_price": 700_000})
    assert not v.allowed and any("total fund budget" in r for r in v.reasons)
    assert rules.check("pursue_deal", {"asset_type": "business", "currency": "AED", "walk_away_price": 300_000}).allowed


def test_the_deal_being_checked_is_not_counted_twice(app):
    deal, lead = make_deal(walk_away=700_000)
    v = rules.check("agree_price", {"deal_id": deal.id, "price": 690_000})
    assert v.allowed and not v.needs_approval  # its own walk-away isn't added on top


def test_send_message_over_the_limit_is_blocked(app):
    set_policy(max_per_deal=500)
    deal, lead = make_deal(asset_type="electronics", currency="USD", asking=1000, walk_away=950)
    v = rules.check("send_message", {"deal_id": deal.id, "offer": 900, "currency": "USD"})
    assert not v.allowed and engine_events("block")[0].deal_id == deal.id


def test_sim_trade_over_the_per_deal_max_is_blocked_by_the_simulator(app):
    set_policy(max_per_deal=20_000)  # AED 20,000 < $10,000 stake (AED 36,725)
    s = Suggestion(asset="gold", side="buy", entry=100, target=110, stop=95)
    db.session.add(s)
    db.session.flush()
    simulator.record(s)
    db.session.commit()
    assert s.sim_status == "blocked"
    assert any((e.data or {}).get("reason") == "rules" for e in Event.query.filter_by(agent="simulator"))
    assert engine_events("block")[0].data["action"] == "sim_trade"


# ---------- rules ----------

def test_a_human_rule_is_enforced_by_scope_and_condition(app):
    db.session.add(Rule(scope="property", author="human", action="block", reason="no deposits",
                        condition={"field": "deposit_requested", "op": "==", "value": True}))
    db.session.commit()
    base = {"currency": "AED", "price": 300_000, "deposit_requested": True}
    v = rules.check("agree_price", {**base, "asset_type": "property"})
    assert not v.allowed and "no deposits" in v.reasons[0]
    assert engine_events("block")[0].data["rule_id"] is not None
    assert rules.check("agree_price", {**base, "asset_type": "business"}).allowed  # other scope
    assert rules.check("agree_price", {**base, "asset_type": "property", "deposit_requested": False}).allowed


def test_all_and_any_conditions_and_the_action_field(app):
    db.session.add(Rule(action="require_approval", reason="too good to be true", condition={"all": [
        {"field": "action", "op": "==", "value": "pursue_deal"},
        {"any": [{"field": "discount_pct", "op": ">", "value": 60},
                 {"field": "seller_flags", "op": "contains", "value": "scam"}]}]}))
    db.session.commit()
    pursue = {"currency": "AED", "walk_away_price": 100_000, "asset_type": "car"}
    v = rules.check("pursue_deal", {**pursue, "discount_pct": 68})
    assert v.allowed and v.needs_approval and engine_events("require_approval")
    assert not rules.check("pursue_deal", {**pursue, "discount_pct": 40}).needs_approval
    assert not rules.check("agree_price", {**pursue, "price": 1, "discount_pct": 68}).needs_approval  # other action
    assert not rules.check("pursue_deal", pursue).needs_approval  # missing key -> False


def test_seller_flags_come_from_the_deals_messages_and_the_reader(app):
    deal, _ = make_deal()
    db.session.add(Message(deal_id=deal.id, contact_id=deal.contact_id, direction="in", body="x",
                           guard_flags=["scam"], status="sent"))
    db.session.add(Event(agent="reader", message="read", deal_id=deal.id,
                         data={"message_id": 1, "seller_reply": {"flags": ["upfront_payment"]}}))
    db.session.commit()
    assert rules.seller_flags(deal.id) == ["scam", "upfront_payment"]
    db.session.add(Rule(action="block", reason="never pay before viewing",
                        condition={"field": "seller_flags", "op": "contains", "value": "upfront_payment"}))
    db.session.commit()
    assert not rules.check("send_message", {"deal_id": deal.id, "offer": 500_000}).allowed


def test_block_wins_over_require_approval(app):
    db.session.add_all([Rule(action="require_approval", condition={"field": "amount", "op": ">", "value": 10}),
                        Rule(action="block", condition={"field": "amount", "op": ">", "value": 100})])
    db.session.commit()
    v = rules.check("agree_price", {"currency": "AED", "price": 500, "asset_type": "car"})
    assert not v.allowed and len(v.reasons) == 2 and len(engine_events()) == 1


def test_pending_and_retired_rules_are_not_enforced(app):
    db.session.add_all([Rule(action="block", status="pending_approval", condition={"field": "amount", "op": ">", "value": 1}),
                        Rule(action="block", status="retired", condition={"field": "amount", "op": ">", "value": 1})])
    db.session.commit()
    assert rules.check("agree_price", {"currency": "AED", "price": 500}).allowed


# ---------- fail safe ----------

def test_unknown_action_is_blocked_and_logged(app):
    v = rules.check("buy_now", {"amount": 1})
    assert not v.allowed and engine_events("block")[0].data["flags"] == ["unknown_action"]
    assert not rules.check("send_message", "not a dict").allowed


@pytest.mark.parametrize("condition,action", [
    ({"field": "amount", "op": "~", "value": 1}, "block"),
    ({"all": []}, "block"),
    ({"field": "amount", "op": ">", "value": 1}, "delete_everything"),
    ({"field": "currency", "op": ">", "value": 5}, "block"),  # text > number can't be compared
])
def test_a_malformed_rule_asks_for_a_person(app, condition, action):
    db.session.add(Rule(action=action, condition=condition))
    db.session.commit()
    v = rules.check("agree_price", {"currency": "AED", "price": 500})
    assert v.allowed and v.needs_approval and "can't be read" in v.reasons[0]
    assert engine_events("require_approval")[0].data["rule_id"]


def test_missing_amount_or_bad_currency_asks_for_a_person(app):
    assert rules.check("pursue_deal", {"asset_type": "car"}).needs_approval
    v = rules.check("pursue_deal", {"asset_type": "car", "currency": "EUR", "walk_away_price": 10})
    assert v.allowed and v.needs_approval
    assert rules.check("send_message", {"kind": "followup"}).allowed  # a follow-up has no amount: fine


# ---------- trust: level 2 auto-sends when the rules allow ----------

def test_level_2_first_message_auto_sends_when_allowed(app):
    db.session.add(Setting(key="trust_level", value=2))
    lead = Lead(asset_type="electronics", title="MacBook", asking_price=1000, currency="USD")
    db.session.add(lead)
    db.session.flush()
    db.session.add(Valuation(lead_id=lead.id, fair_value=2000, discount_pct=50, confidence=0.9))
    contact = Contact(name="Omar", persona="eager", secret_min_price=850)
    db.session.add(contact)
    db.session.commit()
    _deal, msg, note = pipeline.start_deal(lead, contact)
    assert msg.status == "sent" and "automatically" in note
    assert [m.id for m in DummyChannel("seller").receive()] == [msg.id]


# ---------- starting rulebook ----------

def test_seed_rulebook_is_minimal_and_only_once(app):
    seeded = rules.seed_rulebook()
    db.session.commit()
    assert len(seeded) == 2 and all(r.status == "active" and r.author == "human" for r in seeded)
    text = " ".join(str(r.condition) for r in seeded).lower()
    assert "upfront" not in text and "deposit" not in text and "discount_pct" not in text
    assert rules.seed_rulebook() == []
    # the seeded low-confidence rule asks a person before pursuing
    assert rules.check("pursue_deal", {"asset_type": "car", "currency": "AED", "walk_away_price": 10,
                                       "confidence": 0.2}).needs_approval


def test_init_db_seeds_the_rulebook(app):
    runner = app.test_cli_runner()
    assert "Database ready" in runner.invoke(args=["init-db"]).output
    assert Rule.query.count() == 2
    runner.invoke(args=["init-db"])
    assert Rule.query.count() == 2


# ---------- pages ----------

def test_rulebook_page_lists_rules_and_decisions(client):
    db.session.add_all([
        Rule(author="risk_agent", action="block", reason="never pay before viewing",
             condition={"field": "seller_flags", "op": "contains", "value": "upfront_payment"}),
        Rule(author="risk_agent", action="require_approval", status="pending_approval", reason="looser",
             condition={"field": "discount_pct", "op": ">", "value": 70}),
        Rule(author="human", action="block", status="retired", reason="old one",
             condition={"field": "amount", "op": ">", "value": 1})])
    db.session.commit()
    rules.check("pursue_deal", {"asset_type": "property", "currency": "AED", "walk_away_price": 900_000})
    db.session.commit()
    html = client.get("/rulebook").get_data(as_text=True)
    assert "the seller&#39;s flags includes upfront_payment" in html or "the seller's flags includes upfront_payment" in html
    assert "written by the Risk agent" in html and "Waiting for approval" in html and "old one" in html
    assert "maximum per deal" in html and 'action="/risk/review"' in html
    assert "maximum per deal" in client.get("/rulebook/decisions").get_data(as_text=True)


def test_a_person_adds_and_retires_a_rule(client):
    r = client.post("/rulebook/rules", data={"applies_to": "pursue_deal", "scope": "all", "field": "discount_pct",
                                             "op": ">", "value": "60", "rule_action": "require_approval",
                                             "reason": "too good to be true"})
    assert r.status_code == 302
    rule = Rule.query.one()
    assert rule.author == "human" and rule.status == "active"
    assert rule.condition == {"all": [{"field": "action", "op": "==", "value": "pursue_deal"},
                                      {"field": "discount_pct", "op": ">", "value": 60}]}
    assert rules.check("pursue_deal", {"asset_type": "car", "currency": "AED", "walk_away_price": 10,
                                       "discount_pct": 70}).needs_approval
    client.post(f"/rulebook/rules/{rule.id}/retire")
    assert rule.status == "retired"
    assert [e.data["rule_id"] for e in Event.query.filter_by(agent="human")] == [rule.id, rule.id]
    bad = client.post("/rulebook/rules", data={"field": "discount_pct", "op": ">", "value": "lots",
                                               "rule_action": "block", "reason": "x"})
    assert "error=" in bad.headers["Location"] and Rule.query.count() == 1


def test_policy_form_saves_validates_and_logs(client):
    html = client.get("/settings").get_data(as_text=True)
    assert "AED 2,000,000" in html and 'name="currency"' in html
    form = {"currency": "AED", "total_budget": "3,000,000", "max_per_deal": "800000", "share_property": "60",
            "share_business": "20", "share_marketplace": "10", "share_markets": "10", "sim_starting_cash": "100000",
            "sim_daily_loss_stop_pct": "3"}
    assert client.post("/settings/policy", data=form).status_code == 302
    assert fund_policy()["total_budget"] == 3_000_000 and fund_policy()["max_per_deal"] == 800_000
    assert Event.query.filter_by(agent="human").one().data["changes"]["total_budget"]["to"] == 3_000_000
    bad = client.post("/settings/policy", data={**form, "max_per_deal": "4000000", "share_business": "120"})
    assert bad.status_code == 400 and "can&#39;t be more than the total" in bad.get_data(as_text=True)
    assert fund_policy()["max_per_deal"] == 800_000


def test_switching_the_currency_converts_the_limits(client):
    form = {"currency": "USD", "total_budget": "2000000", "max_per_deal": "750000", "share_property": "60",
            "share_business": "20", "share_marketplace": "10", "share_markets": "10", "sim_starting_cash": "100000",
            "sim_daily_loss_stop_pct": "3"}
    client.post("/settings/policy", data=form)
    p = fund_policy()
    assert p["currency"] == "USD" and p["max_per_deal"] == pytest.approx(750_000 / AED_PER_USD, abs=0.01)
    assert p["sim_starting_cash"] == 100_000  # always USD
    # the engine now works in USD: a $210,000 car is above the USD 204,221 limit, an AED 700,000 flat is not
    assert not rules.check("pursue_deal", {"asset_type": "car", "currency": "USD", "walk_away_price": 210_000}).allowed
    assert rules.check("pursue_deal", {"asset_type": "property", "currency": "AED", "walk_away_price": 700_000}).allowed
    assert "USD 204,221" in client.get("/settings").get_data(as_text=True)


def test_old_policy_without_currency_shows_the_defaults(client):
    db.session.add(Setting(key="fund_policy", value={"total_budget": 500_000, "max_per_deal": 100_000}))
    db.session.commit()
    html = client.get("/settings").get_data(as_text=True)
    assert "AED 2,000,000" in html and "AED 750,000" in html
    assert rules.check("pursue_deal", {"asset_type": "property", "currency": "AED", "walk_away_price": 600_000}).allowed


def test_committed_matches_the_portfolio_managers_exposure(app):
    agreed, _ = make_deal(walk_away=700_000, stage="agreed")
    agreed.agreed_price = 500_000
    open_deal, _ = make_deal(walk_away=300_000, stage="negotiating")
    open_deal.agreed_price = 250_000  # not agreed yet: the walk-away still counts
    usd, _ = make_deal(asset_type="electronics", currency="USD", asking=1000, walk_away=1000)
    for stage in ("walked_away", "blocked", "closed", "dropped"):
        make_deal(walk_away=100_000, stage=stage)
    db.session.commit()
    assert rules.committed() == round(500_000 + 300_000 + 1000 * AED_PER_USD, 2)
    assert rules.committed(bucket="marketplace") == round(1000 * AED_PER_USD, 2)
    assert rules.committed(exclude_deal_id=agreed.id) == round(300_000 + 1000 * AED_PER_USD, 2)
