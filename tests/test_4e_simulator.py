"""WP 4E: the simulator records suggestions at the live price and tracks target, stop and expiry; P&L.
Done when the Markets page shows open and closed simulated trades."""
import urllib.request
from datetime import date, timedelta

import pytest

from alphadesk import create_app, scheduler, simulator
from alphadesk.agents.market_watcher import scan_markets
from alphadesk.market_data import PricePoint, ingest_all
from alphadesk.models import Criterion, Event, Setting, Suggestion, db, utcnow

ENTRY_DAY = date(2026, 12, 4)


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


def add_prices(asset, values, end=ENTRY_DAY, source="snapshot"):
    for i, v in enumerate(values):
        db.session.add(PricePoint(asset=asset, date=end - timedelta(days=len(values) - 1 - i), price=v,
                                  source=source, interval="daily"))
    db.session.commit()


def add_price_after(asset, price, days=1):
    db.session.add(PricePoint(asset=asset, date=ENTRY_DAY + timedelta(days=days), price=price, source="alphavantage",
                              interval="daily"))
    db.session.commit()


def suggest(clock, asset="gold", side="buy", entry=100.0, target=110.0, stop=95.0, days=5, record=True):
    s = Suggestion(asset=asset, side=side, entry=entry, target=target, stop=stop, created_at=clock(),
                   expiry=clock() + timedelta(days=days), confidence=0.6, reason="test")
    db.session.add(s)
    db.session.flush()
    if record:
        simulator.record(s)
    db.session.commit()
    return s


def sim_events(kind):
    return [e for e in Event.query.filter_by(agent="simulator") if (e.data or {}).get("kind") == kind]


# ---------- record ----------

def test_snapshot_suggestions_are_recorded_at_the_live_price(app):
    ingest_all()
    found = {s.asset: s for s in scan_markets()}
    assert set(found) == {"crude oil", "natural gas"}
    opened = {e.data["suggestion_id"]: e.data for e in sim_events("open")}
    oil = found["crude oil"]
    assert oil.sim_status == "open" and oil.entry == 78.71
    assert opened[oil.id]["stake"] == 10_000  # 10% of the $100,000 simulator cash
    assert opened[oil.id]["quantity"] == pytest.approx(10_000 / 78.71, rel=1e-6)
    assert opened[oil.id]["price_date"] == "2026-12-04"


def test_recording_twice_does_not_double_open(app, clock):
    add_prices("gold", [100] * 6)
    s = suggest(clock)
    simulator.record(s)
    simulator.record(s)
    assert len(sim_events("open")) == 1 and s.sim_status == "open"


def test_entry_moves_to_the_live_price_and_levels_follow(app, clock):
    add_prices("gold", [100] * 5 + [102])
    s = suggest(clock, entry=100.0, target=110.0, stop=95.0)
    assert (s.entry, s.target, s.stop) == (102, 112.2, 96.9)


# ---------- closing ----------

def test_position_closes_at_target(app, clock):
    add_prices("gold", [100] * 6)
    c = Criterion(asset="gold", trigger="price_move", threshold={}, results_so_far={"wins": 0, "losses": 0, "pnl": 0.0})
    db.session.add(c)
    db.session.flush()
    s = suggest(clock, record=False)
    s.criterion_id = c.id
    simulator.record(s)
    db.session.commit()
    add_price_after("gold", 111.0)  # a newer real price beyond the target
    simulator.update_open_positions()
    assert s.sim_status == "target_hit"
    assert s.pnl == round((111.0 - 100.0) * 100.0, 2) == 1_100.0  # 100 units of $100
    assert c.results_so_far == {"wins": 1, "losses": 0, "pnl": 1_100.0, "trades": 1}
    assert any("Target hit" in e.message for e in sim_events("close"))


def test_sell_position_is_stopped(app, clock):
    add_prices("silver", [50.0] * 6)
    s = suggest(clock, asset="silver", side="sell", entry=50.0, target=45.0, stop=52.0)
    add_price_after("silver", 51.0, days=1)  # adverse but inside the stop
    add_price_after("silver", 53.0, days=2)  # through the stop: closes at the observed price
    add_price_after("silver", 40.0, days=3)  # too late, already stopped
    simulator.update_open_positions()
    assert s.sim_status == "stopped"
    assert s.pnl == round((50.0 - 53.0) * 200, 2) == -600.0
    assert sim_events("close")[0].data["exit"] == 53.0


def test_position_expires_on_the_demo_clock(app, clock):
    add_prices("gold", [100, 101, 100, 101, 100, 100])  # replay stays well inside target and stop
    s = suggest(clock, target=150.0, stop=50.0, days=5)
    clock.advance(seconds=4.5 * 30)
    simulator.update_open_positions()
    assert s.sim_status == "open" and s.pnl == 0.0  # sim day 4 of the replay: 100 -> 100
    clock.advance(seconds=0.6 * 30)  # 5.1 simulated days
    simulator.update_open_positions()
    assert s.sim_status == "expired" and s.pnl == 0.0
    assert "Expired" in sim_events("close")[0].message


def test_expiry_on_real_days_when_the_demo_clock_is_off(app, clock):
    db.session.add(Setting(key="demo_clock_seconds_per_day", value=86_400))
    add_prices("gold", [100, 90, 80, 100, 120, 100])  # no replay on real time
    s = suggest(clock, target=110.0, stop=95.0, days=5)
    clock.advance(hours=1)
    simulator.update_open_positions()
    assert s.sim_status == "open"
    clock.advance(days=5)
    simulator.update_open_positions()
    assert s.sim_status == "expired"


def test_replay_moves_open_positions_and_marks_pnl(app, clock):
    add_prices("gold", [100, 102, 104, 103, 105, 100])
    s = suggest(clock, target=200.0, stop=10.0)
    clock.advance(seconds=2 * 30 + 1)  # sim day 2 -> 100 x 104 / 100
    simulator.update_open_positions()
    assert s.sim_status == "open" and s.pnl == 400.0  # 100 units, +4
    row = simulator.summary()["open"][0]
    assert (row["mark"], row["kind"]) == (104.0, "replay")


def test_open_suggestions_made_before_the_simulator_are_recorded(app, clock):
    add_prices("gold", [100] * 6)
    s = suggest(clock, record=False)
    simulator.update_open_positions()
    assert len(sim_events("open")) == 1 and s.sim_status == "open"


# ---------- limits ----------

def test_daily_loss_stop_blocks_new_positions(app, clock):
    add_prices("gold", [100] * 6)
    db.session.add(Suggestion(asset="silver", side="buy", entry=1, pnl=-3_000, sim_status="stopped",
                              created_at=clock()))
    s = suggest(clock)
    assert s.sim_status == "blocked" and sim_events("open") == []
    assert any("loss stop" in e.message for e in sim_events("blocked"))
    simulator.update_open_positions()
    assert s.sim_status == "blocked"  # never tracked
    assert simulator.summary()["loss_stop_hit"]


def test_unrealised_losses_count_towards_the_loss_stop(app, clock):
    add_prices("gold", [100] * 6)
    old = suggest(clock, target=200.0, stop=1.0)
    old.pnl = -3_100.0  # latest mark of an open position
    db.session.commit()
    assert suggest(clock).sim_status == "blocked"


def test_no_cash_left_blocks_new_positions(app, clock):
    add_prices("gold", [100] * 6)
    for _ in range(10):  # 10 x $10,000 = all the cash
        suggest(clock)
    eleventh = suggest(clock)
    assert eleventh.sim_status == "blocked"
    assert simulator.summary()["cash"] == 0


# ---------- page, partial, scheduler ----------

def test_markets_page_shows_open_and_closed_trades(app, clock):
    client = app.test_client()
    client.post("/markets/check")  # snapshot: BUY crude oil, SELL natural gas
    oil = Suggestion.query.filter_by(asset="crude oil").one()
    client.post(f"/suggestions/{oil.id}/pick", data={"pick": "skip"})
    add_price_after("crude oil", 85.0)  # crude oil hits its target on a real price
    resp = client.post("/markets/positions/update")
    assert resp.status_code == 302 and "updated=1" in resp.headers["Location"]
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert page.count("Positions updated") == 1
    assert "Open trades (1)" in page and "Closed trades (1)" in page
    assert "🎯 Target hit" in page and "⏳ Open" in page and "Win rate" in page and "100%" in page
    assert "✗ Skipped (1)" in page and "Positions updated: 1 trade closed" in page
    assert "Market analyst" in page  # the 6C todo remains, the 4E one is gone
    assert "Simulator P&amp;L for each suggestion" not in page
    partial = client.get("/markets/positions").get_data(as_text=True)
    assert 'id="simulator"' in partial and "every 5s" in partial
    htmx = client.post("/markets/positions/update", headers={"HX-Request": "true"})
    assert htmx.status_code == 200 and "Positions updated: 0 trades closed" in htmx.get_data(as_text=True)


def test_a_closed_price_point_is_not_suggested_again(app, clock):
    client = app.test_client()
    client.post("/markets/check")
    clock.advance(seconds=10 * 30)  # everything expires on the demo clock
    simulator.update_open_positions()
    assert Suggestion.query.filter_by(sim_status="open").count() == 0
    assert "checked=0" in client.post("/markets/check").headers["Location"]


def test_scheduler_job_updates_positions(app, clock):
    add_prices("gold", [100] * 6)
    s = suggest(clock)
    add_price_after("gold", 90.0)
    assert scheduler.start(app) is None  # never started in tests
    scheduler.sim_job(app)
    assert db.session.get(Suggestion, s.id).sim_status == "stopped"
