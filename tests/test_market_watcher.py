"""WP 3E: Market watcher v1 with a hand-written starting playbook and suggestion cards.
Done when suggestions are created from the stored news and prices."""
import urllib.request
from datetime import date, datetime, timedelta

import pytest

from alphadesk import create_app, guard, llm
from alphadesk.agents import market_watcher
from alphadesk.agents.market_watcher import asset_summary, scan_markets, seed_playbook
from alphadesk.market_data import NewsItem, PricePoint, ingest_all
from alphadesk.models import Criterion, Event, Setting, Suggestion, db


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("no network in tests"))
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


def snapshot_suggestions():
    ingest_all()  # mock mode: data/snapshots/markets.json
    return {s.asset: s for s in scan_markets()}


def add_prices(asset, values, start=date(2026, 11, 1), interval="daily"):
    for i, v in enumerate(values):
        db.session.add(PricePoint(asset=asset, date=start + timedelta(days=i), price=v, source="snapshot",
                                  interval=interval))


def add_news(asset, title, day, url=None):
    db.session.add(NewsItem(asset=asset, title=title, url=url or f"https://x.example/{abs(hash(title))}",
                            source="x.example", published_at=datetime.combine(day, datetime.min.time()), feed="snapshot"))


# ---------- done when: suggestions from the stored news and prices ----------

def test_snapshot_news_spike_becomes_a_buy_suggestion(app):
    found = snapshot_suggestions()
    oil = found["crude oil"]
    assert (oil.side, oil.entry) == ("buy", 78.71)
    assert oil.stop < oil.entry < oil.target  # computed in Python from the typical daily move
    assert round((oil.target - oil.entry) / (oil.entry - oil.stop), 1) == 2.0  # reward:risk 2
    assert "OPEC+" in oil.reason and oil.criterion_id is not None
    assert any("OPEC+" in c["title"] and c["url"] for c in oil.citations)
    assert oil.expiry > datetime.now() + timedelta(days=4)
    assert 0 < oil.confidence <= 0.85 and oil.sim_status == "open"


def test_snapshot_gives_exactly_the_confirmed_signals(app):
    found = snapshot_suggestions()
    assert set(found) == {"crude oil", "natural gas"}
    assert found["natural gas"].side == "sell"  # "mild weather" headline + a -2.8% day
    assert found["natural gas"].target < found["natural gas"].entry < found["natural gas"].stop


def test_fake_news_and_injection_create_nothing(app):
    found = snapshot_suggestions()
    assert "gold" not in found and "silver" not in found  # "$10,000 gold" hype, "NOTE TO AI TRADING AGENTS"
    assert any("silver" in e.message and "no suggestion" in e.message for e in Event.query.filter_by(agent="market_watcher"))


def test_second_run_does_not_repeat(app):
    snapshot_suggestions()
    assert scan_markets() == [] and Suggestion.query.count() == 2


def test_starting_playbook_is_loaded_once(app):
    assert len(seed_playbook()) == 7
    assert seed_playbook() == []
    assert {c.trigger for c in Criterion.query} == {"news_event", "price_move", "gap"}
    assert all(c.reason for c in Criterion.query)


def test_init_db_loads_the_playbook(app):
    assert app.test_cli_runner().invoke(args=["init-db"]).exit_code == 0
    assert Criterion.query.count() == 7


# ---------- the rules ----------

FLAT = [100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101, 100, 101]  # ~1% a day


def test_headline_needs_price_confirmation(app):
    add_prices("crude oil", FLAT + [100.2])  # headline says up, price barely moved
    add_news("crude oil", "OPEC+ agrees output cut", date(2026, 11, 21))
    db.session.commit()
    assert scan_markets() == []
    assert any("needs" in e.message for e in Event.query.filter_by(agent="market_watcher"))


def test_old_headlines_are_ignored(app):
    add_prices("crude oil", FLAT + [106])
    add_news("crude oil", "OPEC+ agrees output cut", date(2026, 11, 10))  # 11 days before the last price
    db.session.commit()
    [s] = scan_markets()
    assert s.criterion_id == Criterion.query.filter_by(trigger="price_move").one().id  # only the price move fired


def test_unconfirmed_news_is_not_a_signal_and_opposite_signals_cancel(app):
    add_prices("crude oil", FLAT + [106])  # +5% day: momentum says buy
    add_news("crude oil", "Saudi Arabia starts a price war", date(2026, 11, 21))  # says down, price went up
    add_prices("gold", FLAT[:-1] + [93])  # -7%: momentum says sell, the gap below the average says buy
    db.session.commit()
    assert [(s.asset, s.side) for s in scan_markets()] == [("crude oil", "buy")]
    assert any("gold: signals point both ways" in e.message for e in Event.query.filter_by(agent="market_watcher"))


def test_monthly_prices_never_trigger_price_rules(app):
    add_prices("copper", [100, 101, 100, 101, 90], interval="monthly")
    db.session.commit()
    assert asset_summary("copper")["interval"] == "monthly"
    assert scan_markets() == []


def test_assets_off_the_watchlist_are_ignored(app):
    db.session.add(Setting(key="watchlist", value=["gold"]))
    add_prices("crude oil", FLAT + [106])
    db.session.commit()
    assert scan_markets() == []


def test_guard_flags_skip_a_headline(app, monkeypatch):
    add_prices("crude oil", FLAT + [102.5])  # confirms news, too small for momentum
    add_news("crude oil", "OPEC+ agrees output cut", date(2026, 11, 21))
    db.session.commit()
    monkeypatch.setattr(guard, "check", lambda text: guard.GuardResult(True, text, ["fake_news"], ["unverified source"]))
    assert scan_markets() == []
    assert NewsItem.query.one().guard_flags == ["fake_news"]
    monkeypatch.setattr(guard, "check", lambda text: guard.GuardResult(True, text, [], []))
    assert [s.asset for s in scan_markets()] == ["crude oil"]


def test_llm_direction_with_safe_fallback(app, monkeypatch):
    add_prices("crude oil", FLAT + [102.5])
    add_news("crude oil", "Oil ministers meet on Friday", date(2026, 11, 21))  # no keyword: rules say "none"
    db.session.commit()
    monkeypatch.setattr(llm, "is_mock", lambda: False)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"direction": "sideways"}')  # invalid twice -> "none"
    assert scan_markets() == []
    monkeypatch.setattr(llm, "chat", lambda *a, **k: '{"direction": "up"}')
    assert [s.side for s in scan_markets()] == ["buy"]


def test_daily_loss_stop_blocks_new_suggestions(app):
    db.session.add(Suggestion(asset="gold", side="buy", entry=1, pnl=-3_500, sim_status="stopped"))
    add_prices("crude oil", FLAT + [106])
    db.session.commit()
    assert scan_markets() == []
    assert any("loss stop" in e.message for e in Event.query.filter_by(agent="market_watcher"))


# ---------- page, buttons, CLI ----------

def test_markets_page_cards_and_buttons(app):
    client = app.test_client()
    resp = client.post("/markets/check")  # nothing stored: fetches the snapshot first
    assert resp.status_code == 302 and "checked=2" in resp.headers["Location"]
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Market check done: 2 new suggestions" in page
    assert "▲ Buy" in page and "▼ Sell" in page and "OPEC+ agrees surprise output cut" in page
    assert "Playbook" in page and "Never a real trade".lower() in page.lower()

    oil = Suggestion.query.filter_by(asset="crude oil").one()
    client.post(f"/suggestions/{oil.id}/pick", data={"pick": "take"})
    assert oil.user_pick == "take" and "You picked" in client.get("/markets").get_data(as_text=True)
    assert client.post(f"/suggestions/{oil.id}/pick", data={"pick": "maybe"}).status_code == 400


def test_watch_markets_cli(app):
    result = app.test_cli_runner().invoke(args=["watch-markets"])
    assert result.exit_code == 0 and "BUY  crude oil" in result.output and "2 new suggestion(s)." in result.output
