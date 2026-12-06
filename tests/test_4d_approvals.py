"""WP 4D: approval queue and the trust levels 0–3 (SPEC §5).
Done when: level 1 holds every message until Approve is clicked."""
import pytest

from alphadesk import create_app, pipeline, rules, trust
from alphadesk.channel import DummyChannel
from alphadesk.models import Contact, Deal, Event, Lead, Message, Rule, Setting, Valuation, db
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
    """Stand-in for 5B's rule engine: allows everything unless told otherwise."""
    verdict = {"v": Verdict(allowed=True)}
    calls = []

    def check(action, payload):
        calls.append((action, payload))
        return verdict["v"]

    monkeypatch.setattr(rules, "check", check)
    return verdict, calls


def set_level(level):
    row = db.session.get(Setting, "trust_level")
    if row is None:
        db.session.add(Setting(key="trust_level", value=level))
    else:
        row.value = level
    db.session.commit()


def make_lead(asking=1000.0, fair=2000.0):
    lead = Lead(asset_type="electronics", title="MacBook Pro 14 M4 Max", asking_price=asking, currency="USD",
                attributes={})
    db.session.add(lead)
    db.session.flush()
    db.session.add(Valuation(lead_id=lead.id, fair_value=fair, discount_pct=50, confidence=0.9))
    contact = Contact(name="Omar", persona="eager", channel="whatsapp", secret_min_price=850, address="omar@example.com")
    db.session.add(contact)
    db.session.commit()
    return lead, contact


def start(level):
    set_level(level)
    lead, contact = make_lead()
    deal, msg, note = pipeline.start_deal(lead, contact)  # offer $800, walk-away $950, asking $1,000
    return deal, msg, note


def delivered():
    return DummyChannel("seller").receive()


def later_message(deal, body, status="pending_approval"):
    msg = Message(deal_id=deal.id, contact_id=deal.contact_id, direction="out", channel="whatsapp", body=body,
                  status=status)
    db.session.add(msg)
    db.session.flush()
    return msg


# ---------- done when: level 1 holds every message until Approve ----------

def test_level_1_holds_every_message_until_approve(client, engine):
    deal, msg, note = start(1)
    assert note == "Opening message drafted." and msg.status == "pending_approval"
    assert delivered() == []  # even with a rule engine that allows everything
    later = later_message(deal, "Just checking in: is it still available?")
    assert trust.apply(later, deal).auto_send is False and later.status == "pending_approval"
    db.session.commit()
    assert delivered() == []

    page = client.get("/approvals").get_data(as_text=True)
    assert "Would you take $800?" in page and "Omar" in page and "⏳ Waiting for approval" in page
    assert "2 messages waiting for approval" in page

    resp = client.post(f"/messages/{msg.id}/send", data={"next": "approvals"})
    assert resp.status_code == 302 and "/approvals" in resp.headers["Location"]
    assert [m.id for m in delivered()] == [msg.id]
    assert db.session.get(Deal, deal.id).stage == "contacted"
    assert Event.query.filter_by(agent="human", deal_id=deal.id).filter(Event.message.like("Approved%")).count() == 1
    assert any("Trust level 1" in e.message for e in Event.query.filter_by(agent="trust"))


def test_default_level_is_1_and_invalid_values_are_safe(app):
    assert trust.trust_level() == 1  # no Setting row: DEFAULT_SETTINGS
    for bad, expected in [("2", 2), (7, 1), ("high", 1), (None, 1), (-1, 1), (3, 3)]:
        set_level(bad)
        assert trust.trust_level() == expected


# ---------- level 0 ----------

def test_level_0_only_drafts_and_a_person_sends(client, engine):
    _deal, msg, _ = start(0)
    assert msg.status == "draft" and delivered() == []
    page = client.get("/approvals").get_data(as_text=True)
    assert "📝 Draft" in page and "✓ Send" in page
    client.post(f"/messages/{msg.id}/send", data={"next": "approvals"})
    assert msg.status == "sent" and len(delivered()) == 1


# ---------- level 2 ----------

def test_level_2_sends_the_first_message_but_holds_later_offers(engine):
    _verdict, calls = engine
    deal, msg, note = start(2)
    assert msg.status == "sent" and "automatically" in note
    assert db.session.get(Deal, deal.id).stage == "contacted"
    sends = [c for c in calls if c[0] == "send_message"]  # 5D: start_deal also asks "pursue_deal" first
    assert sends and sends[0][1]["offer"] == 800 and sends[0][1]["kind"] == "first_contact"

    counter = later_message(deal, "Could you do $850?")
    assert trust.apply(counter, deal).auto_send is False and counter.status == "pending_approval"
    follow_up = later_message(deal, "Is it still available?")
    assert trust.apply(follow_up, deal).auto_send is False
    # a caller can't pass a later message off as first contact
    sneaky = later_message(deal, "Would you take $850?")
    assert trust.decide(sneaky, deal, kind="first_contact").auto_send is False
    db.session.commit()
    assert [m.id for m in delivered()] == [msg.id]


def test_level_2_auto_sends_when_the_real_rule_engine_allows(app):
    # Was "holds when the rule engine is not built" (stub). With 5B's real engine and no rules, the first
    # message is within the fund policy, so it goes by itself.
    _deal, msg, note = start(2)
    assert msg.status == "sent" and "automatically" in note and [m.id for m in delivered()] == [msg.id]
    assert not any("not built" in e.message for e in Event.query.filter_by(agent="trust"))


def test_level_2_holds_when_a_real_rule_blocks(app):
    db.session.add(Rule(condition={"field": "offer", "op": ">", "value": 500}, action="block", reason="test cap"))
    db.session.commit()
    _deal, msg, _note = start(2)
    assert msg.status == "pending_approval" and delivered() == []
    assert any("test cap" in e.message for e in Event.query.filter_by(agent="rule_engine"))


def test_level_2_holds_when_the_rule_engine_errors_or_asks(monkeypatch, engine):
    verdict, _ = engine
    verdict["v"] = Verdict(allowed=True, needs_approval=True, reasons=["discount above 60%"])
    _deal, msg, _ = start(2)
    assert msg.status == "pending_approval" and delivered() == []

    def boom(action, payload):
        if action == "pursue_deal":  # 5D: an error on "pursue_deal" means no deal at all (tested in test_5d)
            return Verdict(allowed=True)
        raise RuntimeError("bad rule")

    monkeypatch.setattr(rules, "check", boom)
    lead, contact = make_lead()
    _deal, msg2, _ = pipeline.start_deal(lead, contact)
    assert msg2.status == "pending_approval" and delivered() == []


# ---------- level 3 ----------

def test_level_3_negotiates_within_limits_and_a_person_approves_the_final_deal(engine):
    deal, msg, _ = start(3)
    assert msg.status == "sent"
    counter = later_message(deal, "Could you do $900?")
    assert trust.apply(counter, deal).auto_send is True and counter.status == "sent"
    follow_up = later_message(deal, "Just following up on my offer.")
    assert trust.apply(follow_up, deal).auto_send is True

    final = later_message(deal, "Deal at $900, when can I view it?")
    decision = trust.apply(final, deal, kind="final")
    assert decision.auto_send is False and final.status == "pending_approval" and "final deal" in decision.reason

    too_high = later_message(deal, "OK, I can do $990.")  # walk-away is $950
    assert trust.apply(too_high, deal).auto_send is False and too_high.status == "pending_approval"
    db.session.commit()
    assert [m.id for m in delivered()] == [msg.id, counter.id, follow_up.id]


def test_level_3_respects_a_blocking_rule_and_a_blocked_deal(engine):
    verdict, _ = engine
    deal, msg, _ = start(3)
    verdict["v"] = Verdict(allowed=False, reasons=["never pay before viewing"])
    counter = later_message(deal, "Could you do $900?")
    decision = trust.apply(counter, deal)
    assert not decision.auto_send and "never pay before viewing" in decision.reason
    verdict["v"] = Verdict(allowed=True)
    deal.stage = "blocked"
    other = later_message(deal, "Could you do $900?")
    assert trust.apply(other, deal).auto_send is False


# ---------- reject, edit, rules ----------

def test_reject_keeps_the_message_from_the_seller(client):
    deal, msg, _ = start(1)
    client.post(f"/approvals/messages/{msg.id}/reject", data={"reason": "wrong seller"})
    assert msg.status == "rejected" and delivered() == []
    assert Event.query.filter_by(agent="human").filter(Event.message.like("Rejected%wrong seller")).count() == 1
    assert "No messages waiting" in client.get("/approvals").get_data(as_text=True)
    assert client.post(f"/messages/{msg.id}/send").status_code == 400  # can't send a rejected message


def test_edit_then_approve_sends_the_new_text(client):
    deal, msg, _ = start(1)
    resp = client.post(f"/approvals/messages/{msg.id}/edit",
                       data={"body": "Hi Omar, is the MacBook still for sale? Would you take $900?"})
    assert "Edited" in client.get(resp.headers["Location"]).get_data(as_text=True)
    assert msg.status == "sent" and msg.body.endswith("$900?")
    assert delivered()[0].body.endswith("$900?")
    assert Event.query.filter_by(agent="human").filter(Event.message.like("Edited%")).count() == 1


@pytest.mark.parametrize("body", [
    "Would you take $990?",                         # above the walk-away price ($950)
    "I offered $800 but I can go to $1,200. OK?",   # an amount above the asking price too
    "Would you take $900? You asked $1,000.",       # the seller reads the LAST amount as the offer
])
def test_edit_above_walk_away_is_refused_and_nothing_changes(client, body):
    deal, msg, _ = start(1)
    original = msg.body
    resp = client.post(f"/approvals/messages/{msg.id}/edit", data={"body": body})
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Edit refused" in page and "walk-away" in page
    assert msg.status == "pending_approval" and msg.body == original and delivered() == []
    assert Event.query.filter_by(agent="human").filter(Event.message.like("Edit refused%")).count() == 1


def test_edit_may_quote_the_asking_price(client):
    deal, msg, _ = start(1)
    client.post(f"/approvals/messages/{msg.id}/edit", data={"body": "You asked $1,000. Would you take $950?"})
    assert msg.status == "sent"


def test_approve_rechecks_the_amounts_and_the_rules(client, engine):
    verdict, _ = engine
    deal, msg, _ = start(1)
    msg.body = "Would you take $999?"  # e.g. changed outside the queue
    db.session.commit()
    resp = client.post(f"/messages/{msg.id}/send", data={"next": "approvals"})
    assert "Not sent" in client.get(resp.headers["Location"]).get_data(as_text=True)
    assert msg.status == "pending_approval" and delivered() == []

    msg.body = "Would you take $800?"
    verdict["v"] = Verdict(allowed=False, reasons=["seller asked for a deposit"])
    db.session.commit()
    client.post(f"/messages/{msg.id}/send", data={"next": "approvals"})
    assert msg.status == "pending_approval" and delivered() == []


def test_pending_rules_can_be_approved_or_rejected(client):
    looser = Rule(condition={"field": "discount_pct", "op": ">", "value": 70}, action="require_approval",
                  reason="Raise the too-good-to-be-true bar", status="pending_approval")
    other = Rule(condition={"field": "offer", "op": ">", "value": 90000}, action="block", status="pending_approval")
    db.session.add_all([looser, other])
    db.session.commit()
    page = client.get("/approvals").get_data(as_text=True)
    assert "discount_pct &gt; 70" in page and "2 rule changes waiting" in page
    client.post(f"/approvals/rules/{looser.id}/approve")
    client.post(f"/approvals/rules/{other.id}/reject")
    assert (looser.status, other.status) == ("active", "retired")
    assert Event.query.filter_by(agent="human").filter(Event.message.like("%rule #%")).count() == 2
    assert client.post(f"/approvals/rules/{looser.id}/maybe").status_code == 400


def test_queue_partial_and_page_load(client):
    start(1)
    assert client.get("/approvals").status_code == 200
    partial = client.get("/approvals/queue")
    assert partial.status_code == 200 and "Would you take $800?" in partial.get_data(as_text=True)
    assert "Built in work package" not in client.get("/approvals").get_data(as_text=True)
