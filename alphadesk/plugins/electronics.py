"""Electronics plug-in (WP 2A). Global market, USD.

Live source: the official eBay Browse API (docs/research/R3.md). eBay is the only electronics
marketplace we found with an official API; Facebook Marketplace, Craigslist and Swappa are not used.

Snapshot: data/snapshots/electronics.json. Used when ALPHADESK_MOCK=1, when there are no eBay keys,
or when the live call fails. Planted demo items (the "$2,000 MacBook at $1,000") are always returned,
live or not, because they don't exist on eBay.

eBay listings are kept only in memory here; don't save raw eBay responses to the repo
(the eBay API licence limits how long its data may be cached).
"""
import base64
import json
import urllib.parse
import urllib.request

from ..models import Lead
from . import load_snapshot, plugin_log, register, setting

ASSET_TYPE = "electronics"

# What the morning scan searches for. Kept small: the Browse API has a daily call limit.
SEARCH_QUERIES = [
    "macbook pro 14",
    "iphone 15 pro",
    "playstation 5 console",
    "sony a7 iv body",
    "rtx 4090",
]
RESULTS_PER_QUERY = 20

_HOSTS = {"production": "https://api.ebay.com", "sandbox": "https://api.sandbox.ebay.com"}
_SCOPE = "https://api.ebay.com/oauth/api_scope"
_TIMEOUT_S = 10


def _http(url: str, *, headers: dict, data: bytes | None = None) -> dict:
    """One HTTP call returning JSON. Tests replace this function."""
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
        return json.loads(resp.read().decode("utf-8"))


class EbayClient:
    def __init__(self, client_id: str, client_secret: str, env: str = "production", marketplace: str = "EBAY_US"):
        self.host = _HOSTS.get(env, _HOSTS["production"])
        self.client_id = client_id
        self.client_secret = client_secret
        self.marketplace = marketplace
        self._token: str | None = None

    def token(self) -> str:
        """Application access token (OAuth client credentials)."""
        if self._token is None:
            basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
            body = urllib.parse.urlencode({"grant_type": "client_credentials", "scope": _SCOPE}).encode()
            resp = _http(f"{self.host}/identity/v1/oauth2/token", data=body, headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
            })
            self._token = resp["access_token"]
        return self._token

    def search(self, query: str, limit: int = RESULTS_PER_QUERY) -> list[dict]:
        """Used, fixed-price listings for one keyword search: the raw `itemSummaries`."""
        params = urllib.parse.urlencode({
            "q": query,
            "limit": limit,
            "filter": "conditions:{USED},buyingOptions:{FIXED_PRICE}",
        })
        resp = _http(f"{self.host}/buy/browse/v1/item_summary/search?{params}", headers={
            "Authorization": f"Bearer {self.token()}",
            "X-EBAY-C-MARKETPLACE-ID": self.marketplace,
        })
        return resp.get("itemSummaries", [])


def item_to_lead(item: dict, query: str) -> Lead | None:
    """Map one eBay `itemSummary` to a Lead. Returns None for items without a usable price."""
    price = item.get("price") or {}
    try:
        asking = float(price["value"])
    except (KeyError, TypeError, ValueError):
        return None
    if asking <= 0:
        return None
    loc = item.get("itemLocation") or {}
    location = ", ".join(p for p in (loc.get("city"), loc.get("stateOrProvince"), loc.get("country")) if p) or "Online"
    categories = item.get("categories") or [{}]
    return Lead(
        asset_type=ASSET_TYPE,
        title=(item.get("title") or "")[:200],
        asking_price=asking,
        currency=price.get("currency", "USD"),
        location=location,
        attributes={
            "query": query,
            "condition": item.get("condition"),
            "category": categories[0].get("categoryName"),
            "ebay_item_id": item.get("itemId"),
            "listed_at": item.get("itemCreationDate"),
            "seller_feedback_pct": (item.get("seller") or {}).get("feedbackPercentage"),
        },
        photo_url=(item.get("image") or {}).get("imageUrl"),
        sources=[{"name": "eBay", "url": item.get("itemWebUrl")}],
    )


@register
class ElectronicsSource:
    asset_type = ASSET_TYPE

    def fetch(self, location: str) -> list[Lead]:
        """Electronics is a global market, so `location` is not used for filtering."""
        client_id = setting("EBAY_CLIENT_ID", "")
        client_secret = setting("EBAY_CLIENT_SECRET", "")
        if setting("MOCK", True) or not (client_id and client_secret):
            leads = load_snapshot(ASSET_TYPE)
            plugin_log(ASSET_TYPE, f"Loaded {len(leads)} leads from the snapshot", source="snapshot")
            return leads

        client = EbayClient(client_id, client_secret, setting("EBAY_ENV", "production"), setting("EBAY_MARKETPLACE_ID", "EBAY_US"))
        try:
            live = self._fetch_live(client)
        except Exception as exc:  # network, auth or quota problems: never break the scan
            leads = load_snapshot(ASSET_TYPE)
            plugin_log(ASSET_TYPE, f"eBay failed, using the snapshot ({len(leads)} leads)",
                       source="snapshot", error=f"{type(exc).__name__}: {exc}"[:300])
            return leads

        planted = load_snapshot(ASSET_TYPE, planted_only=True)
        plugin_log(ASSET_TYPE, f"Fetched {len(live)} leads from eBay, plus {len(planted)} planted demo leads",
                   source="ebay", queries=len(SEARCH_QUERIES))
        return live + planted

    def _fetch_live(self, client: EbayClient) -> list[Lead]:
        leads, seen = [], set()
        for query in SEARCH_QUERIES:
            for item in client.search(query):
                item_id = item.get("itemId")
                if item_id and item_id in seen:
                    continue
                seen.add(item_id)
                lead = item_to_lead(item, query)
                if lead is not None:
                    leads.append(lead)
        return leads
