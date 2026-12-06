"""WP 6C: the Market analyst reviews the simulator results and updates the playbook, with a change log.
Done when one playbook change is made with a written reason."""
import urllib.request
from datetime import date, timedelta

import pytest

from alphadesk import create_app, llm, scheduler, simulator
from alphadesk.agents import market_analyst
from alphadesk.agents.market_analyst import review_playbook
from alphadesk.agents.market_watcher import scan_markets
from alphadesk.market_data import PricePoint, ingest_all
from alphadesk.models import Criterion, Event, Suggestion, db, utcnow


class Clock:
    def __init__(self):
        self.t = utcnow()

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(simulator, "_now", c)
    return c


@pytest.fixture
def app(monkeypatch, clock):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("no network in tests"))
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


def snapshot_run(clock):
    """Snapshot market watch, then the demo clock runs 10 sim days: crude oil BUY is stopped out at sim day 2
    (-273.15 USD), natural gas SELL expires in profit (+635.81 USD). Synthetic replay P&L (R28)."""
    ingest_all()
    scan_markets()
    clock.advance(seconds=10 * 30)
    simulator.update_open_positions()


def rule(asset, trigger):
    return Criterion.query.filter_by(asset=asset, trigger=trigger).order_by(Criterion.version).all()


def analyst_events(kind):
    return [e for e in Event.query.filter_by(agent="market_analyst") if (e.data or {}).get("kind") == kind]


def llm_says(monkeypatch, changes):
    monkeypatch.setattr(market_analyst.llm, "chat_json", lambda *a, **k: {"changes": changes})


def closed_trades(c, pnls, asset="gold", side="buy"):
    for pnl in pnls:
        db.session.add(Suggestion(asset=asset, side=side, entry=100.0, criterion_id=c.id, pnl=pnl,
                                  sim_status="target_hit" if pnl > 0 else "stopped"))
    db.session.commit()


# ---------- the snapshot flow ----------

def test_snapshot_review_tightens_the_crude_oil_rule(app, clock):
    snapshot_run(clock)
    oil = rule("crude oil", "news_event")[0]
    assert oil.results_so_far == {"wins": 0, "losses": 1, "pnl": -273.15, "trades": 1}
    count = Criterion.query.count()

    made = review_playbook()

    assert len(made) == 1 and Criterion.query.count() == count + 1
    new = made[0]
    old, current = rule("crude oil", "news_event")
    assert current is new and old.id == oil.id
    assert (old.version, old.active, new.version, new.active) == (1, False, 2, True)
    assert old.threshold["min_move_pct"] == 0.5  # never edited in place
    # WP 10E: sized from the losing signal (+4.6%, 5.0x the typical move): confirm_x_vol can't go above 3.0,
    # so the smallest min_move_pct on its 0.25 grid above 4.6
    assert new.threshold == {**old.threshold, "min_move_pct": 4.75}
    assert new.results_so_far == {"wins": 0, "losses": 0, "pnl": 0.0, "trades": 0}
    assert "BUY crude oil was stopped out at sim day 2 (-273.15 USD)" in new.reason
    assert "1 closed simulated trade under v1: 0 won, 1 lost, P&L -273.15 USD" in new.reason
    assert "simulated replay" in new.reason
    # the winning natural gas rule is untouched
    assert [(c.version, c.active) for c in rule("natural gas", "news_event")] == [(1, True)]

    [change] = analyst_events("change")
    d = change.data
    assert (d["criterion_id"], d["new_criterion_id"], d["action"], d["source"]) == (old.id, new.id, "tighten", "mock")
    assert (d["old"], d["new"]) == ({"min_move_pct": 0.5}, {"min_move_pct": 4.75})
    assert d["evidence"]["losing_signals"][0]["confirm_x_vol"] == 5.0
    assert d["reason"] == new.reason and d["evidence"]["pnl"] == -273.15
    assert d["by_asset_side"] == [{"asset": "crude oil", "side": "buy", "trades": 1, "wins": 0, "losses": 1,
                                   "flat": 0, "pnl": -273.15}]

    assert review_playbook() == []  # v2 has no trades yet: no more evidence, no change
    assert len(analyst_events("change")) == 1


def test_no_closed_trades_means_no_review(app, clock, monkeypatch):
    ingest_all()
    scan_markets()  # positions are open, none closed
    monkeypatch.setattr(market_analyst.llm, "chat_json", lambda *a, **k: pytest.fail("no LLM call without evidence"))
    assert review_playbook() == []
    assert analyst_events("review")[-1].data["changes"] == 0


def test_the_watcher_uses_the_new_version(app, clock):
    snapshot_run(clock)
    new = review_playbook()[0]
    # +1.13% on 5 Dec with the OPEC headlines: v1 (0.5%) would fire, v2 (4.75%, WP 10E) doesn't.
    point = PricePoint(asset="crude oil", date=date(2026, 12, 5), price=79.6, source="test", interval="daily")
    db.session.add(point)
    db.session.commit()
    assert [s.asset for s in scan_markets()] == []
    assert any("needs +4.75%" in e.message for e in Event.query.filter_by(agent="market_watcher"))
    # +5.07%: v2 fires, and the suggestion is credited to the new version
    point.price = 82.7
    db.session.commit()
    [s] = scan_markets()
    assert (s.asset, s.side, s.criterion_id) == ("crude oil", "buy", new.id)
    assert f"news_event #{new.id}" in s.reason


# ---------- validation ----------

def test_bad_proposals_are_rejected_and_nothing_changes(app, clock, monkeypatch):
    snapshot_run(clock)
    oil, gas = rule("crude oil", "news_event")[0], rule("natural gas", "news_event")[0]
    gap = rule("all", "gap")[0]
    ok = "The trade was stopped out, ask for more."
    llm_says(monkeypatch, [
        {"criterion_id": oil.id, "action": "tighten", "key": "stop_x_vol", "reason": ok},  # not a filter key
        {"criterion_id": oil.id, "action": "tighten", "key": "up", "reason": ok},  # keyword lists: people only
        {"criterion_id": oil.id, "action": "buy_more", "key": None, "reason": ok},  # unknown action
    ])
    assert review_playbook() == []
    llm_says(monkeypatch, [
        {"criterion_id": oil.id, "action": "tighten", "key": "confirm_x_vol", "reason": " "},  # no written reason
        {"criterion_id": oil.id, "action": "deactivate", "reason": ok},  # 1 trade is not enough to switch off
        {"criterion_id": gas.id, "action": "tighten", "key": "confirm_x_vol", "reason": ok},  # it won
    ])
    assert review_playbook() == []
    llm_says(monkeypatch, [
        {"criterion_id": gas.id, "action": "loosen", "key": "confirm_x_vol", "reason": ok},  # 1 trade < 3
        {"criterion_id": gap.id, "action": "tighten", "key": "gap_pct", "reason": ok},  # no trades at all
        {"criterion_id": 999, "action": "tighten", "key": "confirm_x_vol", "reason": ok},  # no such rule
    ])
    assert review_playbook() == []
    oil.threshold = {**oil.threshold, "confirm_x_vol": 3.0}  # already at the top of the sane range
    db.session.commit()
    llm_says(monkeypatch, [{"criterion_id": oil.id, "action": "tighten", "key": "confirm_x_vol", "reason": ok}])
    assert review_playbook() == []
    rejected = [e.message for e in analyst_events("rejected")]
    assert len(rejected) == 10
    assert any("'stop_x_vol' is not a threshold" in m for m in rejected)
    assert any("unknown action 'buy_more'" in m for m in rejected)
    assert any("a written reason is required" in m for m in rejected)
    assert any("deactivating needs >= 3 closed trades" in m for m in rejected)
    assert any("loosening needs >= 3 closed trades" in m for m in rejected)
    assert any("tightening needs >= 1 closed trade and a loss" in m for m in rejected)
    assert any("outside the sane range" in m for m in rejected)
    assert all(c.version == 1 and c.active for c in Criterion.query.all())
    assert analyst_events("change") == []


def test_python_sets_the_number_and_one_change_per_rule(app, clock, monkeypatch):
    snapshot_run(clock)
    oil = rule("crude oil", "news_event")[0]
    llm_says(monkeypatch, [
        {"criterion_id": oil.id, "action": "tighten", "key": "min_move_pct", "value": 50, "reason": "Stopped out."
         " Demand a bigger move."},
        {"criterion_id": oil.id, "action": "tighten", "key": "confirm_x_vol", "reason": "And a second change."},
    ])
    [new] = review_playbook()
    assert new.threshold["min_move_pct"] == 4.75  # sized by Python from the losing signal (WP 10E); the LLM's "value" is ignored
    assert new.threshold["confirm_x_vol"] == 1.0
    assert "only one change per rule" in analyst_events("rejected")[0].message


def test_llm_failure_changes_nothing(app, clock, monkeypatch):
    snapshot_run(clock)

    def broken(*a, **k):
        raise llm.LLMError("timeout")

    monkeypatch.setattr(llm, "chat", broken)
    assert review_playbook() == []
    assert all(c.version == 1 and c.active for c in Criterion.query.all())
    assert analyst_events("review")[-1].data.get("failed") is True
    assert any("safe default" in e.message for e in Event.query.filter_by(agent="market_analyst"))


def test_losing_rule_is_switched_off_and_back_on(app, clock, monkeypatch):
    scan_markets()  # seeds the playbook (no prices: nothing suggested)
    gap = rule("all", "gap")[0]
    closed_trades(gap, [-100.0, -50.0, 20.0])
    [off] = review_playbook()  # mock: 3 trades, 1W/2L, -130 USD -> switch off
    assert (off.version, off.active, db.session.get(Criterion, gap.id).active) == (2, False, False)
    assert "switch it off" in off.reason and "3 closed simulated trades under v1" in off.reason
    assert gap.id not in [c.id for c in Criterion.query.filter_by(active=True)]
    assert off.id not in [c.id for c in Criterion.query.filter_by(active=True)]
    assert review_playbook() == []  # mock never switches back on by itself

    llm_says(monkeypatch, [{"criterion_id": off.id, "action": "reactivate", "reason": "Try it again, please."}])
    assert review_playbook() == []  # all versions together lost money
    assert "reactivating needs" in analyst_events("rejected")[-1].message
    closed_trades(gap, [300.0])
    [on] = review_playbook()
    assert (on.version, on.active, on.threshold) == (3, True, gap.threshold)


def test_winning_rule_can_be_loosened_with_enough_trades(app, clock, monkeypatch):
    scan_markets()
    move = rule("all", "price_move")[0]
    closed_trades(move, [200.0, 150.0, -40.0], asset="silver")
    llm_says(monkeypatch, [{"criterion_id": move.id, "action": "loosen", "key": "move_x_vol",
                            "reason": "Two of three momentum trades won in the simulator."}])
    [new] = review_playbook()
    assert new.threshold["move_x_vol"] == 2.5
    assert analyst_events("change")[0].data["by_asset_side"][0]["asset"] == "silver"


# ---------- page, route, scheduler ----------

def test_markets_page_shows_the_change_log(app, clock):
    client = app.test_client()
    client.post("/markets/check")
    page = client.get("/markets").get_data(as_text=True)
    assert "🧠 Review playbook now" in page and "No changes yet" in page
    assert "WP 6C" not in page  # the todo is gone
    clock.advance(seconds=10 * 30)
    resp = client.post("/markets/review")  # updates positions first, then reviews
    assert resp.status_code == 302 and "reviewed=1" in resp.headers["Location"]
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Playbook reviewed: 1 change" in page
    assert "Playbook change log" in page and "⬆ Tightened" in page and "🧪 mock" in page
    assert "min_move_pct: 0.5 → 4.75" in page and "v1 → " in page
    assert "was stopped out at sim day 2" in page and "simulated replay" in page
    assert "Simulated results v1:" in page and "Earlier versions" in page and "✎ Changed 1×" in page


def test_scheduler_job_runs_the_review(app, clock):
    snapshot_run(clock)
    assert len(scheduler.playbook_job(app)) == 1
    assert [c.version for c in rule("crude oil", "news_event")] == [1, 2]
