"""Fund policy helpers (shared base for session 5; decision D1).

The policy is stored in the Setting "fund_policy" and kept in its own currency, policy["currency"]
(the fund's base currency: AED by default, switchable in Settings). Deals can be in AED or USD and are
converted at the hardcoded peg (money.convert). The simulator's cash is always USD.
"""
from .config import DEFAULT_SETTINGS
from .money import convert

# Which max_share_pct bucket each asset type counts against.
BUCKETS = {"property": "property", "business": "business", "electronics": "marketplace", "car": "vehicles",
           "bike": "vehicles", "other": "marketplace", "markets": "markets"}  # vehicles: D7


def fund_policy() -> dict:
    """The policy in force: the stored Setting over the defaults. A stored policy without a "currency"
    key predates D1 (its numbers were USD placeholders) and is ignored in favour of the defaults."""
    from .models import Setting, db

    policy = dict(DEFAULT_SETTINGS["fund_policy"])
    row = db.session.get(Setting, "fund_policy")
    stored = row.value if row is not None and isinstance(row.value, dict) else None
    if stored and stored.get("currency"):
        shares = {**policy["max_share_pct"], **(stored.get("max_share_pct") or {})}  # new buckets keep defaults
        policy.update(stored)
        policy["max_share_pct"] = shares
    return policy


def base_currency() -> str:
    return fund_policy()["currency"]


def to_base(amount: float | None, currency: str | None) -> float | None:
    """An amount in the policy's currency. A missing currency means it already is."""
    return convert(amount, currency, base_currency())


def bucket_for(asset_type: str | None) -> str:
    return BUCKETS.get(asset_type or "", "marketplace")
