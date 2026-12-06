"""Settings read from .env, plus the defaults from SPEC §5–6."""
import os

from dotenv import load_dotenv

load_dotenv()


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev")
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL", "sqlite:///alphadesk.db")
    MOCK = os.getenv("ALPHADESK_MOCK", "1") == "1"
    LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
    LLM_API_KEY = os.getenv("LLM_API_KEY", "")
    LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")  # WP 8A: llama-3.3-70b-versatile is gone (404)
    # eBay Browse API for the electronics plug-in (WP 2A). Empty = use the saved snapshot.
    EBAY_CLIENT_ID = os.getenv("EBAY_CLIENT_ID", "")
    EBAY_CLIENT_SECRET = os.getenv("EBAY_CLIENT_SECRET", "")
    EBAY_ENV = os.getenv("EBAY_ENV", "production")  # production | sandbox
    EBAY_MARKETPLACE_ID = os.getenv("EBAY_MARKETPLACE_ID", "EBAY_US")
    # Alpha Vantage for market prices (WP 2E). Empty = use the saved snapshot. News (GDELT) needs no key.
    ALPHAVANTAGE_API_KEY = os.getenv("ALPHAVANTAGE_API_KEY", "")


ASSET_TYPES = ["property", "business", "electronics", "car", "bike", "other"]
# bike = motorbikes (D3). other = luxury watches, designer bags and jewellery, collectibles and art.

# Currencies the fund can keep its policy in (Settings). USD/AED is hardcoded at the dirham peg: see money.py.
SUPPORTED_CURRENCIES = ["AED", "USD"]

# Stored in the Setting table by `flask init-db`; editable on the Settings page (WP 4A, 5B).
DEFAULT_SETTINGS = {
    "asset_types": ASSET_TYPES,
    "location": "Dubai",
    # Mixed market: local assets in Dubai (AED), electronics / other / markets global (USD)
    "currency_by_type": {"property": "AED", "car": "AED", "bike": "AED", "business": "AED",
                         "electronics": "USD", "other": "USD", "markets": "USD"},
    "demo_clock_seconds_per_day": 30,  # one simulated day = 30 s, so follow-ups and expiries show live
    "scan_schedule": "daily 07:00",
    "trust_level": 1,  # 0 suggest · 1 approve each · 2 auto first contact · 3 autonomous
    # Policy amounts are in the policy's own "currency" (the fund's base currency, AED by default; the user
    # can switch it in Settings). Deals in another currency are converted with money.convert (decision D1).
    "fund_policy": {
        "currency": "AED",
        "total_budget": 2_000_000,
        "max_per_deal": 750_000,
        # D7 (6 Dec 2026): cars and bikes get their own "vehicles" share. Each share is a cap on that bucket,
        # so they may add up to more than 100%; the total budget still caps everything.
        "max_share_pct": {"property": 55, "business": 20, "vehicles": 15, "marketplace": 5, "markets": 10},
        "sim_starting_cash": 100_000,  # always USD: markets are quoted in USD
        "sim_daily_loss_stop_pct": 3,
    },
    "watchlist": ["gold", "silver", "copper", "crude oil", "natural gas"],
    # Seller Sim (WP 6D): AI personas answer by themselves a few seconds after a fund message, unless a
    # teammate took the contact over (Contact.human_takeover) or this is switched off.
    "seller_auto_reply": True,
    "seller_reply_delay_seconds": [5, 10],  # wait a random time in this range (real seconds)
}
