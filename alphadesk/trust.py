"""Trust levels and the approval queue (WP 4D). Plain code: decides whether an outgoing message may leave
by itself, and carries out the human clicks on the Approvals page (Approve / Edit / Reject, rule changes).

SPEC §5, as implemented here:

    0 · Suggest              every message stays a `draft`; a person sends everything.
    1 · Approve each         every message is `pending_approval` until a person clicks Approve. (default)
    2 · Auto first contact   the FIRST message of a deal (the opening, with the Portfolio manager's opening
                             offer) is sent by itself; every later message waits (any price offer needs approval).
    3 · Autonomous           the Closer's messages are sent by itself, within limits; a message that agrees to
                             the final deal (kind="final") waits for a person.

An automatic send (levels 2–3) also needs ALL of these, checked in code; otherwise the message is held:
  - every amount in the text is the asking price or at most min(walk-away price, asking price), and the
    last amount (the one the seller reads as our offer) is within that limit (AGENTS.md rule 5);
  - the deal is not blocked or walked away, and the message has no guard flags;
  - the rule engine (`rules.check("send_message", ...)`, WP 5B) allows it and does not ask for approval.
    If the rule engine is not built yet or raises, the message is HELD: never auto-send on an error.

A person's Approve also re-checks the amounts and asks the rule engine: a rule that blocks wins over the
click (SPEC §1 "rules can veto anything"). When the rule engine is not built yet the click goes through.

    trust_level() -> int                              the Setting, 0–3 (anything invalid -> 1, the safe default)
    decide(msg, deal=None, kind=None) -> Decision      pure decision, changes nothing
    apply(msg, deal=None, kind=None) -> Decision       sets the status, logs, and sends if allowed (commits if sent)
    approve(msg) / edit_and_approve(msg, body) / reject(msg) -> (ok, note)     the human clicks; log as "human"
    approve_rule(rule) / reject_rule(rule) -> (ok, note)
    offer_problem(body, deal, lead) -> str | None      why a text's amounts break the walk-away limit
    queue() -> list[dict]                              what the Approvals page shows

`kind`: "first_contact" | "offer" | "follow_up" | "final". Left out, it is worked out from the thread and the
text. The stricter reading always wins: "first_contact" only counts when nothing was sent on the deal yet,
and a "follow_up" that names an amount counts as an "offer". 6A must pass kind="final" when a message
accepts or agrees a price.
"""
from dataclasses import dataclass

from .models import Contact, Deal, Event, Lead, Message, Rule, Setting, db, log

AGENT = "trust"
HUMAN = "human"
LEVELS = {
    0: "Suggest: the Closer only drafts, a person sends everything",
    1: "Approve each: every message waits for a person's Approve",
    2: "Auto first contact: the first message goes by itself, any later offer needs approval",
    3: "Autonomous: negotiates alone within limits, a person approves the final deal",
}
KINDS = ("first_contact", "offer", "follow_up", "final")
CLOSED_STAGES = ("walked_away", "blocked")


@dataclass
class Decision:
    auto_send: bool
    status: str  # "draft" | "pending_approval" | "sent"
    reason: str
    level: int
    kind: str


def trust_level() -> int:
    """The trust level from Settings, falling back to DEFAULT_SETTINGS. Anything that isn't 0–3 counts as 1."""
    from .config import DEFAULT_SETTINGS

    setting = db.session.get(Setting, "trust_level")
    value = setting.value if setting is not None else DEFAULT_SETTINGS.get("trust_level", 1)
    try:
        level = int(value)
    except (TypeError, ValueError):
        return 1
    return level if level in LEVELS else 1


def _deal_and_lead(msg: Message, deal: Deal | None) -> tuple[Deal | None, Lead | None]:
    if deal is None and msg.deal_id:
        deal = db.session.get(Deal, msg.deal_id)
    lead = db.session.get(Lead, deal.lead_id) if deal is not None and deal.lead_id else None
    return deal, lead


def offer_limit(deal: Deal | None, lead: Lead | None) -> float | None:
    """The highest amount we may offer: the walk-away price, and never more than the asking price."""
    if deal is None or deal.walk_away_price is None:
        return None
    limit = deal.walk_away_price
    if lead is not None and lead.asking_price:
        limit = min(limit, lead.asking_price)
    return limit


def offer_problem(body: str, deal: Deal | None, lead: Lead | None) -> str | None:
    """None if the amounts in `body` respect the walk-away price, else a sentence saying why not.

    Allowed: the asking price (to quote it) and any amount up to the limit. The LAST amount is what the seller
    reads as our offer, so it must be within the limit. WP 9A–E (R26): a bare number that reads as a price
    ("1200 works", "1.2k it is") counts too (money.loose_amounts); years, units, labels and the numbers in the
    listing's title don't.
    """
    from .money import fmt, loose_amounts

    found = loose_amounts(body or "", ignore=lead.title if lead is not None else "")
    if not found:
        return None
    limit = offer_limit(deal, lead)
    currency = lead.currency if lead is not None else "USD"
    if limit is None:
        return "this message has no deal with a walk-away price, so it may not name an amount"
    asking = lead.asking_price if lead is not None else None
    walk = fmt(deal.walk_away_price, currency)
    for value in found:
        if value > limit and value != asking:
            return f"it names {fmt(value, currency)}, above the walk-away price {walk}"
    if found[-1] > limit:
        return (f"the seller reads the last amount ({fmt(found[-1], currency)}) as our offer, and it is above "
                f"the walk-away price {walk}")
    return None


def _sent_before(msg: Message, deal: Deal | None) -> bool:
    if deal is None:
        return False
    q = Message.query.filter_by(deal_id=deal.id, direction="out", status="sent")
    if msg.id is not None:
        q = q.filter(Message.id != msg.id)
    return q.first() is not None


def classify(msg: Message, deal: Deal | None = None, kind: str | None = None) -> str:
    """The kind of an outgoing message; the stricter reading wins over the caller's `kind`."""
    from .money import amounts

    deal, _lead = _deal_and_lead(msg, deal)
    if kind == "final":
        return "final"
    first = not _sent_before(msg, deal)
    if kind == "first_contact" and first:
        return "first_contact"
    if kind is None and first:
        return "first_contact"
    if amounts(msg.body or "") or kind == "offer" or kind == "first_contact":
        return "offer"
    return "follow_up"


def _payload(msg: Message, deal: Deal | None, lead: Lead | None, kind: str, level: int, by: str) -> dict:
    """What the rule engine (5B) gets for action "send_message"."""
    from .money import amounts

    found = amounts(msg.body or "")
    valuation = None
    if lead is not None:
        from .agents.appraiser import latest_valuation

        valuation = latest_valuation(lead.id)
    return {
        "message_id": msg.id, "deal_id": deal.id if deal else None, "contact_id": msg.contact_id,
        "lead_id": lead.id if lead else None, "asset_type": lead.asset_type if lead else None,
        "currency": lead.currency if lead else None, "asking_price": lead.asking_price if lead else None,
        "offer": found[-1] if found else None, "amounts": found,
        "opening_offer": deal.opening_offer if deal else None,
        "walk_away_price": deal.walk_away_price if deal else None,
        "fair_value": valuation.fair_value if valuation else None,
        "discount_pct": valuation.discount_pct if valuation else None,
        "confidence": valuation.confidence if valuation else None,
        "deal_stage": deal.stage if deal else None, "guard_flags": list(msg.guard_flags or []),
        "kind": kind, "trust_level": level, "by": by,
    }


def _rule_check(payload: dict):
    """(verdict, error). error is "not built" while 5B is a stub, or the exception text if it raised."""
    from . import rules

    try:
        return rules.check("send_message", payload), None
    except NotImplementedError:
        return None, "not built"
    except Exception as exc:  # a broken rule engine must never let a message out by itself
        return None, f"{type(exc).__name__}: {exc}"


def decide(msg: Message, deal: Deal | None = None, kind: str | None = None) -> Decision:
    """May this outgoing message be sent without a person? Changes nothing."""
    level = trust_level()
    deal, lead = _deal_and_lead(msg, deal)
    kind = classify(msg, deal, kind)

    def hold(reason):
        return Decision(False, "draft" if level == 0 else "pending_approval", reason, level, kind)

    if level == 0:
        return hold("Trust level 0 (suggest): a person sends every message.")
    if level == 1:
        return hold("Trust level 1: every message waits for Approve.")
    if level == 2 and kind != "first_contact":
        return hold("Trust level 2: only the first message to a seller goes by itself; this one waits.")
    if level == 3 and kind == "final":
        return hold("Trust level 3: a person approves the final deal.")
    if deal is None:
        return hold("Not part of a deal, so it waits for a person.")
    if deal.stage in CLOSED_STAGES:
        return hold(f"The deal is {deal.stage.replace('_', ' ')}, so nothing goes out by itself.")
    if msg.guard_flags:
        return hold(f"Guard flags ({', '.join(msg.guard_flags)}), so it waits for a person.")
    problem = offer_problem(msg.body, deal, lead)
    if problem:
        return hold(f"Held: {problem}.")
    verdict, error = _rule_check(_payload(msg, deal, lead, kind, level, "auto"))
    if error == "not built":
        return hold("The rule engine (WP 5B) is not built yet, so nothing is sent automatically.")
    if error:
        return hold(f"The rule engine failed ({error}), so it waits for a person.")
    if not getattr(verdict, "allowed", False):
        return hold("Blocked by a rule: " + ("; ".join(verdict.reasons) if verdict and verdict.reasons else "no reason given"))
    if verdict.needs_approval:
        return hold("A rule asks for approval: " + ("; ".join(verdict.reasons) or "no reason given"))
    label = "first message" if kind == "first_contact" else kind.replace("_", " ")
    return Decision(True, "sent", f"Trust level {level}: {label} within limits, sent automatically.", level, kind)


def _mark_contacted(deal: Deal | None) -> None:
    """found -> contacted when the deal's first message leaves (WP 6A: through deal_stages, so it is logged)."""
    from .deal_stages import set_stage

    if deal is not None and (deal.stage or "found") == "found":
        set_stage(deal, "contacted", AGENT, "The first message to the seller was sent")


def apply(msg: Message, deal: Deal | None = None, kind: str | None = None) -> Decision:
    """Route an outgoing message through the trust level: hold it (draft / pending_approval) or send it.
    Logs the decision. Commits only when it sends (the channel commits)."""
    from .channel import DummyChannel

    deal, _lead = _deal_and_lead(msg, deal)
    decision = decide(msg, deal, kind)
    db.session.add(msg)
    db.session.flush()
    log(AGENT, ("Auto-send: " if decision.auto_send else "Held for a person: ") + decision.reason,
        deal_id=deal.id if deal else None, message_id=msg.id, level=decision.level, kind=decision.kind,
        auto_send=decision.auto_send)
    if not decision.auto_send:
        msg.status = decision.status
        return decision
    msg.status = "pending_approval"  # the channel refuses nothing else but drafts; keep it consistent
    _mark_contacted(deal)
    DummyChannel("fund").send(msg)
    return decision


# ---------- the human clicks (Approvals page and the lead page) ----------

def approve(msg: Message) -> tuple[bool, str]:
    """A person approves a draft or a pending message: check it, then DummyChannel("fund").send it."""
    from .channel import DummyChannel

    if msg.direction != "out" or msg.status not in ("draft", "pending_approval"):
        return False, f"This message can't be sent (it is {msg.status})."
    deal, lead = _deal_and_lead(msg, None)
    if deal is not None and deal.stage in CLOSED_STAGES:
        log(HUMAN, f"Approve refused: the deal is {deal.stage}", deal_id=deal.id, message_id=msg.id)
        db.session.commit()
        return False, f"Not sent: the deal is {deal.stage.replace('_', ' ')}."
    problem = offer_problem(msg.body, deal, lead)
    if problem:
        log(HUMAN, f"Approve refused: {problem}", deal_id=deal.id if deal else None, message_id=msg.id)
        db.session.commit()
        return False, f"Not sent: {problem}."
    verdict, error = _rule_check(_payload(msg, deal, lead, classify(msg, deal), trust_level(), HUMAN))
    if error and error != "not built":
        log(HUMAN, f"Approve refused: the rule engine failed ({error})", deal_id=deal.id if deal else None,
            message_id=msg.id)
        db.session.commit()
        return False, "Not sent: the rule engine failed, try again."
    if verdict is not None and not verdict.allowed:
        reasons = "; ".join(verdict.reasons) or "no reason given"
        log(HUMAN, f"Approve refused, blocked by a rule: {reasons}", deal_id=deal.id if deal else None,
            message_id=msg.id, reasons=verdict.reasons)
        db.session.commit()
        return False, f"Not sent: blocked by a rule ({reasons})."
    contact = db.session.get(Contact, msg.contact_id)
    log(HUMAN, f"Approved the message to {contact.name if contact else 'the seller'}", deal_id=deal.id if deal else None,
        message_id=msg.id, was=msg.status, rule_engine="not built" if error else "checked")
    _mark_contacted(deal)
    DummyChannel("fund").send(msg)  # commits
    return True, "Approved and sent to the seller."


def edit_and_approve(msg: Message, body: str, subject: str | None = None) -> tuple[bool, str]:
    """A person rewrites the text, then approves it. An amount above the walk-away price is refused and
    nothing changes (AGENTS.md rule 5): the offer is still checked in code, whoever wrote it."""
    if msg.direction != "out" or msg.status not in ("draft", "pending_approval"):
        return False, f"This message can't be edited (it is {msg.status})."
    body = (body or "").replace("\r\n", "\n").strip()
    if not body:
        return False, "Not sent: the message is empty."
    deal, lead = _deal_and_lead(msg, None)
    problem = offer_problem(body, deal, lead)
    if problem:
        log(HUMAN, f"Edit refused: {problem}", deal_id=deal.id if deal else None, message_id=msg.id)
        db.session.commit()
        return False, f"Edit refused, nothing sent: {problem}."
    if body != msg.body or (subject is not None and subject.strip() != (msg.subject or "")):
        log(HUMAN, "Edited the message before approving", deal_id=deal.id if deal else None, message_id=msg.id,
            old_body=msg.body)
        msg.body = body
        if subject is not None and msg.subject is not None:
            msg.subject = subject.strip() or msg.subject
        db.session.flush()
    ok, note = approve(msg)
    if not ok:
        db.session.commit()  # keep the edit; the message stays in the queue
    return ok, ("Edited, approved and sent to the seller." if ok else note)


def reject(msg: Message, reason: str = "") -> tuple[bool, str]:
    if msg.direction != "out" or msg.status not in ("draft", "pending_approval"):
        return False, f"This message can't be rejected (it is {msg.status})."
    msg.status = "rejected"
    log(HUMAN, "Rejected a message" + (f": {reason.strip()}" if reason and reason.strip() else ""),
        deal_id=msg.deal_id, message_id=msg.id, reason=(reason or "").strip())
    db.session.commit()
    return True, "Rejected: the message will not be sent."


def _replaced_rule(rule: Rule) -> tuple[int | None, Rule | None]:
    """The id and row of the rule a pending change replaces (condition["replaces"], WP 5C), if any."""
    cond = rule.condition if isinstance(rule.condition, dict) else {}
    old_id = cond.get("replaces")
    if isinstance(old_id, bool) or not isinstance(old_id, int):
        return None, None
    return old_id, db.session.get(Rule, old_id)


def approve_rule(rule: Rule) -> tuple[bool, str]:
    """Activate a pending rule (one that loosens a limit, WP 5C). 5B's engine enforces active rules.
    A change with "replaces": <id> retires the rule it replaces; one with "retire": true only retires it
    (the request itself is then retired too, as the record of the change). If the replaced rule is no
    longer active the change is stale and is not applied: reject it and let the Risk agent ask again."""
    if rule.status != "pending_approval":
        return False, f"This rule is {rule.status}, not waiting for approval."
    old_id, old = _replaced_rule(rule)
    if old_id is not None and (old is None or old.status != "active"):
        return False, (f"Rule #{old_id}, which this change replaces, is {old.status if old else 'gone'} now: "
                       "reject this change and let the Risk agent review again.")
    retire_only = isinstance(rule.condition, dict) and rule.condition.get("retire") is True
    rule.status = "retired" if retire_only else "active"
    if old is not None:
        old.status = "retired"
    what = f"retired rule #{old_id}" if retire_only else f"rule #{rule.id} v{rule.version}"
    log(HUMAN, f"Approved {what}: {rule.reason or rule.condition}", rule_id=rule.id,
        version=rule.version, condition=rule.condition, action=rule.action, scope=rule.scope, replaces=old_id)
    db.session.commit()
    if retire_only:
        return True, f"Rule #{old_id} is retired."
    return True, f"Rule #{rule.id} is now active" + (f" and replaces rule #{old_id}." if old_id else ".")


def reject_rule(rule: Rule) -> tuple[bool, str]:
    """Reject a pending rule change; the rule it would replace (if any) stays active."""
    if rule.status != "pending_approval":
        return False, f"This rule is {rule.status}, not waiting for approval."
    old_id, _old = _replaced_rule(rule)
    rule.status = "retired"
    log(HUMAN, f"Rejected rule #{rule.id} v{rule.version}: {rule.reason or rule.condition}", rule_id=rule.id,
        version=rule.version, condition=rule.condition, action=rule.action, scope=rule.scope, replaces=old_id)
    db.session.commit()
    return True, f"Rule #{rule.id} was rejected and retired." + (
        f" Rule #{old_id} stays as it was." if old_id else "")


# ---------- the queue shown on the Approvals page ----------

def queue() -> list[dict]:
    """Outgoing messages waiting for a person (pending_approval and level-0 drafts), oldest first,
    with who, which deal/lead, the offer, the limit and why it is waiting."""
    from .money import amounts, fmt

    messages = (Message.query.filter(Message.direction == "out", Message.status.in_(["pending_approval", "draft"]))
                .order_by(Message.created_at, Message.id).all())
    if not messages:
        return []
    ids = {m.id for m in messages}
    reasons = {}
    for e in Event.query.filter_by(agent=AGENT).order_by(Event.id).all():
        mid = (e.data or {}).get("message_id")
        if mid in ids:
            reasons[mid] = e.message
    items = []
    for m in messages:
        deal, lead = _deal_and_lead(m, None)
        currency = lead.currency if lead else "USD"
        found = amounts(m.body or "")
        items.append({
            "msg": m, "contact": db.session.get(Contact, m.contact_id), "deal": deal, "lead": lead,
            "offer": fmt(found[-1], currency) if found else None,
            "asking": fmt(lead.asking_price, currency) if lead else None,
            "walk_away": fmt(deal.walk_away_price, currency) if deal and deal.walk_away_price is not None else None,
            "kind": classify(m, deal).replace("_", " "),
            "reason": reasons.get(m.id),
        })
    return items
