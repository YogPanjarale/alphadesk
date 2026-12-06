"""WP 4G: the workflow graph (nodes, edges, Cytoscape.js elements) and its per-node event panel."""
import pytest

from alphadesk import create_app, workflow_graph as wg
from alphadesk.models import Event, db, log

SPEC_AGENTS = {"scout", "appraiser", "portfolio_manager", "closer", "reader", "risk_agent", "market_analyst",
               "market_watcher"}  # SPEC §4, the 8 buyer-side agents
SPEC_COMPONENTS = {"guard", "rule_engine", "simulator", "scheduler"}  # SPEC §4 code components


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()  # empty database on purpose: the page must work before anything has run
        yield app


@pytest.fixture
def client(app):
    return app.test_client()


def test_definition_is_consistent():
    ids = [n.id for n in wg.NODES]
    assert len(ids) == len(set(ids)), "node ids must be unique"
    assert SPEC_AGENTS | SPEC_COMPONENTS | {"channel", "personas", "human"} <= set(ids)
    assert all(wg.NODE_BY_ID[a].kind == "agent" for a in SPEC_AGENTS)
    assert all(wg.NODE_BY_ID[c].kind == "code" for c in SPEC_COMPONENTS)
    assert all(n.kind in wg.KINDS and (n.lane is None or n.lane in wg.LANES) for n in wg.NODES)
    edge_ids = [e.id for e in wg.EDGES]
    assert len(edge_ids) == len(set(edge_ids))
    for e in wg.EDGES:
        assert e.source in wg.NODE_BY_ID and e.target in wg.NODE_BY_ID, e.id
    # every node is connected except the LLM gateway, which every agent uses
    linked = {e.source for e in wg.EDGES} | {e.target for e in wg.EDGES}
    assert set(ids) - linked <= {"llm"}


def test_seller_side_only_touches_the_channel():
    seller = {n.id for n in wg.NODES if n.lane == "lane_seller"}
    assert seller == {"personas", "seller_human"}
    for e in wg.EDGES:
        if e.source in seller or e.target in seller:
            assert {e.source, e.target} - seller == {"channel"}, e.id


def test_agent_names_map_to_nodes():
    assert wg.node_for_agent("scout") == "scout"
    assert wg.node_for_agent("plugin:car") == "plugins"
    assert wg.node_for_agent("persona") == "personas"
    assert wg.node_for_agent("human") == "human"
    assert wg.node_for_agent("pipeline") == "portfolio_manager"
    assert wg.node_for_agent("market_watcher") == "market_watcher"
    assert wg.node_for_agent("plugin") is None  # the prefix needs its colon
    assert wg.node_for_agent("nobody") is None


def test_built_status_is_read_from_the_stubs(tmp_path, monkeypatch):
    stub = tmp_path / "stub.py"
    stub.write_text("def a():\n    raise NotImplementedError('WP 9Z')\n\n"
                    "def b():\n    try:\n        pass\n    except NotImplementedError:\n        pass\n    return 1\n")
    monkeypatch.setattr(wg, "PACKAGE_DIR", tmp_path)
    wg._probe_built.cache_clear()
    try:
        def node(*fns):
            return wg.Node("x", "X", "code", None, (0, 0), "9Z", "", probes=tuple(("stub.py", f) for f in fns))
        assert wg.status(node("a")) == "not_built"
        assert wg.status(node("b")) == "built"
        assert wg.status(node("a", "b")) == "partial"
        assert wg.status(node()) == "built"
        assert "Not built yet" in wg.status_word(node("a"))
    finally:
        wg._probe_built.cache_clear()


def test_real_statuses():
    assert wg.status(wg.NODE_BY_ID["scout"]) == "built"
    assert wg.status(wg.NODE_BY_ID["closer"]) in ("partial", "built")  # next_message is WP 6A
    assert all(wg._probe_built(p, f) is not None for n in wg.NODES for p, f in n.probes), "a probe names a missing function"


def test_graph_json_has_every_node_and_valid_edges(client):
    r = client.get("/workflow/graph.json")
    assert r.status_code == 200
    els = r.get_json()["elements"]
    nodes = {n["data"]["id"]: n for n in els["nodes"]}
    for node in wg.NODES:
        assert node.id in nodes
        d = nodes[node.id]["data"]
        assert d["kind"] in wg.KINDS and d["label"] and d["kind_label"]
        assert d["status"] in ("built", "partial", "not_built")
        assert d["event_count"] == 0
        assert "position" in nodes[node.id]
        if node.lane:
            assert d["parent"] in nodes  # the lane box exists
    assert len(els["edges"]) == len(wg.EDGES)
    for e in els["edges"]:
        assert e["data"]["source"] in nodes and e["data"]["target"] in nodes


def test_graph_json_counts_events(app, client):
    log("scout", "Scan started")
    log("plugin:car", "Loaded 5 leads")
    log("plugin:property", "Loaded 7 leads")
    db.session.commit()
    nodes = {n["data"]["id"]: n["data"] for n in client.get("/workflow/graph.json").get_json()["elements"]["nodes"]}
    assert nodes["scout"]["event_count"] == 1
    assert nodes["plugins"]["event_count"] == 2
    assert nodes["closer"]["event_count"] == 0


def test_workflow_page_renders_on_empty_db(client):
    r = client.get("/workflow")
    assert r.status_code == 200
    html = r.data.decode()
    assert "cytoscape" in html and "/workflow/graph.json" in html
    assert "Built in work package" not in html  # the todo placeholder is gone
    for node in wg.NODES:
        assert f'data-node-id="{node.id}"' in html  # every node in the list, clickable
    for k in wg.KINDS.values():
        assert k["label"] in html  # legend in words


def test_node_panel_shows_a_fresh_event(app, client):
    r = client.get("/workflow/nodes/closer/events")
    assert r.status_code == 200 and b"No events yet" in r.data

    log("closer", "Drafted the opening message to Ahmed: offer USD 1,400", deal_id=None, offer=1400)
    log("scout", "Something the Closer panel must not show")
    db.session.commit()
    html = client.get("/workflow/nodes/closer/events").data.decode()
    assert "Drafted the opening message to Ahmed" in html
    assert "must not show" not in html
    assert "1 event in total" in html
    assert 'hx-trigger="every 3s"' in html  # the panel keeps itself fresh
    assert "Closer" in html and "3C" in html


def test_node_panel_prefix_names_and_limit(app, client):
    for i in range(30):
        log(f"plugin:{'car' if i % 2 else 'property'}", f"plugin event {i}")
    db.session.commit()
    html = client.get("/workflow/nodes/plugins/events?limit=5").data.decode()
    assert "plugin event 29" in html and "plugin event 24" not in html
    assert "30 events in total" in html


def test_node_panel_unknown_node_is_404(client):
    assert client.get("/workflow/nodes/nope/events").status_code == 404


def test_every_node_panel_renders(client):
    for node in wg.NODES:
        assert client.get(f"/workflow/nodes/{node.id}/events").status_code == 200, node.id


def test_unmapped_agent_names_are_reported(app, client):
    db.session.add(Event(agent="mystery_bot", message="hello"))
    db.session.commit()
    assert wg.event_counts()["_unmapped"] == {"mystery_bot": 1}
    assert b"mystery_bot" in client.get("/workflow").data
