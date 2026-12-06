"""WP 8A: the real LLM's Risk agent wrote "block scam / upfront_payment sellers" at its very first review, from the
LISTING flags of the scan (the Haggler had just countered, no seller had asked for money). Safe, but the
Scammer scene (SPEC §10 2:30, decision 20: the rule is written after the Scammer's first message) then had
nothing to learn. A NEW rule on seller_flags now waits until a seller message shows one of its flags."""
import json

import pytest

from alphadesk import create_app, llm
from alphadesk.agents.risk_agent import NEVER_PAY_FIRST, SYSTEM, _ahead_of_the_evidence, review
from alphadesk.models import Deal, Event, Lead, Message, Rule, Valuation, db

BLOCK_SCAMS = {"change": "new", "scope": "all", "condition": NEVER_PAY_FIRST, "action": "block",
               "reason": "Sellers flagged as scam or demanding payment before viewing must be blocked."}
TOO_GOOD = {"change": "new", "scope": "all", "condition": {"field": "discount_pct", "op": ">", "value": 60},
            "action": "require_approval", "reason": "Too good to be true."}


@pytest.fixture
def app(monkeypatch):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture
def real_llm(monkeypatch):
    answers = []
    monkeypatch.setattr(llm, "is_mock", lambda: False)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: json.dumps(answers.pop(0)))
    return answers


def deal_with_reply(flags, listing_flags=("scam", "upfront_payment")):
    """A scanned scam listing (flagged by the guard) and a deal whose seller sent one message with `flags`."""
    scam = Lead(asset_type="electronics", title="Daytona, gift cards", asking_price=900, currency="USD",
                attributes={"guard_flags": list(listing_flags)})
    lead = Lead(asset_type="electronics", title="MacBook Pro 14 M4 Max", asking_price=1000, currency="USD")
    db.session.add_all([scam, lead])
    db.session.flush()
    db.session.add(Valuation(lead_id=scam.id, fair_value=9000, discount_pct=90, confidence=0.6))
    deal = Deal(lead_id=lead.id, stage="negotiating")
    db.session.add(deal)
    db.session.flush()
    db.session.add(Message(deal_id=deal.id, contact_id=1, direction="in", status="sent", body="x",
                           guard_flags=list(flags)))
    db.session.commit()


def test_no_seller_flagged_yet_holds_the_scam_rule_back(app, real_llm):
    deal_with_reply([])  # the Haggler countered; only the listings are flagged
    real_llm.append({"rules": [BLOCK_SCAMS, TOO_GOOD]})
    rules = review()
    assert [r.condition for r in rules] == [TOO_GOOD["condition"]]  # rules on other signals still go through
    held = Event.query.filter(Event.agent == "risk_agent", Event.message.like("Set aside 1 rule proposal%")).one()
    assert held.data["proposals"][0]["condition"] == NEVER_PAY_FIRST


def test_after_the_scammer_the_block_rule_is_written(app, real_llm):
    deal_with_reply(["scam", "upfront_payment"])
    real_llm.append({"rules": [BLOCK_SCAMS]})
    [rule] = review()
    assert (rule.action, rule.status, rule.condition) == ("block", "active", NEVER_PAY_FIRST)


@pytest.mark.parametrize("seller_flags, condition, early", [
    ({}, {"field": "seller_flags", "op": "contains", "value": "scam"}, True),
    ({"injection": 1}, {"field": "seller_flags", "op": "contains", "value": "scam"}, True),
    ({"upfront_payment": 1}, {"field": "seller_flags", "op": "contains", "value": "scam"}, False),  # one family
    ({"injection": 1}, {"field": "seller_flags", "op": "contains", "value": "injection"}, False),
    ({}, {"all": [{"field": "discount_pct", "op": ">", "value": 60},
                  {"field": "seller_flags", "op": "contains", "value": "scam"}]}, True),
    ({}, {"field": "discount_pct", "op": ">", "value": 60}, False),
    ({}, {"field": "guard_flags", "op": "contains", "value": "scam"}, False),
])
def test_ahead_of_the_evidence(seller_flags, condition, early):
    proposal = {"change": "new", "condition": condition, "action": "block", "reason": "x"}
    assert _ahead_of_the_evidence(proposal, {"seller_flags": seller_flags}) is early


def test_replacing_or_retiring_is_never_held_back():
    for change in ("replace", "retire"):
        p = {"change": change, "replaces": 3, "condition": NEVER_PAY_FIRST, "action": "block", "reason": "x"}
        assert not _ahead_of_the_evidence(p, {"seller_flags": {}})


def test_the_prompt_asks_for_a_block_on_upfront_payment():
    assert "BLOCK rule (never pay before viewing)" in SYSTEM


def test_mock_mode_is_unchanged(app):
    deal_with_reply(["upfront_payment"])
    reasons = [r.reason for r in review()]
    assert any(r.startswith("Never pay before viewing") for r in reasons)
    assert Rule.query.filter_by(action="block").count() == 1


def test_the_prompt_keeps_the_human_rules_and_discourages_churn():
    # run 3: the LLM "tightened" the human injection rule to a block, then asked to retire it twice ("few cases")
    assert "never replace or retire them" in SYSTEM and "few flagged cases is not a reason" in SYSTEM
