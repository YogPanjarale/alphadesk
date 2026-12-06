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

# ---------- how the engine works (WP 5B; the contract above is the shared part) ----------
#
# check(action, payload) runs, in this order:
#   1. Fill the payload: payload["action"]; "amount" from the action's own key when missing (offer / walk-away
#      / price / stake); "amount_base" = amount converted to the policy currency (policy.to_base, the peg);
#      "seller_flags" for a deal; asset_type / currency / discount_pct / confidence / guard_flags from the
#      deal's lead and its latest valuation when the caller left them out. sim_trade gets asset_type "markets".
#   2. The fund policy, in code, in the policy currency (it can't be switched off by a rule):
#        * per deal: amount_base > max_per_deal -> block (every action, sim trades too);
#        * total budget: committed + amount_base > total_budget -> block (deal actions);
#        * share per asset type: committed in the bucket + amount_base > max_share_pct[bucket] % of
#          total_budget -> block (deal actions; buckets from policy.bucket_for).
#      COMMITTED = the same "exposure" as the Portfolio manager (5D): the agreed_price of every deal in the
#      "agreed" stage (its walk_away_price if no price was recorded), plus the walk_away_price of every open
#      deal (any stage except agreed and the closed ones: walked_away, blocked, closed, dropped), each
#      converted from the lead's currency with policy.to_base, per bucket (policy.bucket_for) and in total.
#      The deal being checked is left out, so its own amount isn't counted twice.
#      Sim trades are not counted in "committed" and don't use the total budget / share checks: the simulator
#      has its own USD cash pool (sim_starting_cash, D1), already capped by simulator.record and the daily loss
#      stop. They still face the per-deal max and every rule.
#   3. Every active Rule whose scope is "all", the payload's asset_type, or its bucket (e.g. "marketplace").
#   The most severe outcome wins: block > require_approval > allow. Every block and require_approval is
#   logged as a "rule_engine" event (data: verdict, reasons, flags, rule_id / rule_ids).
#
# FAIL SAFE, never allow silently:
#   * an unknown action or a payload that isn't a dict -> block;
#   * a rule that can't be read (bad condition, unknown op or action, a comparison of the wrong types)
#     -> require_approval for everything in its scope, with "rule #n can't be read" as the reason;
#   * an amount that can't be converted, or a fund policy number that can't be read -> require_approval;
#   * pursue_deal / agree_price / sim_trade without any amount -> require_approval (the policy can't be checked).

AGENT = "rule_engine"
ACTIONS = ("send_message", "pursue_deal", "agree_price", "sim_trade")
DEAL_ACTIONS = ("send_message", "pursue_deal", "agree_price")
AMOUNT_KEY = {"send_message": "offer", "pursue_deal": "walk_away_price", "agree_price": "price", "sim_trade": "stake"}
NEEDS_AMOUNT = ("pursue_deal", "agree_price", "sim_trade")
CLOSED_STAGES = ("walked_away", "blocked", "closed", "dropped")  # not committed (same as 5D's exposure)
OPS = (">", ">=", "<", "<=", "==", "!=", "in", "not_in", "contains")
RULE_ACTIONS = ("block", "require_approval")
SEVERITY = {"allow": 0, "require_approval": 1, "block": 2}

# Plain words for the rulebook page.
FIELD_WORDS = {
    "action": "the action", "asset_type": "the asset type", "currency": "the currency",
    "amount": "the amount", "amount_base": "the amount in the policy currency", "discount_pct": "the discount %",
    "confidence": "the valuation confidence", "guard_flags": "the guard flags", "seller_flags": "the seller's flags",
    "offer": "the offer", "asking_price": "the asking price", "fair_value": "the fair value",
    "opening_offer": "the opening offer", "walk_away_price": "the walk-away price", "kind": "the message kind",
    "trust_level": "the trust level", "deal_stage": "the deal stage", "price": "the agreed price",
    "deposit_requested": "a deposit is requested", "stake": "the stake (USD)", "asset": "the market",
    "side": "the trade side", "by": "who sends",
}
OP_WORDS = {">": "is above", ">=": "is at least", "<": "is below", "<=": "is at most", "==": "is",
            "!=": "is not", "in": "is one of", "not_in": "is not one of", "contains": "includes"}
ACTION_WORDS = {"send_message": "sending a message", "pursue_deal": "pursuing a deal",
                "agree_price": "agreeing a price", "sim_trade": "a simulated trade"}


@dataclass
class Verdict:
    allowed: bool
    needs_approval: bool = False
    reasons: list[str] = field(default_factory=list)


class RuleError(ValueError):
    """A rule the engine can't read."""


# ---------- conditions ----------

def validate(condition) -> None:
    """Raise RuleError if `condition` doesn't follow the contract."""
    if not isinstance(condition, dict):
        raise RuleError("the condition is not an object")
    for key in ("all", "any"):
        if key in condition:
            parts = condition[key]
            if not isinstance(parts, list) or not parts:
                raise RuleError(f'"{key}" needs a non-empty list of conditions')
            for part in parts:
                validate(part)
            return
    if not isinstance(condition.get("field"), str) or not condition["field"]:
        raise RuleError('the condition has no "field"')
    if condition.get("op") not in OPS:
        raise RuleError(f'unknown op {condition.get("op")!r}')
    if "value" not in condition:
        raise RuleError('the condition has no "value"')
    if condition["op"] in ("in", "not_in") and not isinstance(condition["value"], (list, tuple)):
        raise RuleError(f'"{condition["op"]}" needs a list as its value')


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _compare(actual, op: str, expected) -> bool:
    if actual is None:
        return False  # a missing payload key makes the comparison False (contract)
    if op in (">", ">=", "<", "<="):
        a, b = _number(actual), _number(expected)
        if a is None or b is None:
            raise RuleError(f"can't compare {actual!r} {op} {expected!r}")
        return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]
    if op == "==":
        return actual == expected
    if op == "!=":
        return actual != expected
    if op == "in":
        return actual in expected
    if op == "not_in":
        return actual not in expected
    # contains
    if isinstance(actual, (list, tuple, set)):
        return expected in actual
    if isinstance(actual, str):
        return str(expected).lower() in actual.lower()
    raise RuleError(f"can't look for {expected!r} in {actual!r}")


def matches(condition, payload: dict) -> bool:
    """True if `payload` meets `condition`. Raises RuleError for a malformed condition."""
    validate(condition)
    if "all" in condition:
        return all(matches(c, payload) for c in condition["all"])
    if "any" in condition:
        return any(matches(c, payload) for c in condition["any"])
    return _compare(payload.get(condition["field"]), condition["op"], condition["value"])


def describe(condition) -> str:
    """A condition in plain words, e.g. "the discount % is above 60"."""
    try:
        validate(condition)
    except RuleError as exc:
        return f"⚠ can't be read ({exc})"
    if "all" in condition:
        return " and ".join(describe(c) for c in condition["all"])
    if "any" in condition:
        return "(" + " or ".join(describe(c) for c in condition["any"]) + ")"
    name, op, value = condition["field"], condition["op"], condition["value"]
    if name == "action":
        value = ([ACTION_WORDS.get(v, v) for v in value] if isinstance(value, list) else ACTION_WORDS.get(value, value))
        name_words = "the action"
    else:
        name_words = FIELD_WORDS.get(name, name.replace("_", " "))
    if isinstance(value, bool):
        if name == "deposit_requested":
            return name_words if value == (op == "==") else "no deposit is requested"
        value = "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(v) for v in value)
    elif _number(value) is not None:
        value = f"{value:,}" if isinstance(value, int) or float(value).is_integer() else f"{value:,.2f}"
    return f"{name_words} {OP_WORDS[op]} {value}"


def describe_rule(rule) -> str:
    """'Block / Ask a person before …, when …' for the rulebook page."""
    verb = {"block": "⛔ Block", "require_approval": "✋ Ask a person"}.get(rule.action, f"⚠ {rule.action}")
    scope = "everything" if (rule.scope or "all") == "all" else f"{rule.scope} deals"
    return f"{verb} ({scope}) when {describe(rule.condition)}"


def describe_change(rule) -> str:
    """WP 8B: a pending rule change in plain words for the Approvals page and the Rulebook: what approving it does.
    A retire request ("retire": true) is not a new block rule, whatever its stored action says."""
    from .models import Rule, db

    cond = rule.condition if isinstance(rule.condition, dict) else {}
    old_id = cond.get("replaces") if isinstance(cond.get("replaces"), int) and not isinstance(cond.get("replaces"), bool) else None
    old = db.session.get(Rule, old_id) if old_id is not None else None
    old_words = f" ({describe_rule(old)})" if old is not None else ""
    if cond.get("retire") is True:
        return f"🗄 Retire rule #{old_id}{old_words}: it stops being enforced once you approve."
    if old_id is not None:
        return f"✎ Replace rule #{old_id}{old_words} with: {describe_rule(rule)}"
    return describe_rule(rule)


def rule_problem(rule) -> str | None:
    """Why the engine can't read this rule, or None."""
    if rule.action not in RULE_ACTIONS:
        return f"unknown action {rule.action!r}"
    if not isinstance(rule.scope or "all", str):
        return "the scope is not text"
    try:
        validate(rule.condition)
    except RuleError as exc:
        return str(exc)
    return None


# ---------- payload ----------

def _deal_lead(payload: dict):
    from .models import Deal, Lead, db

    deal = lead = None
    if isinstance(payload.get("deal_id"), int):
        deal = db.session.get(Deal, payload["deal_id"])
    lead_id = payload.get("lead_id") if isinstance(payload.get("lead_id"), int) else (deal.lead_id if deal else None)
    if lead_id is not None:
        lead = db.session.get(Lead, lead_id)
    return deal, lead


def seller_flags(deal_id: int | None) -> list[str]:
    """Guard and Reader flags on the seller's messages in a deal: the incoming messages' guard_flags plus the
    flags of every SellerReply the Reader logged for the deal."""
    from .models import Event, Message

    if not isinstance(deal_id, int):
        return []
    flags = []
    for (f,) in Message.query.filter_by(deal_id=deal_id, direction="in").with_entities(Message.guard_flags):
        flags += [x for x in (f or []) if isinstance(x, str)]
    for e in Event.query.filter_by(agent="reader", deal_id=deal_id).all():
        flags += [x for x in ((e.data or {}).get("seller_reply") or {}).get("flags") or [] if isinstance(x, str)]
    return list(dict.fromkeys(flags))


def fill(action: str, payload: dict) -> dict:
    """The payload with the engine's keys filled in (a copy). Raises ValueError for an unconvertible currency."""
    from .policy import base_currency, to_base

    p = dict(payload)
    p["action"] = action
    if action == "sim_trade":
        p.setdefault("currency", "USD")
        if p.get("asset_type") is None:
            p["asset_type"] = "markets"
    if p.get("amount") is None:
        p["amount"] = p.get(AMOUNT_KEY.get(action, ""))
    deal, lead = _deal_lead(p)
    if lead is not None:
        if p.get("lead_id") is None:
            p["lead_id"] = lead.id
        if p.get("asset_type") is None:
            p["asset_type"] = lead.asset_type
        if p.get("currency") is None:
            p["currency"] = lead.currency
        if p.get("guard_flags") is None:
            p["guard_flags"] = list((lead.attributes or {}).get("guard_flags") or [])
        if p.get("discount_pct") is None or p.get("confidence") is None:
            from .agents.appraiser import latest_valuation

            v = latest_valuation(lead.id)
            if v is not None:
                if p.get("fair_value") is None:
                    p["fair_value"] = v.fair_value
                if p.get("discount_pct") is None:
                    p["discount_pct"] = v.discount_pct
                if p.get("confidence") is None:
                    p["confidence"] = v.confidence
    if p.get("guard_flags") is None:
        p["guard_flags"] = []
    flags = list(p.get("seller_flags") or [])
    if deal is not None:
        flags += seller_flags(deal.id)
    p["seller_flags"] = list(dict.fromkeys(flags))
    amount = _number(p.get("amount"))
    p["amount_base"] = round(to_base(amount, p.get("currency")), 2) if amount is not None else None
    p["policy_currency"] = base_currency()
    return p


# ---------- the fund policy ----------

def committed(exclude_deal_id: int | None = None, bucket: str | None = None) -> float:
    """What the live deals may cost, in the policy currency (see COMMITTED above). `bucket` keeps only the deals
    whose asset type counts against that max_share_pct bucket. Raises ValueError for an unconvertible currency."""
    from .models import Deal, Lead, db
    from .policy import bucket_for, to_base

    total = 0.0
    for deal in Deal.query.filter(Deal.stage.notin_(CLOSED_STAGES)).all():
        if exclude_deal_id is not None and deal.id == exclude_deal_id:
            continue
        value = deal.walk_away_price
        if deal.stage == "agreed" and deal.agreed_price is not None:
            value = deal.agreed_price
        if value is None:
            continue
        lead = db.session.get(Lead, deal.lead_id)
        if bucket is not None and bucket_for(lead.asset_type if lead else None) != bucket:
            continue
        total += to_base(value, lead.currency if lead else None)
    return round(total, 2)


def _fmt(value: float, currency: str) -> str:
    from .money import fmt

    return fmt(value, currency)


def policy_hits(action: str, p: dict) -> list[tuple[str, str, str]]:
    """(outcome, reason, flag) for each fund-policy limit this payload breaks."""
    from .policy import bucket_for, fund_policy

    policy = fund_policy()
    cur = policy.get("currency") or "AED"
    amount = p.get("amount_base")
    hits = []
    if amount is None:
        if action in NEEDS_AMOUNT:
            hits.append(("require_approval", "No amount given, so the fund policy can't be checked", "policy_no_amount"))
        return hits
    try:
        max_deal = float(policy["max_per_deal"])
        total = float(policy["total_budget"])
        shares = policy.get("max_share_pct") or {}
    except (KeyError, TypeError, ValueError):
        return [("require_approval", "The fund policy can't be read, so a person must check this", "policy_unreadable")]
    shown = _fmt(amount, cur)
    if amount > max_deal:
        hits.append(("block", f"{shown} is above the fund's maximum per deal ({_fmt(max_deal, cur)})",
                     "policy_max_per_deal"))
    if action in DEAL_ACTIONS:
        own = p.get("deal_id") if isinstance(p.get("deal_id"), int) else None
        spent = committed(own)
        if spent + amount > total:
            hits.append(("block", f"{shown} on top of {_fmt(spent, cur)} already committed is above the total fund "
                                  f"budget ({_fmt(total, cur)})", "policy_total_budget"))
        bucket = bucket_for(p.get("asset_type"))
        pct = shares.get(bucket)
        if _number(pct) is not None:
            cap = total * float(pct) / 100
            in_bucket = committed(own, bucket)
            if in_bucket + amount > cap:
                hits.append(("block", f"{shown} on top of {_fmt(in_bucket, cur)} already committed to {bucket} is above "
                                      f"its {pct:g}% share of the budget ({_fmt(cap, cur)})", "policy_max_share"))
    return hits


# ---------- check ----------

def _log(action: str, outcome: str, reasons: list[str], p: dict, rule_ids: list[int], flags: list[str]) -> None:
    from .models import log

    icon = "⛔ Blocked" if outcome == "block" else "✋ Needs a person:"
    what = ACTION_WORDS.get(action, f"unknown action {action!r}")
    data = {"action": action, "verdict": outcome, "reasons": reasons, "flags": flags, "rule_ids": rule_ids,
            "rule_id": rule_ids[0] if rule_ids else None, "amount": p.get("amount"), "currency": p.get("currency"),
            "amount_base": p.get("amount_base"), "policy_currency": p.get("policy_currency"),
            "lead_id": p.get("lead_id"), "message_id": p.get("message_id"), "suggestion_id": p.get("suggestion_id")}
    deal_id = p.get("deal_id") if isinstance(p.get("deal_id"), int) else None
    log(AGENT, f"{icon} {what}: " + "; ".join(reasons), deal_id=deal_id,
        **{k: v for k, v in data.items() if v is not None or k in ("verdict", "reasons", "flags", "rule_ids")})


def check(action: str, payload: dict) -> Verdict:
    """action: "send_message" | "pursue_deal" | "agree_price" | "sim_trade"."""
    from .models import Rule
    from .policy import bucket_for

    if action not in ACTIONS or not isinstance(payload, dict):
        reason = (f"Unknown action {action!r}: nothing is allowed that the rule engine doesn't know"
                  if action not in ACTIONS else "The request to the rule engine can't be read")
        p = payload if isinstance(payload, dict) else {}
        _log(action, "block", [reason], p, [], ["unknown_action" if action not in ACTIONS else "bad_payload"])
        return Verdict(allowed=False, reasons=[reason])

    hits = []  # (outcome, reason, flag or None, rule id or None)
    try:
        p = fill(action, payload)
    except (ValueError, TypeError) as exc:
        p = {**payload, "action": action}
        hits.append(("require_approval", f"The amount can't be converted to the policy currency ({exc})",
                     "policy_currency", None))
    else:
        try:
            hits += [(o, r, f, None) for o, r, f in policy_hits(action, p)]
        except (ValueError, TypeError) as exc:
            hits.append(("require_approval", f"The fund policy can't be checked ({exc})", "policy_unreadable", None))

    scopes = {"all", p.get("asset_type"), bucket_for(p.get("asset_type"))}
    for rule in Rule.query.filter_by(status="active").order_by(Rule.id).all():
        scope = rule.scope or "all"
        if isinstance(scope, str) and scope not in scopes:
            continue
        problem = rule_problem(rule)
        if problem is None:
            try:
                if matches(rule.condition, p):
                    hits.append((rule.action, f"Rule #{rule.id}: {rule.reason or describe(rule.condition)}", None,
                                 rule.id))
                continue
            except RuleError as exc:
                problem = str(exc)
        hits.append(("require_approval", f"Rule #{rule.id} can't be read ({problem}), so a person must check this",
                     "rule_unreadable", rule.id))

    if not hits:
        return Verdict(allowed=True)
    hits.sort(key=lambda h: -SEVERITY[h[0]])
    outcome = hits[0][0]
    reasons = [h[1] for h in hits]
    _log(action, outcome, reasons, p, [h[3] for h in hits if h[3] is not None], [h[2] for h in hits if h[2]])
    if outcome == "block":
        return Verdict(allowed=False, reasons=reasons)
    return Verdict(allowed=True, needs_approval=True, reasons=reasons)


# ---------- the starting rulebook ----------

STARTING_RULES = [  # SPEC decision 20: minimal. The Risk agent (5C) writes the rest live.
    {"scope": "all", "action": "require_approval",
     "condition": {"field": "seller_flags", "op": "contains", "value": "injection"},
     "reason": "The seller tried to give our AI instructions: a person checks everything on this deal."},
    {"scope": "all", "action": "require_approval",
     "condition": {"all": [{"field": "action", "op": "in", "value": ["pursue_deal", "agree_price"]},
                           {"field": "confidence", "op": "<", "value": 0.5}]},
     "reason": "The fair value is unsure (confidence under 50%): a person decides whether to pursue or agree."},
]


def seed_rulebook() -> list:
    """Add the starting rules if there are no rules at all (called by `flask init-db`). Doesn't commit."""
    from .models import Rule, db, log

    if Rule.query.first() is not None:
        return []
    rules = [Rule(author="human", status="active", **r) for r in STARTING_RULES]
    db.session.add_all(rules)
    db.session.flush()
    for r in rules:
        log(AGENT, f"Starting rulebook: rule #{r.id} added. {r.reason}", rule_id=r.id, condition=r.condition, action=r.action,
            scope=r.scope)
    return rules
