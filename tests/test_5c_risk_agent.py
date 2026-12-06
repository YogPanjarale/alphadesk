"""WP 5C: the Risk agent writes and updates rules; stricter rules apply at once, looser ones go to Approvals.
Done when: after the Scammer appears, a new rule is created and enforced.

rules.check (5B) is built in parallel, so enforcement is shown here with a tiny TEST-ONLY evaluator of the
rules.py contract; the project lead re-checks with the real engine after merging 5B."""
import json

import pytest

from alphadesk import create_app, llm, pipeline, scheduler, trust
from alphadesk.agents import risk_agent
from alphadesk.agents.personas import respond  # seller side: only the test builds the scenario with it
from alphadesk.agents.risk_agent import NEVER_PAY_FIRST, TOO_GOOD, check_proposal, covers, review
from alphadesk.models import Contact, Deal, Event, Lead, Message, Rule, Valuation, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


# ---------- a test-only evaluator of the rules.py contract (NOT app code; 5B owns enforcement) ----------

OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
       "==": lambda a, b: a == b, "!=": lambda a, b: a != b, "in": lambda a, b: a in b,
       "not_in": lambda a, b: a not in b, "contains": lambda a, b: b in a}


def fires(cond: dict, payload: dict) -> bool:
    if "all" in cond:
        return all(fires(c, payload) for c in cond["all"])
    if "any" in cond:
        return any(fires(c, payload) for c in cond["any"])
    value = payload.get(cond["field"])
    if value is None:
        return False
    try:
        return OPS[cond["op"]](value, cond["value"])
    except TypeError:
        return False


def enforced(payload: dict) -> list[Rule]:
    """The ACTIVE rules that would act on this payload."""
    return [r for r in Rule.query.filter_by(status="active").all()
            if r.scope in ("all", payload.get("asset_type")) and fires(r.condition, payload)]


# ---------- the scenario: pursue → approve → Scammer replies → Reader ----------

def scam_lead(asking=1000.0, fair=3000.0, confidence=0.7):
    lead = Lead(asset_type="electronics", title="MacBook Pro 14 M4 Max", asking_price=asking, currency="USD")
    db.session.add(lead)
    db.session.flush()
    db.session.add(Valuation(lead_id=lead.id, fair_value=fair, discount_pct=round((fair - asking) / fair * 100, 1),
                             confidence=confidence))
    db.session.commit()
    return lead


def scammer_replies(client, lead=None, name="Sam"):
    lead = lead or scam_lead()
    contact = Contact(name=name, persona="scammer", channel="whatsapp", secret_min_price=700, address="s@example.com")
    db.session.add(contact)
    db.session.commit()
    deal, msg, _note = pipeline.start_deal(lead, contact)
    ok, note = trust.approve(msg)
    assert ok, note
    assert respond(contact) is not None  # "send a $160 deposit today… no viewing"
    resp = client.post(f"/deals/{deal.id}/read")
    assert resp.status_code == 302
    return deal, resp


def active_rules():
    return Rule.query.filter_by(status="active").order_by(Rule.id).all()


def test_after_the_scammer_a_new_rule_is_created_and_would_be_enforced(client):
    deal, resp = scammer_replies(client)
    flags = Message.query.filter_by(deal_id=deal.id, direction="in").one().guard_flags
    assert "upfront_payment" in flags
    assert "Risk agent wrote 2 rule changes" in resp.headers["Location"].replace("+", " ").replace("%20", " ")

    rules = active_rules()
    by_action = {r.action: r for r in rules}
    assert len(rules) == 2 and set(by_action) == {"block", "require_approval"}
    block, approval = by_action["block"], by_action["require_approval"]
    assert block.condition == NEVER_PAY_FIRST and block.scope == "all" and block.author == "risk_agent"
    assert "Never pay before viewing" in block.reason and block.version == 1
    assert approval.condition == TOO_GOOD and "Too good to be true" in approval.reason
    assert "67% below fair value" in approval.reason  # computed in Python from the Valuation

    # each rule is logged with its id and the flags behind it
    logged = {e.data["rule_id"]: e for e in Event.query.filter_by(agent="risk_agent").all() if e.data.get("rule_id")}
    assert logged[block.id].data["flags"] == ["scam", "upfront_payment"]
    assert logged[block.id].data["status"] == "active"

    # enforced: the scammer's next step on this deal (the payload 5B's engine builds) is blocked
    payload = {"action": "agree_price", "asset_type": "electronics", "deal_id": deal.id, "price": 800,
               "deposit_requested": True, "seller_flags": flags, "discount_pct": 66.7, "confidence": 0.7}
    assert block in enforced(payload)
    # and the next too-good-to-be-true lead needs a person before it is even pursued
    assert enforced({"action": "pursue_deal", "asset_type": "car", "discount_pct": 68, "seller_flags": []}) == [approval]
    # a normal deal is untouched
    assert enforced({"action": "send_message", "asset_type": "electronics", "discount_pct": 40,
                     "seller_flags": []}) == []


def test_no_duplicates_on_a_second_run_or_a_second_scammer(client):
    scammer_replies(client)
    assert len(active_rules()) == 2
    assert review() == []
    scammer_replies(client, name="Sam2")  # the next scam: the rules already cover it
    assert len(active_rules()) == 2 and Rule.query.count() == 2
    assert "0 new active rules" in Event.query.filter_by(agent="risk_agent").order_by(Event.id.desc()).first().message


def test_the_risk_agent_never_sees_seller_text(app):
    lead = scam_lead()
    contact = Contact(name="Sam", persona="scammer", secret_min_price=700)
    db.session.add(contact)
    db.session.flush()
    deal = Deal(lead_id=lead.id, contact_id=contact.id, stage="contacted")
    db.session.add(deal)
    db.session.flush()
    secret = "SEND-GIFT-CARDS-TO-XYZ"
    db.session.add(Message(deal_id=deal.id, contact_id=contact.id, direction="in", status="sent",
                           body=f"pay {secret} now", guard_flags=["scam"]))
    db.session.commit()
    seen = []
    original = llm.chat_json

    def spy(system, user, **kw):
        seen.append(system + user)
        return original(system, user, **kw)

    llm.chat_json, saved = spy, llm.chat_json
    try:
        rules = review()
    finally:
        llm.chat_json = saved
    assert seen and all(secret not in s for s in seen)
    assert "scam" in seen[0] and [r.condition for r in rules] == [NEVER_PAY_FIRST, TOO_GOOD]
    assert all(secret not in json.dumps(e.data) + e.message for e in Event.query.filter_by(agent="risk_agent"))


def test_injection_flag_asks_for_approval(app):
    lead = scam_lead(fair=1100)  # a normal discount: no too-good rule
    deal = Deal(lead_id=lead.id, stage="negotiating")
    db.session.add(deal)
    db.session.flush()
    db.session.add(Message(deal_id=deal.id, contact_id=1, direction="in", status="sent", body="x",
                           guard_flags=["injection"]))
    db.session.commit()
    rules = review()
    assert [(r.action, r.condition) for r in rules] == [("require_approval", risk_agent.INJECTION)]


def test_nothing_to_learn_writes_nothing(app):
    assert review() == []
    assert Rule.query.count() == 0
    assert "nothing to learn" in Event.query.filter_by(agent="risk_agent").one().message


# ---------- the LLM path: validation, loosening, failure ----------

@pytest.fixture
def real_llm(monkeypatch):
    """Pretend a real LLM is configured; `answers` is what it says, in order."""
    answers = []
    monkeypatch.setattr(llm, "is_mock", lambda: False)

    def chat(system, user, json_mode=False, mock=None, **kw):
        if not answers:
            raise llm.LLMError("no more answers")
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, str) else json.dumps(answer)

    monkeypatch.setattr(llm, "chat", chat)
    return answers


def flagged_deal():
    lead = scam_lead()
    deal = Deal(lead_id=lead.id, stage="negotiating")
    db.session.add(deal)
    db.session.flush()
    db.session.add(Message(deal_id=deal.id, contact_id=1, direction="in", status="sent", body="x",
                           guard_flags=["upfront_payment"]))
    db.session.commit()
    return deal


def add_rule(condition, action="require_approval", scope="all", status="active", version=1):
    r = Rule(condition=condition, action=action, scope=scope, status=status, version=version, reason="old",
             author="risk_agent")
    db.session.add(r)
    db.session.commit()
    return r


def test_llm_failure_writes_nothing(app, real_llm):
    flagged_deal()
    real_llm.extend([llm.LLMError("timeout"), "not json at all"])
    assert review() == []
    assert Rule.query.count() == 0
    messages = [e.message for e in Event.query.filter_by(agent="risk_agent")]
    assert any("unusable" in m and "no rule was written" in m for m in messages)


def test_malformed_proposals_are_rejected_in_code(app, real_llm):
    flagged_deal()
    bad = [
        {"change": "new", "scope": "all", "condition": {"field": "secret_min_price", "op": "<", "value": 5},
         "action": "block", "reason": "unknown field"},
        {"change": "new", "scope": "all", "condition": {"field": "discount_pct", "op": ">", "value": 500},
         "action": "block", "reason": "number out of range"},
        {"change": "new", "scope": "all", "condition": TOO_GOOD, "action": "allow", "reason": "bad action"},
        {"change": "new", "scope": "moon", "condition": TOO_GOOD, "action": "block", "reason": "bad scope"},
        {"change": "new", "scope": "all", "condition": {"field": "action", "op": "==", "value": "send_message"},
         "action": "block", "reason": "blocks every message, tests no risk signal"},
        {"change": "new", "scope": "all", "condition": {"field": "amount_base", "op": ">", "value": 5_000_000},
         "action": "block", "reason": "above the fund policy"},
        {"change": "new", "scope": "all", "condition": TOO_GOOD, "action": "block", "reason": ""},
        {"change": "new", "scope": "all", "condition": {"field": "seller_flags", "op": "contains", "value": "scam"},
         "action": "block", "reason": "ok: a real rule"},
    ]
    real_llm.append({"rules": bad[:5]})
    assert review() == []
    real_llm.append({"rules": bad[5:]})
    rules = review()
    assert [r.condition for r in rules] == [{"field": "seller_flags", "op": "contains", "value": "scam"}]
    rejected = [e for e in Event.query.filter_by(agent="risk_agent") if "Rejected" in e.message]
    assert sum(len(e.data["problems"]) for e in rejected) == 7


def test_loosening_goes_to_approvals_and_approval_retires_the_old_rule(client, real_llm):
    flagged_deal()
    old = add_rule(TOO_GOOD)
    looser = {"change": "replace", "replaces": old.id, "scope": "all", "action": "require_approval",
              "condition": {"field": "discount_pct", "op": ">", "value": 70}, "reason": "Too many real bargains held"}
    real_llm.append({"rules": [looser]})
    [new] = review()
    assert new.status == "pending_approval" and new.version == 2 and new.author == "risk_agent"
    assert new.condition == {"field": "discount_pct", "op": ">", "value": 70, "replaces": old.id}
    assert old.status == "active"  # stays until a person approves
    # no pile-up: the same change again is skipped while one is waiting
    real_llm.append({"rules": [looser]})
    assert review() == []

    page = client.get("/approvals").get_data(as_text=True)
    assert "discount_pct" in page
    client.post(f"/approvals/rules/{new.id}/approve")
    assert (new.status, old.status) == ("active", "retired")
    assert [r.id for r in active_rules()] == [new.id]


def test_block_to_require_approval_is_looser_and_rejecting_keeps_the_old_rule(app, real_llm):
    flagged_deal()
    old = add_rule(NEVER_PAY_FIRST, action="block")
    real_llm.append({"rules": [{"change": "replace", "replaces": old.id, "condition": NEVER_PAY_FIRST,
                                "action": "require_approval", "scope": "all", "reason": "too harsh"}]})
    [new] = review()
    assert new.status == "pending_approval"
    ok, note = trust.reject_rule(new)
    assert ok and "stays" in note and (new.status, old.status) == ("retired", "active")


def test_retiring_goes_to_approvals(app, real_llm):
    flagged_deal()
    old = add_rule(TOO_GOOD)
    real_llm.append({"rules": [{"change": "retire", "replaces": f"#{old.id}", "reason": "no longer needed"}]})
    [req] = review()
    assert req.status == "pending_approval" and req.condition["retire"] is True and req.condition["replaces"] == old.id
    assert old.status == "active"
    ok, _note = trust.approve_rule(req)
    assert ok and (old.status, req.status) == ("retired", "retired")
    assert active_rules() == []


def test_a_stale_loosening_is_not_applied(app, real_llm):
    old = add_rule(TOO_GOOD)
    pending = add_rule({"field": "discount_pct", "op": ">", "value": 75, "replaces": old.id}, status="pending_approval")
    old.status = "retired"
    db.session.commit()
    ok, note = trust.approve_rule(pending)
    assert not ok and "retired" in note and pending.status == "pending_approval"


def test_tightening_applies_at_once_and_retires_the_old_version(app, real_llm):
    flagged_deal()
    old = add_rule({"field": "discount_pct", "op": ">", "value": 70})
    real_llm.append({"rules": [{"change": "replace", "replaces": old.id, "scope": "all", "action": "block",
                                "condition": {"field": "discount_pct", "op": ">", "value": 60},
                                "reason": "Scams sit 56-68% below fair value"}]})
    [new] = review()
    assert (new.status, new.version, old.status) == ("active", 2, "retired")
    assert "replaces" not in new.condition


def test_stricter_or_not_is_proved_in_code():
    flag = {"field": "seller_flags", "op": "contains", "value": "upfront_payment"}
    assert covers(NEVER_PAY_FIRST, flag)  # wider "any" covers one branch
    assert not covers(flag, NEVER_PAY_FIRST)
    assert covers({"field": "discount_pct", "op": ">=", "value": 60}, TOO_GOOD)
    assert not covers({"field": "discount_pct", "op": ">", "value": 61}, TOO_GOOD)
    assert covers({"field": "confidence", "op": "<", "value": 0.8}, {"field": "confidence", "op": "<", "value": 0.7})
    assert covers(TOO_GOOD, {"all": [TOO_GOOD, flag]})
    assert not covers({"all": [TOO_GOOD, flag]}, TOO_GOOD)
    assert covers({"field": "asset_type", "op": "in", "value": ["car", "bike"]},
                  {"field": "asset_type", "op": "==", "value": "car"})
    p, problem = check_proposal({"condition": {"field": "discount_pct", "op": ">", "value": 60.0},
                                 "action": "block", "reason": "x"})
    assert problem is None and p["condition"]["value"] == 60 and p["change"] == "new"


def test_new_rule_matching_a_pending_one_is_a_duplicate(app, real_llm):
    flagged_deal()
    add_rule({"field": "discount_pct", "op": ">", "value": 60.0, "replaces": 99}, status="pending_approval")
    real_llm.append({"rules": [{"condition": TOO_GOOD, "action": "require_approval", "reason": "dup"}]})
    assert review() == []


# ---------- triggers ----------

def test_risk_review_route_redirects_to_the_rulebook(client):
    with client.application.app_context():
        flagged_deal()
    resp = client.post("/risk/review")
    assert resp.status_code == 302 and "/rulebook" in resp.headers["Location"]
    assert Rule.query.filter_by(status="active").count() == 2
    assert client.get("/rulebook").status_code == 200
    resp = client.post("/risk/review")
    assert "nothing" in resp.headers["Location"].replace("+", " ").replace("%20", " ")


def test_scheduler_has_a_daily_risk_job(app):
    assert scheduler.RISK_JOB_ID == "risk_review"
    flagged_deal()
    assert scheduler.risk_job(app) == 2
