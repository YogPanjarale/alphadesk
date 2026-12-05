"""WP 2E: market prices and news ingestion."""
import json
import urllib.request

import pytest

from alphadesk import create_app, market_data
from alphadesk.config import DEFAULT_SETTINGS
from alphadesk.market_data import NewsItem, PricePoint, ingest_all, latest_price, price_history, recent_news
from alphadesk.models import Event, db

WATCHLIST = DEFAULT_SETTINGS["watchlist"]


def make_app(**config):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", **config})
    with app.app_context():
        db.create_all()
    return app


@pytest.fixture
def mock_app(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("mock mode must not use the network"))
    return make_app(MOCK=True)


@pytest.fixture
def live_app(monkeypatch):
    monkeypatch.setattr(market_data.time, "sleep", lambda s: None)
    return make_app(MOCK=False, ALPHAVANTAGE_API_KEY="test-key")


def av_response(values, interval="daily"):
    return {"name": "x", "interval": interval, "unit": "u",
            "data": [{"date": f"2026-12-{d:02d}", "value": str(v)} for d, v in values]}


def test_mock_ingest_stores_prices_and_headlines_for_the_watchlist(mock_app):
    with mock_app.app_context():
        result = ingest_all()
        assert result["prices"] > 0 and result["news"] > 0
        for asset in WATCHLIST:
            assert latest_price(asset) is not None, asset
            assert recent_news(asset), asset
        assert {p.source for p in PricePoint.query} == {"snapshot"}
        assert ingest_all() == {"prices": 0, "news": 0}  # running twice adds nothing


def test_snapshot_has_the_demo_moments(mock_app):
    with mock_app.app_context():
        ingest_all()
        oil = price_history("crude oil", days=30)
        assert len(oil) == 30 and oil[0].date < oil[-1].date
        jump = (oil[-1].price - oil[-2].price) / oil[-2].price
        assert jump >= 0.04  # the "real news spike" (SPEC §10)
        assert any("OPEC" in n.title for n in recent_news("crude oil"))

        planted = json.loads(market_data.SNAPSHOT.read_text(encoding="utf-8"))["news"]
        planted_urls = {n["url"] for n in planted if n.get("planted")}
        assert len(planted_urls) >= 2  # fake news + injection, for the guard (WP 5A)
        assert planted_urls <= {n.url for n in NewsItem.query}


def test_live_prices_from_alphavantage(live_app, monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        if "alphavantage" in url:
            return av_response([(4, 90.5), (3, 88.0), (2, "."), (1, 87.25)])
        return {"articles": []}

    monkeypatch.setattr(market_data, "_http_json", fake)
    with live_app.app_context():
        assert market_data.ingest_prices(["crude oil", "gold"]) == 6  # 3 usable points each; "." skipped
        p = latest_price("crude oil")
        assert (p.price, p.source, str(p.date)) == (90.5, "alphavantage", "2026-12-04")
        assert any("function=WTI" in u and "interval=daily" in u for u in calls)
        assert any("function=GOLD_SILVER_HISTORY" in u and "symbol=GOLD" in u for u in calls)

        calls.clear()
        assert market_data.ingest_prices(["crude oil", "gold"]) == 0
        assert calls == []  # fetched less than 6 hours ago: no calls, saving the 25/day budget


def test_alphavantage_limit_falls_back_to_snapshot(live_app, monkeypatch):
    monkeypatch.setattr(market_data, "_http_json",
                        lambda url: {"Information": "standard API rate limit is 25 requests per day"})
    with live_app.app_context():
        assert market_data.ingest_prices(["gold"]) > 0
        assert latest_price("gold").source == "snapshot"
        events = Event.query.filter_by(agent="market_data").all()
        assert any("25 requests per day" in (e.data.get("error") or "") for e in events)


def test_no_key_uses_snapshot_without_network(monkeypatch):
    app = make_app(MOCK=False, ALPHAVANTAGE_API_KEY="")
    monkeypatch.setattr(market_data, "_http_json", lambda url: pytest.fail("no key: must not call Alpha Vantage"))
    with app.app_context():
        assert market_data.ingest_prices() > 0
        assert {p.source for p in PricePoint.query} == {"snapshot"}


def test_live_news_from_gdelt_keeps_planted_items(live_app, monkeypatch):
    def fake(url):
        assert "api.gdeltproject.org" in url and "sourcelang%3Aenglish" in url
        return {"articles": [
            {"url": "https://news.example/a", "title": "Oil climbs on supply worries", "seendate": "20261205T213000Z",
             "domain": "news.example", "language": "English"},
            {"url": "", "title": "no url, skipped"},
        ]}

    monkeypatch.setattr(market_data, "_http_json", fake)
    with live_app.app_context():
        market_data.ingest_news(["crude oil", "gold"])
        live = NewsItem.query.filter_by(feed="gdelt").all()
        assert [n.title for n in live] == ["Oil climbs on supply worries"]  # same URL for both assets: stored once
        assert live[0].published_at.isoformat() == "2026-12-05T21:30:00"
        assert NewsItem.query.filter_by(feed="snapshot").count() >= 1  # planted fake news still there
        assert all("OPEC" not in n.title for n in NewsItem.query)  # ordinary sample headlines are not mixed in


def test_gdelt_rate_limit_text_falls_back_to_snapshot(live_app, monkeypatch):
    def fake(url):
        raise ValueError("not JSON: Please limit requests to one every 5 seconds")

    monkeypatch.setattr(market_data, "_http_json", fake)
    with live_app.app_context():
        assert market_data.ingest_news(["crude oil"]) > 0
        assert any("OPEC" in n.title for n in recent_news("crude oil"))


def test_http_json_rejects_non_json(monkeypatch):
    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"Please limit requests to one every 5 seconds"

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Resp())
    with pytest.raises(ValueError, match="not JSON"):
        market_data._http_json("https://api.gdeltproject.org/x")


def test_watchlist_comes_from_settings(mock_app):
    from alphadesk.models import Setting

    with mock_app.app_context():
        db.session.add(Setting(key="watchlist", value=["gold"]))
        db.session.commit()
        ingest_all()
        assert {p.asset for p in PricePoint.query} == {"gold"}


def test_cli_command(mock_app):
    result = mock_app.test_cli_runner().invoke(args=["ingest-markets"])
    assert result.exit_code == 0 and "price points" in result.output
