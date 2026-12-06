"""WP 7D: the live workflow view.
Done when: during a demo run the graph lights up step by step, and replay works.

The page side (Cytoscape classes, animation) is in static/workflow_live.js; these tests check what it is fed:
/workflow/state.json (node states, the events in order with the edge each came along, red attack edges, new
rule nodes) and /workflow/replay.json (one deal or suggestion, step by step)."""
from datetime import datetime, timedelta, timezone

import pytest

from alphadesk import create_app, demo, pipeline, trust, workflow_graph as wg, workflow_live as wl
from alphadesk.agents.personas import respond
from alphadesk.models import Contact, Deal, Event, Lead, db


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("ALPHADESK_VECTORS", "0")
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        demo.reset(scan=True)
        yield app


def planted(persona):
    return next(lead for lead in Lead.query.filter(Lead.contact_id.isnot(None))
                if db.session.get(Contact, lead.contact_id).persona == persona)


def run_deal(persona):
    """Pursue the persona's planted lead, approve the opening, let the seller answer, read the answer."""
    lead = planted(persona)
    deal, msg, _ = pipeline.start_deal(lead)
    trust.approve(msg)
    db.session.commit()
    respond(db.session.get(Contact, lead.contact_id))
    pipeline.negotiate_deal(db.session.get(Deal, deal.id))
    return deal


def later(seconds):
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


# ---------- done when: the graph lights up step by step ----------

def test_first_poll_starts_from_now(app):
    st = wl.state()
    assert st["events"] == [] and st["last_event_id"] == Event.query.count()
    assert set(st["nodes"]) == {n.id for n in wg.NODES}


def test_a_pursue_arrives_as_steps_in_order_with_their_edges(app):
    since = wl.state()["last_event_id"]
    pipeline.start_deal(planted("haggler"))
    events = wl.state(since=since)["events"]
    assert [e["id"] for e in events] == sorted(e["id"] for e in events) and all(e["id"] > since for e in events)
    nodes = [e["node"] for e in events if e["node"]]
    assert nodes.index("portfolio_manager") < nodes.index("closer") < nodes.index("human")
    edges = {e["edge"] for e in events}
    assert {"appraiser->portfolio_manager", "closer->human"} <= edges
    assert all(edge is None or edge in wl.EDGE_IDS for edge in edges)
    workflow_runs = [e for e in events if e["agent"] == "workflow"]
    assert workflow_runs and workflow_runs[0]["node"] is None  # the LangGraph run log isn't a node


def test_node_states_follow_the_clock(app):
    pipeline.start_deal(planted("haggler"))
    assert wl.state()["nodes"]["closer"]["state"] == "working"
    assert wl.state(now=later(20))["nodes"]["closer"]["state"] == "active"
    assert wl.state(now=later(wl.ALERT_S + 5))["nodes"]["closer"]["state"] == "idle"
    assert wl.state()["nodes"]["closer"]["count"] >= 1


def test_new_events_are_capped_to_the_latest(app):
    since = wl.state()["last_event_id"]
    for i in range(wl.MAX_NEW + 10):
        db.session.add(Event(agent="scout", message=f"step {i}", data={}))
    db.session.commit()
    events = wl.state(since=since)["events"]
    assert len(events) == wl.MAX_NEW and events[-1]["message"] == f"step {wl.MAX_NEW + 9}"


# ---------- red edges on caught attacks ----------

def test_scam_reply_draws_red_edges_and_the_block(app):
    since = wl.state()["last_event_id"]
    run_deal("scammer")
    st = wl.state(since=since)
    assert {"channel->guard", "guard->reader", "rulebook->rule_engine"} <= set(st["attacks"])
    assert st["nodes"]["guard"]["state"] in ("alert", "working") and st["nodes"]["reader"]["state"] in ("alert", "working")
    assert wl.state(now=later(30))["nodes"]["guard"]["state"] == "alert"  # stays "caught" after the burst
    caught = [e for e in st["events"] if e["attack"]]
    assert {e["node"] for e in caught} >= {"guard", "reader", "rule_engine"}
    assert next(e for e in caught if e["node"] == "guard")["attack_edges"] == ["channel->guard", "guard->reader"]
    persona_events = [e for e in st["events"] if e["node"] == "personas"]
    assert persona_events and not any(e["attack"] for e in persona_events)  # the seller side isn't a catch
    assert wl.state(now=later(wl.ALERT_S + 5))["attacks"] == {}


def test_attacker_injection_is_caught_on_the_message_path(app):
    since = wl.state()["last_event_id"]
    run_deal("attacker")
    st = wl.state(since=since)
    guard = next(e for e in st["events"] if e["node"] == "guard" and e["attack"])
    assert "injection" in guard["message"] and guard["attack_edges"] == ["channel->guard", "guard->reader"]


# ---------- a new link when a rule is written ----------

def test_rules_the_risk_agent_writes_become_new_nodes(app):
    assert wl.state()["rules"] == []  # the starting rulebook is the team's, not news
    run_deal("scammer")
    rules = wl.state()["rules"]
    assert rules and all(r["new"] and r["node"] == f"rule_{r['id']}" for r in rules)
    assert any("Never pay before viewing" in r["label"] for r in rules)
    assert not any(r["new"] for r in wl.state(now=later(wl.NEW_RULE_S + 5))["rules"])


# ---------- replay: follow one deal ----------

def test_replay_a_scam_deal_step_by_step(app):
    deal = run_deal("scammer")
    r = wl.replay(deal_id=deal.id)
    assert r["kind"] == "deal" and r["title"].startswith(f"Deal #{deal.id}")
    steps = r["steps"]
    assert [s["n"] for s in steps] == list(range(1, len(steps) + 1))
    nodes = [s["node"] for s in steps]
    for a, b in [("portfolio_manager", "closer"), ("closer", "channel"), ("channel", "guard"), ("guard", "reader"),
                 ("reader", "risk_agent"), ("risk_agent", "rule_engine")]:
        assert nodes.index(a) < nodes.index(b), (a, b)
    assert all(s["edge"] is None or s["edge"] in wl.EDGE_IDS for s in steps)
    assert next(s for s in steps if s["node"] == "risk_agent")["edge"] == "guard->risk_agent"
    assert any(s["attack"] and s["node"] == "rule_engine" for s in steps)


def test_replay_leaves_out_other_deals(app):
    scam = run_deal("scammer")
    other = run_deal("attacker")
    ids = {s["event_id"] for s in wl.replay(deal_id=scam.id)["steps"]}
    assert not ids & {e.id for e in Event.query.filter_by(deal_id=other.id)}


def test_replay_a_market_suggestion(app):
    (s, *_) = pipeline.market_watch(ingest=False)
    r = wl.replay(suggestion_id=s.id)
    assert r["kind"] == "suggestion" and [st["node"] for st in r["steps"]][:2] == ["market_data", "market_watcher"]
    assert r["steps"][1]["edge"] == "market_data->market_watcher"


def test_replay_not_found(app):
    assert wl.replay(deal_id=999) is None and wl.replay() is None
    assert app.test_client().get("/workflow/replay.json?deal=999").status_code == 404


# ---------- routes and pages ----------

def test_state_and_replay_routes(app):
    client = app.test_client()
    first = client.get("/workflow/state.json").get_json()
    deal = run_deal("scammer")
    st = client.get(f"/workflow/state.json?since={first['last_event_id']}").get_json()
    assert st["events"] and "channel->guard" in st["attacks"]
    r = client.get(f"/workflow/replay.json?deal={deal.id}").get_json()
    assert r["steps"] and r["steps"][0]["ts"].endswith("+00:00")


def test_workflow_page_has_the_live_bar_and_replay_choices(app):
    deal = run_deal("scammer")
    page = app.test_client().get(f"/workflow?deal={deal.id}").get_data(as_text=True)
    assert 'id="workflow-live-status"' in page and "workflow_live.js" in page and 'id="workflow-ticker"' in page
    assert f'value="deal:{deal.id}" selected' in page
    assert "Events logged under names no node claims" not in page  # workflow, demo, vectors, trust are mapped


def test_dashboard_has_the_compact_live_graph(app):
    page = app.test_client().get("/").get_data(as_text=True)
    assert 'id="workflow-compact"' in page and "AlphadeskLive.mountCompact" in page
    assert "4G + 7D" not in page  # the placeholder is gone


def test_live_script_is_served(app):
    resp = app.test_client().get("/static/workflow_live.js")
    assert resp.status_code == 200 and b"AlphadeskLive" in resp.data
    resp.close()


def test_every_langgraph_node_can_light_up(app):
    from alphadesk import workflow

    assert set(workflow.NODES) <= set(wg.NODE_BY_ID)
    assert wg.event_counts()["_unmapped"] == {}
