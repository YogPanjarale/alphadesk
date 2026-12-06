"""WP 7F: Dashboard v2. Done when: the dashboard alone tells the story of the day.

Under the live workflow graph the dashboard now has "Today so far" (a few lines: leads found, deals opened and how
they ended, what the guard caught, rules the Risk agent wrote, market ideas and their P&L, playbook changes),
quick Approve / Reject for drafts and looser rules, an inbox preview (unread first), the simulated markets P&L,
deal timelines (latest activity first) and the newest rule and playbook changes. It all refreshes by polling
/dashboard/today. The main test plays the demo day (mock, 7B start) and reads only the dashboard."""
import inspect
import re
from datetime import timedelta

import pytest

from alphadesk import create_app, dashboard as dash, demo, simulator
from alphadesk.models import Contact, Deal, Lead, Message, Rule, db


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("ALPHADESK_VECTORS", "0")
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        demo.reset()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


def planted(persona):
    return next(lead for lead in Lead.query.filter(Lead.contact_id.isnot(None))
                if db.session.get(Contact, lead.contact_id).persona == persona)


def pending(deal_id=None):
    q = Message.query.filter_by(direction="out", status="pending_approval")
    return (q.filter_by(deal_id=deal_id) if deal_id else q).all()


def negotiate(client, lead, rounds=6):
    """Pursue, then approve from the dashboard, let the seller's AI answer, read it, until the deal ends."""
    client.post(f"/leads/{lead.id}/pursue")
    deal = Deal.query.filter_by(lead_id=lead.id).one()
    for _ in range(rounds):
        for m in pending(deal.id):
            client.post(f"/messages/{m.id}/send", data={"next": "dashboard"})
        client.post(f"/seller/{lead.contact_id}/ai-reply")
        client.post(f"/deals/{deal.id}/read")
        db.session.expire_all()
        if deal.stage in ("agreed", "walked_away", "blocked"):
            break
    for m in pending(deal.id):
        client.post(f"/messages/{m.id}/send", data={"next": "dashboard"})
    return deal


def section(html, sid):
    """The text of one dashboard section (tags dropped, spaces squeezed, entities kept as they are)."""
    start = html.index(f'id="{sid}"')
    end = html.find("</section>", start)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html[start:end]))


def page(client):
    resp = client.get("/")
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


# ---------- done when: the dashboard alone tells the story of the day ----------

def test_the_demo_day_on_the_dashboard(client, monkeypatch):
    client.post("/scan")
    mac = negotiate(client, planted("haggler"))
    scam = negotiate(client, planted("scammer"))
    client.post(f"/leads/{planted('eager').id}/pursue")  # its opening waits for a person
    start = simulator._now()
    client.post("/markets/check")
    monkeypatch.setattr(simulator, "_now", lambda: start + timedelta(seconds=65))  # crude oil is stopped out
    client.post("/markets/positions/update")

    html = page(client)
    story = section(html, "story")
    assert "Scout found 112 leads, 6 🔥 urgent" in story
    assert "3 deals opened" in story and "agreed at $850" in story and "⛔ 1 deal blocked" in story
    assert "Guard flagged 1 seller message" in story and "2 headlines" in story and "never acted on" in story
    assert "Risk agent wrote 2 rules" in story and "Never pay before viewing" in story
    assert "2 market ideas" in story and "1 closed (0 won, 1 lost)" in story and "playbook changed 1 time" in story

    waiting = section(html, "approve-now")
    assert "Waiting for you (1)" in waiting and "Rashid Khan" in waiting and "walk-away AED 142,000" in waiting

    inbox = section(html, "inbox-preview")
    assert inbox.index("Daniel Costa") < inbox.index("Rashid Khan")  # threads with unread replies come first
    assert "⚠ scam" in inbox and "⏳ 1 waiting" in inbox

    markets = section(html, "markets-pnl")
    assert "Today's P&amp;L" in markets and "🛑 Stopped out · crude oil" in markets and "-273.15" in markets
    assert "Open (1)" in markets and "natural gas" in markets

    deals = section(html, "deal-timelines")
    assert deals.index(f"#{mac.id} ·") > deals.index(f"#{scam.id} ·")  # latest activity first
    assert "🤝 Agreed" in deals and "agreed at $850" in deals and "⛔ Blocked" in deals
    assert "Contacted" in deals and "Negotiating" in deals

    changes = section(html, "changes")
    assert "Never pay before viewing" in changes and "⬆ tightened" in changes and "confirm_x_vol 1.0 → 1.25" in changes
    assert "secret" not in html.lower()


def test_an_empty_day_says_where_to_start(client):
    html = page(client)
    assert "Nothing has happened yet today" in html and "Nothing waiting" in html
    assert "No seller threads yet" in html and "No open simulated trades" in html and "No deals yet" in html
    assert "Built in work package" not in html  # the 7F placeholder is gone


def test_the_section_polls_and_matches_the_page(client):
    client.post("/scan")
    part = client.get("/dashboard/today").get_data(as_text=True)
    assert 'hx-get="/dashboard/today"' in part and 'hx-trigger="every 5s"' in part
    assert section(part, "story") == section(page(client), "story")


# ---------- quick approvals ----------

def test_approve_and_reject_from_the_dashboard(client):
    client.post("/scan")
    client.post(f"/leads/{planted('haggler').id}/pursue")
    client.post(f"/leads/{planted('eager').id}/pursue")
    first, second = pending()
    assert f'data-quick-message="{first.id}"' in page(client)

    resp = client.post(f"/messages/{first.id}/send", data={"next": "dashboard"})
    assert resp.status_code == 302 and resp.headers["Location"].startswith("/?note=")
    assert resp.headers["Location"].endswith("#approve-now")
    assert db.session.get(Message, first.id).status == "sent"
    assert "✓ Approved and sent to the seller." in client.get(resp.headers["Location"]).get_data(as_text=True)

    resp = client.post(f"/approvals/messages/{second.id}/reject",
                       data={"next": "dashboard", "reason": "Rejected from the dashboard"})
    assert resp.headers["Location"].startswith("/?note=")
    assert db.session.get(Message, second.id).status == "rejected"
    assert "Nothing waiting" in page(client)


def test_the_approvals_page_still_comes_back_to_itself(client):
    client.post("/scan")
    client.post(f"/leads/{planted('haggler').id}/pursue")
    (msg,) = pending()
    resp = client.post(f"/approvals/messages/{msg.id}/reject", data={"reason": "no"})
    assert resp.headers["Location"].startswith("/approvals")


def test_a_looser_rule_can_be_approved_from_the_dashboard(client):
    rule = Rule(author="risk_agent", action="require_approval", status="pending_approval",
                reason="Looser: fresh listings may skip the check", condition={"field": "discount_pct", "op": ">", "value": 70})
    db.session.add(rule)
    db.session.commit()
    html = page(client)
    assert f'data-quick-rule="{rule.id}"' in html and "loosens a limit" in html
    resp = client.post(f"/approvals/rules/{rule.id}/approve", data={"next": "dashboard"})
    assert resp.headers["Location"].startswith("/?note=")
    assert db.session.get(Rule, rule.id).status == "active"


# ---------- the pieces ----------

def test_inbox_preview_puts_unread_first_and_counts(client, app):
    client.post("/scan")
    negotiate(client, planted("scammer"))       # Daniel: an unread reply
    client.post(f"/leads/{planted('eager').id}/pursue")  # Rashid: newest, but nothing to read
    with app.test_request_context():
        preview = dash.inbox_preview()
    names = [r["contact"].name for r in preview["rows"]]
    assert names[0] == "Daniel Costa" and "Rashid Khan" in names
    assert preview["unread"] >= 1 and preview["threads"] == 2 and preview["more"] == 0


def test_deal_timelines_show_the_stage_steps(client, app):
    client.post("/scan")
    deal = negotiate(client, planted("stubborn"))
    with app.test_request_context():
        (card,) = dash.deal_timelines()
    stages = [s["stage"] for s in card["steps"]]
    assert stages[0] == "found" and stages[-1] == "walked_away" == deal.stage


def test_markets_pnl_matches_the_simulator(client, monkeypatch):
    start = simulator._now()
    client.post("/markets/check")
    monkeypatch.setattr(simulator, "_now", lambda: start + timedelta(seconds=65))
    client.post("/markets/positions/update")
    pnl, sim = dash.markets_pnl(), simulator.summary()
    assert pnl["day_pnl"] == sim["day_pnl"] and pnl["total_pnl"] == sim["total_pnl"]
    assert [r["s"].asset for r in pnl["closed"]] == ["crude oil"] and len(pnl["open"]) == 1


def test_story_counts_only_today(client, app):
    client.post("/scan")
    for lead in Lead.query:
        lead.first_seen -= timedelta(days=2)
    db.session.commit()
    with app.test_request_context():
        assert not any("Scout found" in line["text"] for line in dash.story())


def test_short_cuts_at_a_whole_word():
    assert dash._short("MacBook Pro 14 M4 Max, 36GB RAM, 1TB SSD", 30) == "MacBook Pro 14 M4 Max, 36GB…"
    assert dash._short("short", 30) == "short"
    assert dash._rule_title("Never pay before viewing: a seller who asks") == "Never pay before viewing"


def test_the_dashboard_never_reads_the_secret_price():
    assert "secret_min_price" not in inspect.getsource(dash)
