"""Market prices and news ingestion (WP 2E). Sources: docs/research/R6.md.

Prices: Alpha Vantage (free key, 25 requests/day). News: GDELT DOC 2.0 (no key, 1 request per 5 s).
Snapshot: data/snapshots/markets.json, used in mock mode, without a key, or when a call fails.
Planted news (fake news, injection) is always added, live or not.

The two tables live here, not in models.py, because models.py is frozen (AGENTS.md rule 4).
Move them there if the team agrees.

News titles are UNTRUSTED: the Market watcher (WP 3E) must pass them through guard.check() first.

Used by:  market_watcher (3E): latest_price, price_history, recent_news
          simulator (4E):      latest_price
          scheduler / CLI:     ingest_all  (flask --app alphadesk ingest-markets)
"""
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import current_app, has_app_context

from .config import DEFAULT_SETTINGS, Config
from .models import Setting, db, log, utcnow

SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "snapshots" / "markets.json"

# Watchlist name -> Alpha Vantage call and GDELT search phrase. Add an entry to watch a new asset.
ASSETS = {
    "gold": {"av": {"function": "GOLD_SILVER_HISTORY", "symbol": "GOLD", "interval": "daily"},
             "unit": "USD per troy ounce", "news": '"gold price"'},
    "silver": {"av": {"function": "GOLD_SILVER_HISTORY", "symbol": "SILVER", "interval": "daily"},
               "unit": "USD per troy ounce", "news": '"silver price"'},
    "copper": {"av": {"function": "COPPER", "interval": "monthly"},
               "unit": "USD per metric ton", "news": '"copper price"'},
    "crude oil": {"av": {"function": "WTI", "interval": "daily"},
                  "unit": "USD per barrel (WTI)", "news": '"crude oil"'},
    "natural gas": {"av": {"function": "NATURAL_GAS", "interval": "daily"},
                    "unit": "USD per MMBtu (Henry Hub)", "news": '"natural gas"'},
}

AV_URL = "https://www.alphavantage.co/query"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
MIN_HOURS_BETWEEN_PRICE_CALLS = 6  # 5 assets x 4 refreshes = 20 of the 25 free calls a day
KEEP_POINTS = 60  # newest points kept per live call
NEWS_PER_ASSET = 10
GDELT_PAUSE_S = 5.5  # GDELT asks for at most one request every 5 seconds
_TIMEOUT_S = 15


class PricePoint(db.Model):
    """One price for one watched asset on one date (daily close, or the month for monthly series)."""

    id = db.Column(db.Integer, primary_key=True)
    asset = db.Column(db.String(50), nullable=False, index=True)  # watchlist name, e.g. "gold"
    date = db.Column(db.Date, nullable=False)
    price = db.Column(db.Float, nullable=False)
    unit = db.Column(db.String(50))
    interval = db.Column(db.String(10), default="daily")  # daily | monthly
    source = db.Column(db.String(30), nullable=False)  # alphavantage | snapshot
    fetched_at = db.Column(db.DateTime, default=utcnow)
    __table_args__ = (db.UniqueConstraint("asset", "date", "source"),)


class NewsItem(db.Model):
    """A headline. The title is raw and UNTRUSTED."""

    id = db.Column(db.Integer, primary_key=True)
    asset = db.Column(db.String(50), index=True)  # watchlist name, or None for general news
    title = db.Column(db.String(500), nullable=False)
    url = db.Column(db.String(1000), unique=True, nullable=False)
    source = db.Column(db.String(200))  # domain, e.g. reuters.com
    published_at = db.Column(db.DateTime)
    feed = db.Column(db.String(30), nullable=False)  # gdelt | snapshot
    guard_flags = db.Column(db.JSON, default=list)  # filled by the Market watcher after guard.check()
    fetched_at = db.Column(db.DateTime, default=utcnow)


# ---------- reading (for agents and pages) ----------

def latest_price(asset: str) -> PricePoint | None:
    return (PricePoint.query.filter_by(asset=asset)
            .order_by(PricePoint.date.desc(), PricePoint.fetched_at.desc()).first())


def price_history(asset: str, days: int = 30) -> list[PricePoint]:
    """Oldest first. If several sources have the same date, the newest fetch wins."""
    rows = (PricePoint.query.filter_by(asset=asset)
            .order_by(PricePoint.date.desc(), PricePoint.fetched_at.desc()).all())
    by_date = {}
    for row in rows:
        by_date.setdefault(row.date, row)
    return sorted(by_date.values(), key=lambda p: p.date)[-days:]


def recent_news(asset: str | None = None, limit: int = 20) -> list[NewsItem]:
    q = NewsItem.query
    if asset:
        q = q.filter_by(asset=asset)
    return q.order_by(NewsItem.published_at.desc(), NewsItem.id.desc()).limit(limit).all()


# ---------- ingestion ----------

def ingest_all(watchlist: list[str] | None = None) -> dict:
    """Fetch prices and news for the watchlist and store them. Returns how many rows were added."""
    watchlist = watchlist or _watchlist()
    return {"prices": ingest_prices(watchlist), "news": ingest_news(watchlist)}


def ingest_prices(watchlist: list[str] | None = None) -> int:
    watchlist = [a for a in (watchlist or _watchlist()) if a in ASSETS]
    key = _setting("ALPHAVANTAGE_API_KEY", "")
    if _setting("MOCK", True) or not key:
        return _load_snapshot_prices(watchlist, why="mock mode" if _setting("MOCK", True) else "no Alpha Vantage key")

    added, failed = 0, []
    for asset in watchlist:
        if _fetched_recently(asset):
            continue
        try:
            points = _alphavantage(asset, key)
        except Exception as exc:  # quota, network, format: fall back for this asset only
            failed.append(asset)
            log("market_data", f"Alpha Vantage failed for {asset}", asset=asset, error=f"{type(exc).__name__}: {exc}"[:300])
            continue
        added += _store_prices(asset, points, source="alphavantage", interval=ASSETS[asset]["av"]["interval"])
    if failed:
        added += _load_snapshot_prices(failed, why="live call failed")
    log("market_data", f"Stored {added} new price points", source="alphavantage", failed=failed)
    db.session.commit()
    return added


def ingest_news(watchlist: list[str] | None = None) -> int:
    watchlist = [a for a in (watchlist or _watchlist()) if a in ASSETS]
    if _setting("MOCK", True):
        return _load_snapshot_news(watchlist, why="mock mode")

    added, failed = 0, []
    for i, asset in enumerate(watchlist):
        if i:
            time.sleep(GDELT_PAUSE_S)
        try:
            items = _gdelt(asset)
        except Exception as exc:
            failed.append(asset)
            log("market_data", f"GDELT failed for {asset}", asset=asset, error=f"{type(exc).__name__}: {exc}"[:300])
            continue
        added += _store_news(items, feed="gdelt")
    if failed and len(failed) == len(watchlist):
        added += _load_snapshot_news(watchlist, why="live news failed")
    else:
        added += _store_news(_snapshot_news(watchlist, planted_only=True), feed="snapshot")
    log("market_data", f"Stored {added} new headlines", source="gdelt", failed=failed)
    db.session.commit()
    return added


# ---------- live sources ----------

def _http_json(url: str) -> dict:
    """One GET returning JSON. Tests replace this function."""
    req = urllib.request.Request(url, headers={"User-Agent": "AlphaDesk student project"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
        text = resp.read().decode("utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        raise ValueError(f"not JSON: {text[:120]}") from None  # e.g. GDELT's rate-limit notice


def _alphavantage(asset: str, key: str) -> list[tuple]:
    params = {**ASSETS[asset]["av"], "apikey": key, "datatype": "json"}
    resp = _http_json(f"{AV_URL}?{urllib.parse.urlencode(params)}")
    rows = resp.get("data")
    if not isinstance(rows, list):
        msg = resp.get("Information") or resp.get("Note") or resp.get("Error Message") or "no data"
        raise ValueError(f"Alpha Vantage: {msg}"[:200])
    points = []
    for row in rows[:KEEP_POINTS]:
        raw = next((row[k] for k in ("value", "price", "close") if k in row), None)
        try:
            points.append((_parse_date(row["date"]), float(raw)))
        except (KeyError, TypeError, ValueError):
            continue  # Alpha Vantage writes "." for missing days
    if not points:
        raise ValueError("Alpha Vantage: no usable prices")
    return points


def _gdelt(asset: str) -> list[dict]:
    params = {"query": f'{ASSETS[asset]["news"]} sourcelang:english', "mode": "artlist", "format": "json",
              "maxrecords": NEWS_PER_ASSET, "timespan": "1d", "sort": "datedesc"}
    resp = _http_json(f"{GDELT_URL}?{urllib.parse.urlencode(params)}")
    items = []
    for art in resp.get("articles", []):
        if not art.get("url") or not art.get("title"):
            continue
        items.append({"asset": asset, "title": art["title"], "url": art["url"], "source": art.get("domain"),
                      "published_at": art.get("seendate")})
    return items


# ---------- snapshot ----------

def _snapshot() -> dict:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.exists() else {"prices": {}, "news": []}


def _load_snapshot_prices(watchlist: list[str], why: str) -> int:
    prices = _snapshot()["prices"]
    added = 0
    for asset in watchlist:
        series = prices.get(asset)
        if not series:
            continue
        points = [(_parse_date(p["date"]), float(p["value"])) for p in series["points"]]
        added += _store_prices(asset, points, source="snapshot", interval=series.get("interval", "daily"),
                               unit=series.get("unit"))
    log("market_data", f"Loaded {added} new price points from the snapshot ({why})", source="snapshot")
    db.session.commit()
    return added


def _snapshot_news(watchlist: list[str], planted_only: bool = False) -> list[dict]:
    return [n for n in _snapshot()["news"]
            if (n.get("asset") in watchlist or n.get("asset") is None) and (n.get("planted") or not planted_only)]


def _load_snapshot_news(watchlist: list[str], why: str) -> int:
    added = _store_news(_snapshot_news(watchlist), feed="snapshot")
    log("market_data", f"Loaded {added} new headlines from the snapshot ({why})", source="snapshot")
    db.session.commit()
    return added


# ---------- storage helpers ----------

def _store_prices(asset: str, points: list[tuple], source: str, interval: str, unit: str | None = None) -> int:
    existing = {d for (d,) in db.session.query(PricePoint.date).filter_by(asset=asset, source=source)}
    added = 0
    for day, price in points:
        if day in existing or price <= 0:
            continue
        db.session.add(PricePoint(asset=asset, date=day, price=price, source=source, interval=interval,
                                  unit=unit or ASSETS.get(asset, {}).get("unit")))
        existing.add(day)
        added += 1
    return added


def _store_news(items: list[dict], feed: str) -> int:
    urls = [i["url"] for i in items]
    existing = {u for (u,) in db.session.query(NewsItem.url).filter(NewsItem.url.in_(urls))} if urls else set()
    added = 0
    for item in items:
        if item["url"] in existing:
            continue
        db.session.add(NewsItem(asset=item.get("asset"), title=item["title"][:500], url=item["url"][:1000],
                                source=item.get("source"), published_at=_parse_datetime(item.get("published_at")),
                                feed=feed))
        existing.add(item["url"])
        added += 1
    return added


def _fetched_recently(asset: str) -> bool:
    last = (db.session.query(db.func.max(PricePoint.fetched_at))
            .filter_by(asset=asset, source="alphavantage").scalar())
    if last is None:
        return False
    if last.tzinfo is None:  # SQLite drops the timezone
        last = last.replace(tzinfo=timezone.utc)
    return utcnow() - last < timedelta(hours=MIN_HOURS_BETWEEN_PRICE_CALLS)


def _parse_date(text: str):
    return datetime.strptime(text[:10], "%Y-%m-%d").date()


def _parse_datetime(text: str | None):
    if not text:
        return None
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _watchlist() -> list[str]:
    row = db.session.get(Setting, "watchlist") if has_app_context() else None
    return list(row.value) if row and row.value else list(DEFAULT_SETTINGS["watchlist"])


def _setting(key: str, default=None):
    if has_app_context():
        return current_app.config.get(key, default)
    return getattr(Config, key, default)


def register_cli(app) -> None:
    @app.cli.command("ingest-markets")
    def ingest_markets_command():
        """Fetch prices and news for the watchlist (snapshot in mock mode)."""
        result = ingest_all()
        print(f"Added {result['prices']} price points and {result['news']} headlines.")
