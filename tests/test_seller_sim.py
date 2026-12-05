"""WP 2D: Seller Sim shell (contact list, thread view, a human can reply)."""
import pytest

from alphadesk import create_app
from alphadesk.channel import DummyChannel
from alphadesk.models import Contact, Message, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        db.session.add_all([
            Contact(name="Ahmed", persona="haggler", channel="whatsapp", address="+971 50 111 2222", secret_min_price=1300),
            Contact(name="Sara", persona="stubborn", channel="email", address="sara@example.com"),
        ])
        db.session.commit()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


def fund_sends(contact_id, body, subject=None, deal_id=None):
    DummyChannel("fund").send(Message(contact_id=contact_id, body=body, subject=subject, deal_id=deal_id))


def test_contact_list_shows_sellers_and_unread(client):
    fund_sends(1, "Hi Ahmed, is the MacBook still available?")
    html = client.get("/seller/contacts/list").get_data(as_text=True)
    assert "Ahmed" in html and "Sara" in html
    assert "1 new" in html and "MacBook still available" in html
    assert "/seller/" in client.get("/seller/").get_data(as_text=True)  # page loads and polls the partial


def test_teammate_reads_and_answers_as_seller(client, app):
    """PLAN.md 'done when': a teammate can read and answer a message as a seller."""
    fund_sends(1, "Hi Ahmed, would you take $900?", deal_id=None)

    page = client.get("/seller/1").get_data(as_text=True)
    assert "would you take $900?" in page
    assert "Secret lowest price: 1,300" in page  # seller-side only

    resp = client.post("/seller/1/reply", data={"body": "Lowest I can do is $1,300."})
    assert resp.status_code == 302

    inbound = DummyChannel("fund").receive()
    assert [m.body for m in inbound] == ["Lowest I can do is $1,300."]
    assert inbound[0].direction == "in" and inbound[0].contact_id == 1 and inbound[0].status == "sent"
    assert "Lowest I can do is $1,300." in client.get("/seller/1/messages").get_data(as_text=True)


def test_opening_the_thread_marks_fund_messages_read(client):
    fund_sends(1, "Hello")
    client.get("/seller/1")
    assert Message.query.filter_by(direction="out", read=False).count() == 0
    assert "1 new" not in client.get("/seller/contacts/list").get_data(as_text=True)


def test_htmx_reply_returns_the_thread_partial(client):
    resp = client.post("/seller/1/reply", data={"body": "Still available!"}, headers={"HX-Request": "true"})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Still available!" in html and "<html" not in html


def test_email_reply_gets_a_re_subject_and_keeps_the_deal(client, app):
    with app.app_context():
        from alphadesk.models import Deal, Lead
        lead = Lead(asset_type="car", title="Land Cruiser", asking_price=150000, currency="AED")
        db.session.add(lead)
        db.session.flush()
        deal = Deal(lead_id=lead.id, contact_id=2)
        db.session.add(deal)
        db.session.commit()
        deal_id = deal.id
    fund_sends(2, "Is the Land Cruiser available?", subject="Land Cruiser GXR 2022", deal_id=deal_id)

    page = client.get("/seller/2").get_data(as_text=True)
    assert 'value="Re: Land Cruiser GXR 2022"' in page

    client.post("/seller/2/reply", data={"body": "Yes, come and see it.", "subject": ""})
    reply = DummyChannel("fund").receive()[0]
    assert reply.subject == "Re: Land Cruiser GXR 2022"
    assert reply.deal_id == deal_id


def test_empty_reply_is_rejected(client):
    assert client.post("/seller/1/reply", data={"body": "   "}).status_code == 400
    assert Message.query.count() == 0


def test_seller_text_is_escaped(client):
    client.post("/seller/1/reply", data={"body": "<script>alert('x')</script>"})
    html = client.get("/seller/1").get_data(as_text=True)
    assert "<script>alert" not in html and "&lt;script&gt;" in html


def test_add_contact(client):
    resp = client.post("/seller/contacts", data={"name": "Omar", "channel": "email", "persona": "scammer",
                                                 "secret_min_price": "900"})
    assert resp.status_code == 302
    omar = Contact.query.filter_by(name="Omar").one()
    assert omar.address == "omar@example.com" and omar.persona == "scammer" and omar.secret_min_price == 900


@pytest.mark.parametrize("form", [
    {"name": "", "channel": "email"},
    {"name": "X", "channel": "sms"},
    {"name": "X", "channel": "email", "persona": "pirate"},
    {"name": "X", "channel": "email", "secret_min_price": "cheap"},
])
def test_add_contact_rejects_bad_input(client, form):
    resp = client.post("/seller/contacts", data=form)
    assert resp.status_code == 302 and "error=" in resp.headers["Location"]
    assert Contact.query.count() == 2


def test_unknown_contact_is_404(client):
    assert client.get("/seller/99").status_code == 404
    assert client.post("/seller/99/reply", data={"body": "hi"}).status_code == 404
