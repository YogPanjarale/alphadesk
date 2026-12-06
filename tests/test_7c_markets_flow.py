"""WP 7C: the markets flow end to end: news -> watcher -> suggestion -> simulator -> analyst review.
Done when: a suggestion appears and is tracked through to a result.

On the demo start (7B, the snapshot) the watcher suggests BUY crude oil and SELL natural gas. On the 30 s demo
clock crude oil is stopped out at sim day 2 (60 s), the Market analyst tightens the crude oil news rule right
away, and natural gas expires in profit at day 5 (150 s) with no playbook change."""
from datetime import timedelta

import pytest

from alphadesk import create_app, demo, markets_view, pipeline, rules, scheduler, simulator, workflow
from alphadesk.models import Criterion, Event, Suggestion, db
from alphadesk.rules import Verdict

MARKETS = ["market_data", "market_watcher", "simulator"]


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        demo.reset()
        yield app


@pytest.fixture
def clock(monkeypatch):
    """Move the simulator's clock: clock(65) = 65 s after the test started (sim day 2.2 on the demo clock)."""
    start = simulator._now()

    def move(seconds):
        monkeypatch.setattr(simulator, "_now", lambda: start + timedelta(seconds=seconds))

    return move


def runs():
    return [e.data for e in Event.query.filter_by(agent="workflow").order_by(Event.id)]


def by_asset(suggestions):
    return {s.asset: s for s in suggestions}


# ---------- the graph ----------

def test_markets_paths_are_in_the_graph(app):
    edges = {(s, t) for s, t, _ in workflow.definition()["edges"]}
    for pair in [("market_data", "market_watcher"), ("market_watcher", "simulator"), ("simulator", "market_analyst")]:
        assert pair in edges


def test_check_markets_runs_the_markets_path(app):
    new = pipeline.market_watch(ingest=False)
    assert {(s.side, s.asset) for s in new} == {("buy", "crude oil"), ("sell", "natural gas")}
    assert all(s.sim_status == "open" for s in new)  # each one opened in the simulator
    run = runs()[-1]
    assert run["mode"] == "markets" and run["path"] == MARKETS  # nothing closed yet: no analyst
    assert sorted(run["suggestion_ids"]) == sorted(s.id for s in new)


def test_track_with_nothing_closed_is_not_logged(app, clock):
    pipeline.market_watch(ingest=False)
    before = len(runs())
    clock(20)
    assert pipeline.track_markets() == {"closed": [], "changes": []}
    assert len(runs()) == before  # a heartbeat every 10 s would flood the activity feed


def test_track_without_open_positions_runs_no_graph(app):
    assert pipeline.track_markets() == {"closed": [], "changes": []} and runs() == []


# ---------- done when: a suggestion appears and is tracked through to a result ----------

def test_crude_oil_is_tracked_to_a_stop_and_the_analyst_tightens_the_rule(app, clock):
    crude = by_asset(pipeline.market_watch(ingest=False))["crude oil"]
    t = markets_view.trail(crude)
    assert not t["done"] and t["outcome"].startswith("⏳ Open")
    assert [s["node"] for s in t["steps"]][-2:] == ["simulator", "market_analyst"]

    clock(65)  # sim day 2
    result = pipeline.track_markets()
    assert [s.asset for s in result["closed"]] == ["crude oil"] and crude.sim_status == "stopped"
    assert runs()[-1]["mode"] == "track" and runs()[-1]["path"] == ["simulator", "market_analyst"]
    (change,) = result["changes"]
    assert (change.asset, change.trigger, change.version, change.threshold["min_move_pct"]) == \
        ("crude oil", "news_event", 2, 4.75)  # WP 10E: sized from the losing signal

    t = markets_view.trail(db.session.get(Suggestion, crude.id))
    assert t["done"] and "Stopped out" in t["outcome"] and "-273.15" in t["outcome"]
    nodes = [s["node"] for s in t["steps"]]
    assert nodes == ["market_data", "market_watcher", "rule_engine", "simulator", "human", "simulator",
                     "market_analyst"]
    assert t["steps"][-1]["title"] == "Market analyst changed the rule"
    assert t["steps"][-1]["new_criterion_id"] == change.id


def test_natural_gas_expires_in_profit_and_the_rule_stays(app, clock):
    gas = by_asset(pipeline.market_watch(ingest=False))["natural gas"]
    clock(65)
    pipeline.track_markets()  # crude oil closes; gas still open
    assert gas.sim_status == "open"
    clock(155)  # sim day 5
    result = pipeline.track_markets()
    assert [s.asset for s in result["closed"]] == ["natural gas"] and result["changes"] == []
    t = markets_view.trail(db.session.get(Suggestion, gas.id))
    assert t["done"] and "Expired" in t["outcome"] and gas.pnl > 0
    assert t["steps"][-1]["title"] == "Market analyst reviewed: no change"
    assert Criterion.query.filter_by(asset="natural gas", active=True).one().version == 1


def test_a_close_found_by_the_next_market_check_is_reviewed_too(app, clock):
    pipeline.market_watch(ingest=False)
    clock(65)
    pipeline.market_watch(ingest=False)  # the check re-marks first; crude oil closes inside the markets path
    run = runs()[-1]
    assert run["mode"] == "markets" and run["path"] == MARKETS + ["market_analyst"]
    assert run["criterion_ids"]  # the analyst tightened the crude oil rule


def test_take_or_skip_shows_on_the_trail(app):
    crude = by_asset(pipeline.market_watch(ingest=False))["crude oil"]
    app.test_client().post(f"/suggestions/{crude.id}/pick", data={"pick": "take"})
    step = next(s for s in markets_view.trail(crude)["steps"] if s["node"] == "human")
    assert step["title"] == "✓ You took it" and step["state"] == "done"


def test_blocked_trade_ends_the_trail(app, monkeypatch):
    monkeypatch.setattr(rules, "check", lambda action, payload: Verdict(
        allowed=action != "sim_trade", reasons=["test rule: no simulated trades today"]))
    for s in pipeline.market_watch(ingest=False):
        assert s.sim_status == "blocked"
        t = markets_view.trail(s)
        assert t["done"] and t["outcome"].startswith("⛔")
        assert t["steps"][3]["state"] == "blocked" and "no simulated trades today" in t["steps"][3]["detail"]


# ---------- pages, buttons, scheduler, CLI ----------

def test_check_button_shows_the_chain_and_follow_links(app):
    client = app.test_client()
    resp = client.post("/markets/check")
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Chain: Market feeds → Market watcher → Simulator" in page
    assert "Follow → result" in page


def test_follow_page_is_live_until_done(app, clock):
    crude = by_asset(pipeline.market_watch(ingest=False))["crude oil"]
    client = app.test_client()
    page = client.get(f"/markets/suggestions/{crude.id}").get_data(as_text=True)
    assert "Buy Crude Oil" in page and "Tracking: open" in page and 'hx-trigger="every 3s"' in page
    clock(65)
    client.post("/markets/positions/update", headers={"HX-Request": "true"})  # the button runs the track path
    part = client.get(f"/markets/suggestions/{crude.id}/trail").get_data(as_text=True)
    assert "Result: 🛑 Stopped out" in part and "Market analyst changed the rule" in part
    assert "every 3s" not in part  # finished: stops polling
    data = client.get(f"/markets/suggestions/{crude.id}.json").get_json()
    assert data["done"] and data["path"][-1] == "market_analyst" and data["sim_status"] == "stopped"
    assert client.get("/markets/suggestions/999").status_code == 404


def test_scheduler_sim_job_runs_the_track_path(app, clock):
    pipeline.market_watch(ingest=False)
    clock(65)
    scheduler.sim_job(app)
    assert runs()[-1]["path"] == ["simulator", "market_analyst"]


def test_watch_markets_follow(app, monkeypatch, clock):
    import time

    elapsed = [0]

    def fake_sleep(seconds):
        elapsed[0] += seconds
        clock(elapsed[0])

    monkeypatch.setattr(time, "sleep", fake_sleep)
    out = app.test_cli_runner().invoke(args=["watch-markets", "--no-fetch", "--follow"])
    assert out.exit_code == 0, out.output
    assert "2 new suggestion(s)" in out.output and "/markets/suggestions/" in out.output
    assert "closed: BUY crude oil -> stopped" in out.output and "closed: SELL natural gas -> expired" in out.output
    assert "playbook: crude oil news_event is now v2" in out.output
    assert out.output.rstrip().endswith("Every position has a result.")
