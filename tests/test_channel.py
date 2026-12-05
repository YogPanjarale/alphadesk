"""WP 2C: the message channel and DummyChannel."""
import pytest

from alphadesk import create_app
from alphadesk.channel import Channel, DummyChannel
from alphadesk.models import Contact, Event, Message, db


@pytest.fixture
def ctx():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        contact = Contact(name="Ahmed", persona="haggler", channel="whatsapp", address="+971500000000")
        db.session.add(contact)
        db.session.commit()
        yield contact


def test_dummy_channel_matches_the_interface():
    channel: Channel = DummyChannel()
    assert callable(channel.send) and callable(channel.receive)


def test_fund_message_is_received_by_the_seller_side(ctx):
    fund, seller = DummyChannel("fund"), DummyChannel("seller")
    msg = Message(contact_id=ctx.id, direction="out", subject="MacBook Pro 14", body="Hi Ahmed, is the MacBook still available?")
    fund.send(msg)

    got = seller.receive()
    assert [m.id for m in got] == [msg.id]
    assert got[0].body == "Hi Ahmed, is the MacBook still available?"
    assert got[0].status == "sent" and got[0].direction == "out"
    assert got[0].channel == "whatsapp"  # taken from the contact
    assert fund.receive() == []  # a side never receives its own messages


def test_seller_reply_is_received_by_the_fund_side(ctx):
    fund, seller = DummyChannel("fund"), DummyChannel("seller")
    fund.send(Message(contact_id=ctx.id, direction="out", body="Would you take $900?"))
    reply = Message(contact_id=ctx.id, direction="in", body="Lowest is $1,300.")
    seller.send(reply)

    inbound = fund.receive()
    assert [m.body for m in inbound] == ["Lowest is $1,300."]
    assert inbound[0].direction == "in" and inbound[0].read is False


def test_receive_since_id_only_returns_newer_messages(ctx):
    fund, seller = DummyChannel("fund"), DummyChannel("seller")
    first = Message(contact_id=ctx.id, body="one")
    second = Message(contact_id=ctx.id, body="two")
    fund.send(first)
    fund.send(second)
    assert [m.body for m in seller.receive(since_id=first.id)] == ["two"]
    assert seller.receive(since_id=second.id) == []


def test_drafts_and_pending_messages_are_not_delivered(ctx):
    db.session.add(Message(contact_id=ctx.id, direction="out", body="draft", status="draft"))
    db.session.add(Message(contact_id=ctx.id, direction="out", body="waiting", status="pending_approval"))
    db.session.commit()
    assert DummyChannel("seller").receive() == []


def test_sending_an_approved_draft(ctx):
    draft = Message(contact_id=ctx.id, direction="out", body="Opening offer: $800", status="pending_approval")
    db.session.add(draft)
    db.session.commit()
    DummyChannel("fund").send(draft)  # what Approve will do (WP 4D)
    assert db.session.get(Message, draft.id).status == "sent"
    assert DummyChannel("seller").receive()[0].id == draft.id


def test_send_is_logged(ctx):
    msg = Message(contact_id=ctx.id, body="Hello")
    DummyChannel("fund").send(msg)
    event = Event.query.filter_by(agent="channel").one()
    assert event.data["message_id"] == msg.id and "Ahmed" in event.message


@pytest.mark.parametrize("bad, error", [
    (dict(body="no contact"), "contact_id"),
    (dict(contact_id=999, body="unknown contact"), "no contact"),
    (dict(contact_id="CONTACT", body="   "), "body"),
    (dict(contact_id="CONTACT", body="already sent", status="sent"), "already sent"),
    (dict(contact_id="CONTACT", body="wrong way", direction="in"), "can only send"),
])
def test_send_rejects_bad_messages(ctx, bad, error):
    if bad.get("contact_id") == "CONTACT":
        bad = {**bad, "contact_id": ctx.id}
    with pytest.raises(ValueError, match=error):
        DummyChannel("fund").send(Message(**bad))
    assert Message.query.filter_by(status="sent").count() == 0


def test_unknown_side_is_rejected():
    with pytest.raises(ValueError):
        DummyChannel("buyer")
