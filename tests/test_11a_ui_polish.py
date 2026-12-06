"""WP 11A: UI polish across all pages. Done when: clean enough to screenshot.

What is checked here:
1. The display filters (fund/display.py): local time instead of UTC (R54), money, plain words, asset names.
2. R43: the lead page shows each comparable's citation and how it was found, and the comparables graph also draws
   the comparables found only by vector search.
3. The dashboard's "Top leads" use the same order as the morning brief.
4. A sweep of every page on the demo day: each loads, has no todo() placeholder and no raw "None".
"""
import re
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from alphadesk import create_app, demo, pipeline
from alphadesk.fund import _ranked_leads, with_vector_comparables
from alphadesk.fund import display
from alphadesk.models import Deal, Lead, db


@pytest.fixture(scope="module")
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        demo.reset()
        pipeline.morning_scan()
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


# ---------- 1. display filters ----------

def test_localtime_reads_stored_naive_times_as_utc():
    stored = datetime(2026, 12, 7, 10, 5)  # models.utcnow() writes naive UTC
    expected = stored.replace(tzinfo=timezone.utc).astimezone().strftime("%d %b %H:%M")
    assert display.localtime(stored) == expected
    assert display.localtime(stored.isoformat()) == expected  # ISO strings from JSON too
    assert display.localtime(stored, "%H:%M") == expected[-5:]
    assert display.localtime(None) == "" and display.localtime("not a time") == "not a time"
    assert display.localtime(date(2026, 12, 7), "%d %b") == "07 Dec"


def test_tz_label_is_an_offset():
    assert re.fullmatch(r"UTC[+-]\d\d:\d\d", display.tz_label())


def test_money_words_and_asset_names():
    assert display.money(1250, "USD") == "$1,250"
    assert display.money(540000, "AED") == "AED 540,000"
    assert display.money(-273.15, "USD", 2) == "-$273.15"
    assert display.money(None) == "—"
    assert display.words("upfront_payment") == "upfront payment"
    assert display.words(["seller_flags", "walk_away"]) == "seller flags, walk away"
    assert display.asset_name("natural gas") == "Natural gas"
    assert display.startingwith("Risk review: ok", "Risk review") and not display.startingwith(None, "x")


def test_every_layout_says_times_are_local(client):
    assert "Times are local (UTC" in client.get("/").get_data(as_text=True)
    assert "times are local (UTC" in client.get("/seller/").get_data(as_text=True)


# ---------- 2. R43: citations and vector-only comparables ----------

def test_lead_page_shows_citations_and_how_each_comparable_was_found(client):
    html = client.get("/leads/4").get_data(as_text=True)
    assert "Found by" in html and "Citation" in html
    assert 'data-citation="lead:' in html
    assert "🕸 graph + 🧭 vector" in html or "🧭 vector search" in html


def test_graph_gets_the_comparables_only_vector_search_found():
    data = {"elements": {"nodes": [{"data": {"id": "lead:1", "lead_id": 1, "is_target": True}},
                                   {"data": {"id": "lead:2", "lead_id": 2}}], "edges": []}}
    valuation = SimpleNamespace(comparables=[
        {"lead_id": 2, "price": 900, "similarity": 0.9},                       # already in the graph
        {"lead_id": 3, "price": 950, "similarity": 0.8, "title": "Only in vectors", "citation": "lead:3"},
        {"lead_id": 4, "price": None, "similarity": 0.7}])                      # no price: can't be drawn
    out = with_vector_comparables(data, SimpleNamespace(id=1), valuation)
    added = [n["data"] for n in out["elements"]["nodes"] if n["data"].get("via") == "vector"]
    assert [(n["lead_id"], n["price"], n["citation"]) for n in added] == [(3, 950, "lead:3")]
    [edge] = out["elements"]["edges"]
    assert (edge["data"]["source"], edge["data"]["target"], edge["data"]["weight"]) == ("lead:1", "lead:3", 0.8)
    assert with_vector_comparables({}, SimpleNamespace(id=9), None) == {"elements": {"nodes": [], "edges": []}}


def test_graph_json_still_loads(client):
    data = client.get("/leads/4/graph.json").get_json()
    assert any(n["data"].get("is_target") for n in data["elements"]["nodes"])


# ---------- 3. top leads ----------

def test_dashboard_top_leads_follow_the_brief_order(app, client):
    html = client.get("/").get_data(as_text=True)
    shown = [int(i) for i in re.findall(r'data-top-lead="(\d+)"', html)]
    assert shown, "the dashboard shows top leads after a scan"
    with app.app_context():
        groups, _ = _ranked_leads()
    assert shown == [lead.id for lead in groups["new"]][:len(shown)]
    assert "🔥 Urgent" in html  # a word, not colour alone


# ---------- 4. every page ----------

def _pages(app):
    with app.app_context():
        lead = Lead.query.order_by(Lead.id).first()
        deal = Deal.query.order_by(Deal.id).first()
    pages = ["/", "/brief", "/inbox", "/approvals", "/deals", "/markets", "/workflow", "/rulebook",
             "/rulebook/decisions", "/settings", "/seller/", f"/leads/{lead.id}"]
    if deal:
        pages.append(f"/deals/{deal.id}")
    return pages


def test_every_page_loads_clean(app, client):
    for path in _pages(app):
        resp = client.get(path)
        assert resp.status_code == 200, path
        html = resp.get_data(as_text=True)
        assert "Built in work package" not in html, path  # no todo() placeholder left
        assert not re.search(r">\s*None\s*<", html), path  # no raw None on screen
