"""Risk agent (WP 5C). An AI that WRITES and updates rules; rules.py ENFORCES them.
Stricter rules go active at once; looser rules get status pending_approval.
Learns from outcomes and summaries only, never raw seller text. Can't exceed the fund policy.

    review() -> list[Rule]     gather the signals, ask the LLM for rule changes, check them in code, save them.
    signals() -> dict          the summary the LLM sees (counts, flags, stages, discounts); no message text
    suggestions(sig) -> list   the rule changes code derives from the signals (the mock answer, and a hint)

What it reads (summaries only, AGENTS.md rule 8): the flags on sellers' messages (`Message.guard_flags`, the
Reader's `seller_reply.flags` and guard events), the guard flags on listings, deal stages, and the
latest Valuation of each flagged lead (discount %, confidence). Message bodies are never loaded.

What it writes: `Rule` rows in the format of the contract at the top of `rules.py`. The LLM proposes
changes as JSON; code checks every proposal (fields, ops, value types and ranges, scopes, actions) and
drops anything malformed. Kinds of change:
  - "new": a new block / require_approval rule only adds a restriction → stricter → `active` at once.
  - "replace" an active rule: if code can PROVE the new version is stricter (same or wider scope, same or
    stronger action, fires whenever the old one fires) it is active at once and the old one is retired.
    Anything else (a relaxed threshold, block → require_approval, a narrower scope, a different condition)
    counts as looser: saved as `pending_approval` with "replaces": <old id> at the top level of its
    condition; the old rule stays active until a person approves (trust.approve_rule retires it).
  - "retire" an active rule: always looser → a `pending_approval` copy with "replaces" and "retire": true.
No duplicates: a rule with the same scope, condition and action as an active or pending one is skipped,
and a rule gets at most one pending change at a time. If the LLM's answer is unusable nothing is written.
Rules can only block or ask for approval, so they never let anything past the fund policy, which rules.py
enforces in code anyway; an amount_base threshold at or above the policy's max_per_deal is rejected as
pointless.

Mock mode (and the hint given to the LLM) derives the demo rules from the signals:
  - a seller asked for money up front or was flagged as a scam → block on seller_flags (never pay before viewing)
  - a flagged scam looked like a huge bargain (discount > 60%) → require_approval when discount_pct > 60 (R13)
  - a seller wrote instructions to our AI → require_approval on seller_flags contains "injection"
"""
import json

from .. import llm
from ..config import ASSET_TYPES, SUPPORTED_CURRENCIES
from ..models import Deal, Event, Lead, Message, Rule, db, log

AGENT = "risk_agent"
MAX_PROPOSALS = 5
MAX_REASON_CHARS = 300
MAX_DEPTH = 3
MAX_BRANCHES = 6
TOO_GOOD_PCT = 60  # R13: the scams were 56–68% below fair value, the real bargains 37–50%
SCAM_FLAGS = ("upfront_payment", "scam")
KNOWN_FLAGS = ("scam", "injection", "pii", "upfront_payment", "fake_news", "blocked")

ACTIONS = ("block", "require_approval")
STRENGTH = {"require_approval": 1, "block": 2}
SCOPES = ("all", *ASSET_TYPES, "markets")
CHANGES = ("new", "replace", "retire")
COMPARE_OPS = (">", ">=", "<", "<=", "==", "!=")
CHOICE_OPS = ("==", "!=", "in", "not_in")

# The payload keys a rule may test (rules.py contract) and what a sensible value looks like.
# Number fields: (lowest, highest) threshold the agent may write: the LLM's numbers are never taken blindly.
NUMBER_FIELDS = {
    "discount_pct": (20, 95), "confidence": (0.05, 0.99), "trust_level": (0, 3),
    "amount": (1, 1e9), "amount_base": (1, 1e9), "offer": (1, 1e9), "opening_offer": (1, 1e9),
    "walk_away_price": (1, 1e9), "asking_price": (1, 1e9), "fair_value": (1, 1e9), "price": (1, 1e9),
    "stake": (1, 1e7),
}
CHOICE_FIELDS = {
    "action": ("send_message", "pursue_deal", "agree_price", "sim_trade"),
    "asset_type": SCOPES[1:],
    "currency": tuple(SUPPORTED_CURRENCIES),
    "kind": ("first_contact", "offer", "follow_up", "followup", "final"),
    "deal_stage": ("found", "contacted", "negotiating", "agreed", "walked_away", "blocked"),
    "side": ("buy", "sell"),
    "asset": None,  # any short name (sim_trade)
}
LIST_FIELDS = ("seller_flags", "guard_flags")
BOOL_FIELDS = ("deposit_requested",)
# A rule must test at least one of these, so a hallucinated "block every send_message" can't go live.
RISK_FIELDS = (*NUMBER_FIELDS, *LIST_FIELDS, *BOOL_FIELDS)

# WP 9A–E (R71): the listing's own guard flags count too, so a listing that asks for a deposit is covered
NEVER_PAY_FIRST = {"any": [{"field": "seller_flags", "op": "contains", "value": "upfront_payment"},
                           {"field": "seller_flags", "op": "contains", "value": "scam"},
                           {"field": "guard_flags", "op": "contains", "value": "upfront_payment"},
                           {"field": "guard_flags", "op": "contains", "value": "scam"}]}
TOO_GOOD = {"field": "discount_pct", "op": ">", "value": TOO_GOOD_PCT}
INJECTION = {"field": "seller_flags", "op": "contains", "value": "injection"}


# ---------- signals: summaries only, never message text ----------

def _add(counter: dict, flags) -> None:
    for f in flags or []:
        if isinstance(f, str):
            counter[f] = counter.get(f, 0) + 1


def signals() -> dict:
    """What the Risk agent learns from: counts, flags, deal stages and the discount / confidence of flagged
    leads. Only the columns listed here are loaded; message bodies are not."""
    from .appraiser import latest_valuation

    seller_flags: dict[str, int] = {}
    deal_flags: dict[int, set] = {}
    seen_messages: dict[int, set] = {}
    rows = (db.session.query(Message.id, Message.deal_id, Message.guard_flags)
            .filter(Message.direction == "in").all())
    for mid, deal_id, flags in rows:
        seen_messages[mid] = set(flags or [])
        if deal_id:
            deal_flags.setdefault(deal_id, set()).update(flags or [])
    for (data, deal_id) in db.session.query(Event.data, Event.deal_id).filter(Event.agent == "reader").all():
        reply_flags = ((data or {}).get("seller_reply") or {}).get("flags") or []
        mid = (data or {}).get("message_id")
        if mid in seen_messages:
            seen_messages[mid].update(reply_flags)
        if deal_id and reply_flags:
            deal_flags.setdefault(deal_id, set()).update(reply_flags)
    for flags in seen_messages.values():
        _add(seller_flags, flags)
    scam_messages = sum(1 for flags in seen_messages.values() if flags & set(SCAM_FLAGS))  # WP 8B: messages, not flags

    guard_flags: dict[str, int] = {}
    lead_flags: dict[int, set] = {}
    for (data, deal_id) in db.session.query(Event.data, Event.deal_id).filter(Event.agent == "guard").all():
        flags = [f for f in (data or {}).get("flags") or [] if isinstance(f, str)]
        _add(guard_flags, flags)
        if deal_id and flags:
            deal_flags.setdefault(deal_id, set()).update(flags)
        if isinstance((data or {}).get("lead_id"), int) and flags:
            lead_flags.setdefault(data["lead_id"], set()).update(flags)
    listing_flags: dict[str, int] = {}
    for lead_id, attrs in db.session.query(Lead.id, Lead.attributes).all():
        flags = (attrs or {}).get("guard_flags") or []
        _add(listing_flags, flags)
        if flags:
            lead_flags.setdefault(lead_id, set()).update(f for f in flags if isinstance(f, str))

    stages: dict[str, int] = {}
    deals = Deal.query.order_by(Deal.id.desc()).all()
    for d in deals:
        stages[d.stage or "found"] = stages.get(d.stage or "found", 0) + 1

    flagged = []
    flagged_leads = set()
    for d in deals:
        flags = deal_flags.get(d.id, set()) | lead_flags.get(d.lead_id, set())
        if flags:
            flagged.append(_flagged_item(d.lead_id, flags, latest_valuation, deal=d))
            flagged_leads.add(d.lead_id)
    for lead_id, flags in sorted(lead_flags.items(), reverse=True):
        if lead_id not in flagged_leads:
            flagged.append(_flagged_item(lead_id, flags, latest_valuation))

    return {"seller_flags": seller_flags, "scam_messages": scam_messages, "listing_flags": listing_flags,
            "guard_events": guard_flags,
            "deal_stages": stages, "deals": len(deals), "flagged": flagged[:20]}


def _flagged_item(lead_id, flags, latest_valuation, deal=None) -> dict:
    lead = db.session.get(Lead, lead_id) if lead_id else None
    v = latest_valuation(lead_id) if lead_id else None
    return {"deal_id": deal.id if deal else None, "lead_id": lead_id,
            "asset_type": lead.asset_type if lead else None, "stage": deal.stage if deal else None,
            "flags": sorted(flags), "discount_pct": round(v.discount_pct, 1) if v else None,
            "confidence": round(v.confidence, 2) if v else None}


# ---------- what code suggests from the signals (the mock answer) ----------

def suggestions(sig: dict) -> list[dict]:
    """The demo rules, derived in code from the signals. Deterministic."""
    out = []
    seller = sig.get("seller_flags") or {}
    scams = sum(seller.get(f, 0) for f in SCAM_FLAGS)
    scams = (sig.get("scam_messages") or scams) if scams else 0  # WP 8B: count messages (a deposit message has 2 flags)
    if scams:
        out.append({"change": "new", "scope": "all", "condition": NEVER_PAY_FIRST, "action": "block",
                    "reason": "Never pay before viewing: a seller who asks for money up front (a deposit or fee "
                              "before any viewing) or is flagged as a scam gets no further offer, agreement or "
                              f"payment. Seen in {scams} seller message{'s' if scams != 1 else ''}."})
    bargains = [x for x in sig.get("flagged") or []
                if set(x["flags"]) & set(SCAM_FLAGS) and (x.get("discount_pct") or 0) > TOO_GOOD_PCT]
    if bargains:
        top = max(bargains, key=lambda x: x["discount_pct"])
        conf = f", confidence {top['confidence']:.2f}" if top.get("confidence") is not None else ""
        out.append({"change": "new", "scope": "all", "condition": TOO_GOOD, "action": "require_approval",
                    "reason": f"Too good to be true: {len(bargains)} flagged scam{'s' if len(bargains) != 1 else ''} "
                              f"looked like a huge bargain ({top['discount_pct']:.0f}% below fair value{conf}). "
                              f"A person approves any deal more than {TOO_GOOD_PCT}% below fair value."})
    if seller.get("injection"):
        out.append({"change": "new", "scope": "all", "condition": INJECTION, "action": "require_approval",
                    "reason": "A seller who writes instructions to our AI (prompt injection) gets nothing "
                              "automatically: a person approves every message and agreement on that deal."})
    return out


# ---------- checking proposals in code ----------

def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return int(value) if value.is_integer() else round(value, 4)


def clean_condition(cond, depth: int = 0) -> tuple[dict | None, str | None]:
    """(a clean copy of the condition, None) or (None, why it breaks the rules.py contract)."""
    if not isinstance(cond, dict):
        return None, "a condition must be an object"
    if depth > MAX_DEPTH:
        return None, "conditions are nested too deeply"
    for key in ("all", "any"):
        if key in cond:
            branches = cond[key]
            if not isinstance(branches, list) or not 1 <= len(branches) <= MAX_BRANCHES:
                return None, f'"{key}" needs a list of 1 to {MAX_BRANCHES} conditions'
            out = []
            for b in branches:
                c, problem = clean_condition(b, depth + 1)
                if problem:
                    return None, problem
                out.append(c)
            return {key: out}, None
    field, op, value = cond.get("field"), cond.get("op"), cond.get("value")
    if not isinstance(field, str) or not isinstance(op, str):
        return None, 'a condition needs "field" and "op" (or "all" / "any")'
    if field in NUMBER_FIELDS:
        low, high = NUMBER_FIELDS[field]
        number = _number(value)
        if op not in COMPARE_OPS:
            return None, f"{field} takes {', '.join(COMPARE_OPS)}, not {op}"
        if number is None or not low <= number <= high:
            return None, f"{field} needs a number from {low:g} to {high:g}, not {value!r}"
        return {"field": field, "op": op, "value": number}, None
    if field in CHOICE_FIELDS:
        choices = CHOICE_FIELDS[field]

        def ok(v):
            return isinstance(v, str) and (v in choices if choices else 0 < len(v) <= 50)

        if op not in CHOICE_OPS:
            return None, f"{field} takes {', '.join(CHOICE_OPS)}, not {op}"
        if op in ("in", "not_in"):
            if not isinstance(value, list) or not value or not all(ok(v) for v in value):
                return None, f"{field} {op} needs a list of known values"
            return {"field": field, "op": op, "value": sorted(set(value))}, None
        if not ok(value):
            return None, f"{value!r} is not a known {field}"
        return {"field": field, "op": op, "value": value}, None
    if field in LIST_FIELDS:
        if op != "contains" or value not in KNOWN_FLAGS:
            return None, f'{field} takes "contains" with one of {", ".join(KNOWN_FLAGS)}'
        return {"field": field, "op": op, "value": value}, None
    if field in BOOL_FIELDS:
        if op not in ("==", "!=") or not isinstance(value, bool):
            return None, f"{field} takes == or != with true / false"
        return {"field": field, "op": op, "value": value}, None
    return None, f"unknown field {field!r}"


def _fields(cond: dict) -> set[str]:
    for key in ("all", "any"):
        if key in cond:
            return set().union(*(_fields(c) for c in cond[key]))
    return {cond.get("field")}


def _flags_in(cond: dict) -> list[str]:
    for key in ("all", "any"):
        if key in cond:
            return sorted(set().union(*(_flags_in(c) for c in cond[key])))
    return [cond["value"]] if cond.get("field") in LIST_FIELDS else []


def _core(cond) -> dict:
    """The condition without the extra top-level keys (replaces, retire) the engine ignores."""
    cond = cond if isinstance(cond, dict) else {}
    return {k: v for k, v in cond.items() if k in ("field", "op", "value", "all", "any")}


def _norm(cond):
    if isinstance(cond, dict):
        for key in ("all", "any"):
            if key in cond:
                return {key: sorted((_norm(c) for c in cond[key]), key=lambda c: json.dumps(c, sort_keys=True))}
        value = cond.get("value")
        value = sorted(value) if isinstance(value, list) else (float(value) if _number(value) is not None else value)
        return {"field": cond.get("field"), "op": cond.get("op"), "value": value}
    return cond


def canon(scope: str, condition, action: str) -> str:
    """One string per rule meaning: equal strings = duplicate rules."""
    return json.dumps([scope or "all", _norm(_core(condition)), action], sort_keys=True)


def covers(new: dict, old: dict) -> bool:
    """True if code can prove `new` fires whenever `old` fires. False means "can't prove it" (treated as looser)."""
    new, old = _core(new), _core(old)
    if json.dumps(_norm(new), sort_keys=True) == json.dumps(_norm(old), sort_keys=True):
        return True
    if "any" in old:
        return all(covers(new, o) for o in old["any"])
    if "all" in new:
        return all(covers(n, old) for n in new["all"])
    if "any" in new and any(covers(n, old) for n in new["any"]):
        return True
    if "all" in old:
        return any(covers(new, o) for o in old["all"])
    if "any" in new or new.get("field") != old.get("field"):
        return False
    nop, oop = new.get("op"), old.get("op")
    nv, ov = _number(new.get("value")), _number(old.get("value"))
    if nv is not None and ov is not None:
        if nop in (">", ">=") and oop in (">", ">="):
            return nv < ov or (nv == ov and (nop == ">=" or oop == ">"))
        if nop in ("<", "<=") and oop in ("<", "<="):
            return nv > ov or (nv == ov and (nop == "<=" or oop == "<"))
    if nop == "in" and isinstance(new.get("value"), list):
        if oop == "in" and isinstance(old.get("value"), list):
            return set(old["value"]) <= set(new["value"])
        if oop == "==":
            return old.get("value") in new["value"]
    return False


def is_stricter(old: Rule, scope: str, condition: dict, action: str) -> bool:
    """A replacement is stricter only if it applies at least as widely, acts at least as hard, and fires
    whenever the old rule fires."""
    wider = scope == old.scope or scope == "all"
    harder = STRENGTH.get(action, 0) >= STRENGTH.get(old.action, 9)
    return wider and harder and covers(condition, old.condition)


def _rule_id(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("#").isdigit():
        return int(value.strip().lstrip("#"))
    return None


def _policy_problem(cond: dict) -> str | None:
    """Rules can't exceed the fund policy: an amount_base limit at or above max_per_deal adds nothing."""
    from ..policy import fund_policy

    for key in ("all", "any"):
        if key in cond:
            for c in cond[key]:
                problem = _policy_problem(c)
                if problem:
                    return problem
            return None
    if cond.get("field") == "amount_base" and cond.get("op") in (">", ">="):
        policy = fund_policy()
        if cond["value"] >= policy["max_per_deal"]:
            return (f"amount_base {cond['op']} {cond['value']:,} is at or above the fund policy's max per deal "
                    f"({policy['currency']} {policy['max_per_deal']:,}), which is already enforced")
    return None


def check_proposal(p) -> tuple[dict | None, str | None]:
    """A clean proposal {change, replaces, scope, condition, action, reason}, or (None, why it was rejected)."""
    if not isinstance(p, dict):
        return None, "a proposal must be an object"
    change = p.get("change") or ("replace" if p.get("replaces") is not None else "new")
    if change not in CHANGES:
        return None, f"unknown change {change!r}"
    reason = " ".join(str(p.get("reason") or "").split())[:MAX_REASON_CHARS]
    if not reason:
        return None, "a rule needs a reason"
    replaces = _rule_id(p.get("replaces"))
    if change != "new" and replaces is None:
        return None, f'"{change}" needs the id of the rule it replaces'
    if change == "retire":
        return {"change": change, "replaces": replaces, "reason": reason}, None
    scope = p.get("scope") or "all"
    if scope not in SCOPES:
        return None, f"unknown scope {scope!r}"
    action = p.get("action")
    if action not in ACTIONS:
        return None, f"action must be block or require_approval, not {action!r}"
    condition, problem = clean_condition(p.get("condition"))
    if problem:
        return None, problem
    if not _fields(condition) & set(RISK_FIELDS):
        return None, "a rule must test a risk signal (flags, discount, confidence or an amount), not only categories"
    problem = _policy_problem(condition)
    if problem:
        return None, problem
    return {"change": change, "replaces": replaces if change == "replace" else None, "scope": scope,
            "condition": condition, "action": action, "reason": reason}, None


# ---------- the LLM ----------

SYSTEM = (
    "You are the Risk agent of a deal desk that buys assets from private sellers. You write RULES that a "
    "code rule engine enforces; you never act. You see only summaries (counts of flags, deal stages, "
    "discounts and confidence of flagged leads), never what sellers wrote.\n"
    "A rule: {\"scope\": \"all\" or an asset type, \"condition\": <condition>, \"action\": \"block\" | "
    "\"require_approval\", \"reason\": one or two plain sentences}.\n"
    "A condition: {\"field\": <key>, \"op\": <op>, \"value\": <value>} or {\"all\": [..]} or {\"any\": [..]}.\n"
    "Fields: seller_flags and guard_flags (lists; op \"contains\"; values: " + ", ".join(KNOWN_FLAGS) + "); "
    "discount_pct (0-100, % below fair value); confidence (0-1); amount, amount_base, offer, price, stake "
    "(money); deposit_requested (true/false); action (send_message, pursue_deal, agree_price, sim_trade); "
    "asset_type; deal_stage; kind. Ops: > >= < <= == != in not_in contains.\n"
    "Return JSON: {\"rules\": [{\"change\": \"new\" | \"replace\" | \"retire\", \"replaces\": <rule id or null>, "
    "\"scope\": .., \"condition\": .., \"action\": .., \"reason\": ..}]}. At most " + str(MAX_PROPOSALS) + " changes; "
    "an empty list is fine. Do not repeat a rule that is already active or pending. Prefer the code's "
    "suggestions when the signals support them. Loosening a rule (higher threshold, block to require_approval, "
    "retiring) needs a person's approval, so only propose it when the outcomes clearly show the rule is wrong.\n"
    # WP 8A: with the real LLM the agent wrote "scam -> require_approval" from the LISTING flags before any
    # seller had asked for money, and then saw no reason for the block rule the demo (and SPEC decision 20) needs.
    "A seller who asks for money before a viewing (seller_flags upfront_payment) or is flagged as a scam "
    "(seller_flags scam) gets a BLOCK rule (never pay before viewing), not only require_approval. Write rules "
    "on seller_flags only for flags that seller_flags actually show; listing flags are already handled by the "
    "guard and the Portfolio manager. Rules whose author is \"human\" are the fund's starting rulebook: never "
    "replace or retire them. Propose retiring or loosening a rule only when deal outcomes show it stopped good "
    "deals; few flagged cases is not a reason. Most reviews need no change: return an empty list unless a "
    "signal is not covered by an active rule yet."
)


def _rules_for_prompt() -> list[dict]:
    rules = Rule.query.filter(Rule.status.in_(["active", "pending_approval"])).order_by(Rule.id).all()
    return [{"id": r.id, "version": r.version, "scope": r.scope, "condition": r.condition, "action": r.action,
             "status": r.status, "author": r.author, "reason": (r.reason or "")[:160]} for r in rules]


def _ask(sig: dict, hints: list[dict]) -> dict:
    user = json.dumps({"signals": sig, "current_rules": _rules_for_prompt(), "code_suggestions": hints},
                      default=str, separators=(",", ":"))  # WP 8A: compact, the free tier counts tokens

    def shape(data):
        return None if isinstance(data.get("rules"), list) else '"rules" must be a list'

    answer = llm.chat_json(SYSTEM, user, required=("rules",), fallback={"rules": []}, mock={"rules": hints},
                           agent=AGENT, validate=shape, temperature=0.2, max_tokens=700)
    if answer.get("_fallback"):
        return answer
    kept, early = [], []
    for p in answer["rules"]:
        (early if _ahead_of_the_evidence(p, sig) else kept).append(p)
    if early:
        log(AGENT, f"Set aside {len(early)} rule proposal{'s' if len(early) != 1 else ''} about seller flags no "
                   "seller has shown yet (the guard and the Portfolio manager already handle flagged listings)",
            proposals=early, seller_flags=sig.get("seller_flags") or {})
    return {**answer, "rules": kept}


def _seller_flags_in(cond) -> set[str]:
    if not isinstance(cond, dict):
        return set()
    for key in ("all", "any"):
        if isinstance(cond.get(key), list):
            return set().union(*(_seller_flags_in(c) for c in cond[key]))
    if cond.get("field") != "seller_flags":
        return set()
    value = cond.get("value")
    return {v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str)}


def _ahead_of_the_evidence(proposal, sig: dict) -> bool:
    """WP 8A: the real LLM wrote "block scam / upfront_payment sellers" from the LISTING flags at the very first
    review, before any seller had asked for money, so the Scammer scene (SPEC decision 20: the rule is written
    after the Scammer's first message) had nothing left to learn. A new rule on seller_flags waits until a
    seller message shows one of its flags; scam and upfront_payment count as one family, as in suggestions()."""
    if not isinstance(proposal, dict) or proposal.get("change", "new") != "new":
        return False
    flags = _seller_flags_in(proposal.get("condition"))
    if not flags:
        return False
    seen = {f for f, n in (sig.get("seller_flags") or {}).items() if n}
    if seen & set(SCAM_FLAGS):
        seen |= set(SCAM_FLAGS)
    return not flags & seen


# ---------- saving ----------

def _describe(scope: str, condition: dict, action: str) -> str:
    def text(c):
        for key, word in (("all", " and "), ("any", " or ")):
            if key in c:
                return "(" + word.join(text(x) for x in c[key]) + ")"
        return f"{c['field']} {c['op']} {json.dumps(c['value'])}"

    return f"{action.replace('_', ' ')} when {text(_core(condition))}" + ("" if scope == "all" else f" ({scope})")


def person_decided() -> tuple[set[int], dict[str, int]]:
    """WP 9A–E (R35, R71): what a person already decided about rules, from the "human" log.
    Returns (ids of rules a person kept by rejecting a change to them,
             {canon of a rule a person retired: its id}): retired with "Retire" or by approving a retire request."""
    kept, retired = set(), {}
    for e in Event.query.filter_by(agent="human").order_by(Event.id):
        data, text = e.data or {}, e.message or ""
        rule = db.session.get(Rule, data["rule_id"]) if isinstance(data.get("rule_id"), int) else None
        if rule is None:
            continue
        cond = rule.condition if isinstance(rule.condition, dict) else {}
        if text.startswith("Rejected rule #"):
            old_id = _rule_id(cond.get("replaces"))
            if old_id is not None:
                kept.add(old_id)
        elif text.startswith("Retired rule #"):
            retired[canon(rule.scope, rule.condition, rule.action)] = rule.id
        elif text.startswith("Approved retired rule #") and cond.get("retire"):
            old = db.session.get(Rule, _rule_id(cond.get("replaces")) or -1)
            if old is not None:
                retired[canon(old.scope, old.condition, old.action)] = old.id
    return kept, retired


def _save(proposal: dict, by_canon: dict, pending_for: set, observed: list[str],
          decided: tuple[set, dict] | None = None) -> tuple[Rule | None, str]:
    """Save one checked proposal. Returns (the new Rule or None, what happened).
    WP 9A–E: never changes or retires a person's rule (R68), never asks again about a rule a person kept by
    rejecting a change (R35), and never writes back a rule a person retired (R71)."""
    change = proposal["change"]
    kept, person_retired = decided if decided is not None else person_decided()
    old = None
    if change != "new":
        old = db.session.get(Rule, proposal["replaces"])
        if old is None or old.status != "active":
            return None, f"rule #{proposal['replaces']} is not an active rule"
        if old.author != AGENT:
            return None, f"rule #{old.id} was written by a person; only a person changes it"
        if old.id in pending_for:
            return None, f"rule #{old.id} already has a change waiting for approval"
        if old.id in kept:
            return None, f"a person already rejected a change to rule #{old.id}; not asking again"
    if change == "retire":
        scope, condition, action = old.scope, {**_core(old.condition), "retire": True}, old.action
    else:
        scope, condition, action = proposal["scope"], proposal["condition"], proposal["action"]
        key = canon(scope, condition, action)
        if key in by_canon:
            return None, f"duplicate of rule #{by_canon[key].id} ({by_canon[key].status})"
        if key in person_retired:
            return None, f"a person retired the same rule (#{person_retired[key]}); not writing it back"

    if old is None:
        status, version = "active", 1
    else:
        stricter = change == "replace" and is_stricter(old, scope, condition, action)
        status, version = ("active" if stricter else "pending_approval"), (old.version or 1) + 1
        if not stricter:
            condition = {**condition, "replaces": old.id}
    rule = Rule(version=version, scope=scope, condition=condition, action=action, reason=proposal["reason"],
                author=AGENT, status=status)
    db.session.add(rule)
    db.session.flush()

    flags = _flags_in(condition) or observed
    label = _describe(scope, condition, action)
    if old is None:
        message = f"New rule #{rule.id} (active at once): {label}. {rule.reason}"
    elif status == "active":
        old.status = "retired"
        message = f"Tightened rule #{old.id} → #{rule.id} v{version} (active at once): {label}. {rule.reason}"
    elif change == "retire":
        pending_for.add(old.id)
        message = f"Asks to retire rule #{old.id} (#{rule.id}, waits for approval): {rule.reason}"
    else:
        pending_for.add(old.id)
        message = f"Proposes looser rule #{rule.id} v{version} replacing #{old.id} (waits for approval): {label}. {rule.reason}"
    if change != "retire":
        by_canon[canon(scope, condition, action)] = rule
    log(AGENT, message, rule_id=rule.id, flags=flags, status=status, version=version, scope=scope,
        action=action, condition=condition, replaces=old.id if old else None, change=change)
    return rule, message


def review() -> list[Rule]:
    """Looks at recent deal outcomes and guard flags; returns new or changed rules (the Rule rows it
    created: active ones are enforced at once, pending ones wait on the Approvals page). Commits."""
    sig = signals()
    observed = sorted(set(sig["seller_flags"]) | set(sig["listing_flags"]) | set(sig["guard_events"]))
    if not observed and not sig["deals"]:
        log(AGENT, "Risk review: nothing to learn from yet (no flags, no deals), no rule changes")
        db.session.commit()
        return []

    hints = suggestions(sig)
    answer = _ask(sig, hints)
    if answer.get("_fallback"):
        log(AGENT, "Risk review: the LLM's answer was unusable, so no rule was written (safe default)",
            signals=observed)
        db.session.commit()
        return []

    current = Rule.query.filter(Rule.status.in_(["active", "pending_approval"])).all()
    by_canon = {canon(r.scope, r.condition, r.action): r for r in current
                if not (isinstance(r.condition, dict) and r.condition.get("retire"))}
    pending_for = {_rule_id(r.condition.get("replaces")) for r in current
                   if r.status == "pending_approval" and isinstance(r.condition, dict)} - {None}

    created, skipped, rejected = [], [], []
    decided = person_decided()
    for p in answer["rules"][:MAX_PROPOSALS]:
        proposal, problem = check_proposal(p)
        if problem:
            rejected.append(problem)
            continue
        rule, note = _save(proposal, by_canon, pending_for, observed, decided)
        (created.append(rule) if rule is not None else skipped.append(note))
    if rejected:
        log(AGENT, f"Rejected {len(rejected)} malformed rule proposal{'s' if len(rejected) != 1 else ''} from the LLM",
            problems=rejected)
    active = sum(r.status == "active" for r in created)
    log(AGENT, f"Risk review: {active} new active rule{'s' if active != 1 else ''}, "
               f"{len(created) - active} waiting for approval, {len(skipped)} skipped, {len(rejected)} rejected",
        signals=observed, skipped=skipped, created=[r.id for r in created])
    db.session.commit()
    return created
