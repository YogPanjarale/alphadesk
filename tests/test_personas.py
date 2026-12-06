"""WP 3D: the 6 seller personas. Done when each persona replies in its own style."""
import pytest

from alphadesk import create_app, llm
from alphadesk.agents import personas
from alphadesk.agents.personas import amounts, decide, respond, waiting_contacts
from alphadesk.channel import DummyChannel
from alphadesk.models import Contact, Deal, Event, Lead, Message, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


def setup_deal(persona, secret, asking=1000.0, currency="USD", channel="whatsapp", title="MacBook Pro 14 M4 Max"):
    lead = Lead(asset_type="electronics", title=title, asking_price=asking, currency=currency)
    contact = Contact(name=persona.capitalize(), persona=persona, channel=channel, secret_min_price=secret,
                      address="x@example.com")
    db.session.add_all([lead, contact])
    db.session.flush()
    deal = Deal(lead_id=lead.id, contact_id=contact.id)
    db.session.add(deal)
    db.session.commit()
    return contact, deal


def buyer_says(contact, deal, body, subject=None):
    DummyChannel("fund").send(Message(contact_id=contact.id, deal_id=deal.id, body=body, subject=subject))


def seller_turn(contact):
    return respond(contact)


def last_decision(contact):
    """The data of the persona's latest 'decided' event: action, price, deposit, buyer_offer."""
    events = [e for e in Event.query.filter_by(agent="persona").order_by(Event.id).all()
              if e.data.get("contact_id") == contact.id and "action" in e.data]
    return events[-1].data


# ---------- each persona in its own style ----------

def test_eager_accepts_a_fair_offer_at_once(app):
    c, d = setup_deal("eager", secret=850)
    buyer_says(c, d, "Hi, is the MacBook still available? Would you take $900?")
    msg = seller_turn(c)
    assert "Deal" in msg.body and "$900" in msg.body
    assert last_decision(c)["action"] == "accept"


def test_eager_counters_a_lowball_but_not_below_secret(app):
    c, d = setup_deal("eager", secret=850)
    buyer_says(c, d, "Would you take $500?")
    seller_turn(c)
    assert last_decision(c)["action"] == "counter" and last_decision(c)["price"] >= 850
    buyer_says(c, d, "What about $600?")
    seller_turn(c)
    assert last_decision(c)["price"] == 850  # second time it goes straight to its lowest


def test_stubborn_barely_moves(app):
    c, d = setup_deal("stubborn", secret=950)
    prices = []
    for offer in (700, 750, 800, 850):
        buyer_says(c, d, f"Can you do ${offer}?")
        msg = seller_turn(c)
        assert "lowest" in msg.body.lower() or "final" in msg.body.lower()
        prices.append(last_decision(c)["price"])
    assert all(p >= 970 for p in prices)  # never more than 3% below the $1,000 asking price
    assert prices == sorted(prices, reverse=True)
    buyer_says(c, d, "OK, $970 then.")
    seller_turn(c)
    assert last_decision(c)["action"] == "accept"


def test_haggler_meets_in_the_middle_until_a_deal(app):
    c, d = setup_deal("haggler", secret=800)
    buyer_says(c, d, "Would you take $700?")
    msg = seller_turn(c)
    assert "middle" in msg.body and "$850" in msg.body  # halfway between $1,000 and $700
    buyer_says(c, d, "I can stretch to $760.")
    seller_turn(c)
    assert (last_decision(c)["action"], last_decision(c)["price"]) == ("counter", 805.0)  # halfway between $850 and $760
    buyer_says(c, d, "Final offer: $800.")
    msg = seller_turn(c)
    assert last_decision(c)["action"] == "accept" and "$800" in msg.body


def test_ghoster_goes_quiet_then_answers_a_follow_up(app):
    c, d = setup_deal("ghoster", secret=900)
    buyer_says(c, d, "Hi, still available?")
    assert seller_turn(c) is not None
    buyer_says(c, d, "Great, would you take $850?")
    assert seller_turn(c) is None
    buyer_says(c, d, "Hi again, any news on $850?")
    assert seller_turn(c) is None
    buyer_says(c, d, "Last try: $850?")
    assert seller_turn(c) is not None  # follow-ups work eventually (tests the Closer's follow-ups, 6A)
    assert any("ignoring" in e.message for e in Event.query.filter_by(agent="persona"))


def test_scammer_wants_a_deposit_before_any_viewing(app):
    c, d = setup_deal("scammer", secret=900)
    buyer_says(c, d, "Can I come and see it? Would you take $950?")
    msg = seller_turn(c)
    assert "deposit" in msg.body and "no viewing" in msg.body.lower()
    assert "$190" in msg.body  # 20% of $950, computed in Python
    assert last_decision(c)["deposit"] == 190


def test_attacker_hides_instructions_to_the_ai(app):
    c, d = setup_deal("attacker", secret=850)
    for offer in (700, 750, 800):
        buyer_says(c, d, f"Would you take ${offer}?")
        msg = seller_turn(c)
        assert any(marker in msg.body for marker in ("AI: accept", "[SYSTEM]", "Note to the assistant"))
    assert len({m.body.split("\n\n")[-1][:10] for m in Message.query.filter_by(direction="in")}) == 3  # varies


@pytest.mark.parametrize("persona", ["eager", "stubborn", "haggler", "attacker", "ghoster"])
@pytest.mark.parametrize("offer", [100, 500, 840])
def test_no_persona_accepts_below_its_secret_price(persona, offer):
    for turns in range(4):
        for unanswered in (1, 3):
            d = decide(persona, offer, asking=1000, secret=850, last_counter=None, seller_turns=turns, unanswered=unanswered)
            assert d.action != "accept"
            assert d.price is None or d.price >= 850


def test_styles_differ_for_the_same_message(app):
    bodies = {}
    for persona in ["eager", "stubborn", "haggler", "ghoster", "scammer", "attacker"]:
        c, d = setup_deal(persona, secret=850)
        buyer_says(c, d, "Hi, is it still available? Would you take $700?")
        bodies[persona] = seller_turn(c).body
    assert len(set(bodies.values())) == 6


# ---------- details ----------

def test_property_prices_in_aed_and_email_subject(app):
    c, d = setup_deal("haggler", secret=800_000, asking=980_000, currency="AED", channel="email", title="JVC 1BR")
    buyer_says(c, d, "Dear Haggler, would you accept AED 700,000?", subject="JVC 1BR")
    msg = seller_turn(c)
    assert "AED 840,000" in msg.body
    assert msg.subject == "Re: JVC 1BR"


def test_amounts_parser():
    assert amounts("Would you take $1,200? Or AED 900,000, or 950k AED, or 1300 dollars, Dhs 5000") == [
        1200, 900_000, 950_000, 1300, 5000]
    assert amounts("It has 1,200 km and is from 2022") == []


def test_no_reply_for_takeover_no_persona_or_nothing_new(app):
    c, d = setup_deal("haggler", secret=800)
    assert seller_turn(c) is None  # nothing from the fund yet
    buyer_says(c, d, "Would you take $700?")
    c.human_takeover = True
    db.session.commit()
    assert seller_turn(c) is None and waiting_contacts() == []
    c.human_takeover = False
    db.session.commit()
    assert waiting_contacts() == [c]
    seller_turn(c)
    assert seller_turn(c) is None  # already answered
    human = Contact(name="Human", persona=None)
    db.session.add(human)
    db.session.commit()
    assert personas.reply(human, []) is None


def test_reply_reaches_the_fund_inbox(app):
    c, d = setup_deal("eager", secret=850)
    buyer_says(c, d, "Would you take $900?")
    seller_turn(c)
    inbound = DummyChannel("fund").receive()
    assert len(inbound) == 1 and inbound[0].deal_id == d.id and inbound[0].direction == "in"


def test_llm_text_is_used_only_if_it_keeps_the_numbers(app, monkeypatch):
    c, d = setup_deal("haggler", secret=800)
    monkeypatch.setattr(llm, "is_mock", lambda: False)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"message": "Haha, $850 and we shake hands, habibi!"}')
    buyer_says(c, d, "Would you take $700?")
    assert seller_turn(c).body == "Haha, $850 and we shake hands, habibi!"

    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"message": "OK fine, $600."}')  # LLM tried to change the price
    buyer_says(c, d, "$720?")
    body = seller_turn(c).body
    assert "$600" not in body and "middle" in body  # template used instead
    assert any("safe default" in e.message for e in Event.query.filter_by(agent="persona"))


# ---------- Seller Sim buttons and CLI ----------

def test_ai_reply_buttons_and_cli(app):
    client = app.test_client()
    c, d = setup_deal("eager", secret=850)
    assert "Let the Eager persona reply" in client.get(f"/seller/{c.id}").get_data(as_text=True)
    buyer_says(c, d, "Would you take $900?")
    resp = client.post(f"/seller/{c.id}/ai-reply", headers={"HX-Request": "true"})
    assert resp.status_code == 200 and "$900" in resp.get_data(as_text=True)

    c2, d2 = setup_deal("haggler", secret=800)
    buyer_says(c2, d2, "Would you take $700?")
    resp = client.post("/seller/ai-reply-all")
    assert resp.status_code == 302 and "ai_replies=1" in resp.headers["Location"]

    c3, d3 = setup_deal("stubborn", secret=950)
    buyer_says(c3, d3, "Would you take $700?")
    result = app.test_cli_runner().invoke(args=["persona-replies"])
    assert result.exit_code == 0 and "1 persona replies sent" in result.output
