"""Rule engine (WP 5B). Plain code: checks every message, deal and simulated trade against the active
rules and the fund policy. The Risk agent writes rules; it never enforces them.

CONTRACT shared by 5B (enforces), 5C (writes rules), 5D and 4D (call check). Agreed before session 5.

Rule.condition (models.Rule, JSON). One of:
    {"field": "<payload key>", "op": "<op>", "value": <value>}
        op: ">", ">=", "<", "<=", "==", "!=", "in", "not_in", "contains"
        ("contains": the payload value is a list or text that contains `value`)
    {"all": [<condition>, ...]}    {"any": [<condition>, ...]}
    A missing payload key makes that comparison False. Extra top-level keys (e.g. "replaces": <rule id>)
    are ignored by the engine.
Rule.scope: an asset type or "all". Rule.action: "block" | "require_approval".
Only rules with status "active" are enforced. The engine adds payload["action"] = the action name, so a
rule can target one action with {"field": "action", "op": "==", "value": "send_message"}.

Payload keys (missing = None):
    every action: action, asset_type, currency, deal_id, lead_id, amount (money the action commits to, in
        `currency`), amount_base (the same in the policy currency; the engine fills it from amount),
        discount_pct, confidence, guard_flags (list),
        seller_flags (list; the engine fills it for a deal_id: guard/Reader flags on the seller's
        messages, e.g. "scam", "injection", "upfront_payment")
    "send_message" (built by trust._payload, 4D): message_id, contact_id, offer, amounts, opening_offer,
        walk_away_price, asking_price, fair_value, kind (first_contact | followup | final), trust_level,
        deal_stage, by. The offer is the amount.
    "pursue_deal" (5D): asking_price, fair_value, opening_offer, walk_away_price. amount = walk_away_price.
    "agree_price" (6A): price, deposit_requested (bool). amount = price.
    "sim_trade" (4E simulator): asset, side, stake (USD), currency "USD". amount = stake.

The fund policy (policy.fund_policy()) is always enforced in code on top of the rules and can't be
loosened by any rule.
"""
from dataclasses import dataclass, field


@dataclass
class Verdict:
    allowed: bool
    needs_approval: bool = False
    reasons: list[str] = field(default_factory=list)


def check(action: str, payload: dict) -> Verdict:
    """action: "send_message" | "pursue_deal" | "agree_price" | "sim_trade"."""
    raise NotImplementedError("WP 5B")
