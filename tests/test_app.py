"""Skeleton tests: the app starts, the tables exist, every page loads. Must pass on main."""
import pytest

from alphadesk import create_app
from alphadesk.config import DEFAULT_SETTINGS
from alphadesk.models import Contact, Lead, Message, Setting, db


@pytest.fixture
def client():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        for k, v in DEFAULT_SETTINGS.items():
            db.session.add(Setting(key=k, value=v))
        c = Contact(name="Ahmed", persona="haggler", address="ahmed@example.com", secret_min_price=1300)
        db.session.add(c)
        db.session.flush()
        db.session.add(Lead(asset_type="electronics", title="MacBook Pro 14", asking_price=1000, urgent=True, contact_id=c.id))
        db.session.add(Message(contact_id=c.id, direction="in", body="Hi, still available.", status="sent"))
        db.session.commit()
        yield app.test_client()


@pytest.mark.parametrize("url", ["/", "/brief", "/workflow", "/leads/1", "/inbox", "/inbox/threads", "/approvals", "/deals",
                                 "/markets", "/rulebook", "/settings", "/seller/", "/seller/1"])
def test_pages_load(client, url):
    assert client.get(url).status_code == 200


def test_brief_and_dashboard_show_lead(client):
    assert b"MacBook Pro 14" in client.get("/brief").data
    assert b"MacBook Pro 14" in client.get("/").data


def test_inbox_partial_shows_thread(client):
    assert b"Ahmed" in client.get("/inbox/threads").data
