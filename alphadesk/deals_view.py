"""Deals pipeline views (WP 6B): the board (one column per stage) and one deal's history. Read-only.

The fund blueprint renders them on `/deals`, `/deals/<id>` and the HTMX-polled partials `/deals/board` and
`/deals/<id>/history`. 7F (Dashboard v2) can reuse `board()` and `timeline()` for deal timelines.

Where the numbers come from (all arithmetic here, none in the templates):
- **Stage**: `deal.stage`; its history is the Events with `stage` and `old_stage` data (`deal_stages.set_stage`).
  A stage set without an event (e.g. `trust._mark_contacted`) is shown as "not logged" from `deal.stage`.
- **Offers**: the fund's offer is the last amount in each outgoing message (the Closer always ends on the
  offer), plus any `offer` an agent logged for the deal without a message. The seller's counters come from the
  Reader's `seller_reply` (never from raw seller text).
- **Column value**: agreed price for agreed deals, else the walk-away price (the most the fund would pay), in
  the policy's base currency. **Committed spend** is `rules.committed()`, the same figure the rule engine uses.

Seller Sim secrets never reach the fund side: `Contact.secret_min_price` is never read, Seller Sim (persona)
events are shown in neutral words without their message, and event data keys naming a secret are dropped.
"""
import re

from .dashboard import agent_info, local_time, warning_kind
from .deal_stages import FINAL_STAGES, LABELS, STAGES
from .models import Contact, Deal, Event, Lead, Message, Valuation, db

# Flags in words (with ⚠), never colour alone.
FLAG_WORDS = {"scam": "⚠ scam", "injection": "⚠ injection", "upfront_payment": "⚠ upfront payment",
              "pii": "⚠ personal data", "blocked": "⛔ blocked by the guard", "fake_news": "⚠ fake news"}
SELLER_AGENTS = ("persona", "personas", "seller", "seller_sim")  # Seller Sim side: neutral words only
SECRET_KEY = re.compile(r"secret|persona|min_price|reservation", re.I)
RULE_AGENTS = ("rule_engine", "rules")
PERSONA_WORDS = {"accept": "accepts the offer", "counter": "makes a counter-offer", "ghost": "does not answer",
                 "reject": "rejects the offer", "deposit": "asks for a deposit"}
MESSAGE_STATUS = {"draft": "📝 draft · not sent", "pending_approval": "⏳ waiting for approval",
                  "sent": "✓ sent", "rejected": "✕ rejected · never sent"}
SHOWN_KEYS = ("verdict", "reasons", "flags", "offer", "price", "stage", "old_stage", "kind", "level",
              "needs_approval", "rule_id", "rule_ids", "decision", "reason", "opening_offer", "walk_away_price",
              "agreed_price", "counter_price", "amount", "currency", "status", "message_id")
HISTORY_LIMIT = 200


def stage_label(stage: str | None) -> str:
    stage = stage or "found"
    return LABELS.get(stage, f"• {stage.replace('_', ' ')}")


def flag_label(flag: str) -> str:
    return FLAG_WORDS.get(flag, f"⚠ {str(flag).replace('_', ' ')}")


def _to_base(amount, currency):
    """(amount in the base currency, ok). An unconvertible currency gives (None, False)."""
    from .policy import to_base

    if amount is None:
        return None, True
    try:
        return round(to_base(amount, currency), 2), True
    except ValueError:
        return None, False


def _last_amount(text: str) -> float | None:
    from .money import amounts

    found = amounts(text or "")
    return found[-1] if found else None


def _known_valuation(lead_id: int) -> Valuation | None:
    """The latest valuation, or None when there is none or its fair value is unknown (confidence 0)."""
    v = (Valuation.query.filter_by(lead_id=lead_id)
         .order_by(Valuation.created_at.desc(), Valuation.id.desc()).first())
    return v if v is not None and (v.confidence or 0) > 0 else None


def _sort_key(x):
    ts = x.ts if isinstance(x, Event) else x.created_at
    return (ts is None, ts, x.id or 0)


# ---------- offers and flags ----------

def offers(deal: Deal, messages: list[Message], events: list[Event]) -> list[dict]:
    """The offer progression, oldest first: {side: fund|seller, amount, time, status, source}."""
    rows, seen_msgs = [], set()
    for m in messages:
        if m.direction == "out" and m.status != "rejected":
            amount = _last_amount(m.body)
            if amount is not None:
                seen_msgs.add(m.id)
                rows.append({"side": "fund", "amount": amount, "time": m.created_at, "id": m.id,
                             "status": m.status, "source": "message"})
    for e in events:
        data = e.data or {}
        if e.agent in SELLER_AGENTS:
            continue
        reply = data.get("seller_reply") if e.agent == "reader" else None
        if isinstance(reply, dict):
            if isinstance(reply.get("counter_price"), (int, float)):
                rows.append({"side": "seller", "amount": float(reply["counter_price"]), "time": e.ts, "id": e.id,
                             "status": "accepts" if reply.get("accepts") else "counter", "source": "reader"})
            elif reply.get("accepts"):
                rows.append({"side": "seller", "amount": None, "time": e.ts, "id": e.id, "status": "accepts",
                             "source": "reader"})
        elif isinstance(data.get("offer"), (int, float)) and data.get("message_id") not in seen_msgs:
            if data.get("message_id") is not None:
                seen_msgs.add(data["message_id"])
            rows.append({"side": "fund", "amount": float(data["offer"]), "time": e.ts, "id": e.id,
                         "status": "logged", "source": e.agent})
    rows.sort(key=lambda r: (r["time"] is None, r["time"], r["id"]))
    for r in rows:
        r["time"] = local_time(r["time"])
    if deal.agreed_price is not None:
        rows.append({"side": "agreed", "amount": deal.agreed_price, "time": None, "id": 0, "status": "agreed",
                     "source": "deal"})
    return rows


def latest_offer(progression: list[dict]) -> dict | None:
    """The fund's latest offer: the newest sent one, else the newest drafted or logged one."""
    fund = [r for r in progression if r["side"] == "fund"]
    sent = [r for r in fund if r["status"] == "sent"]
    return (sent or fund or [None])[-1]


def deal_flags(deal: Deal, lead: Lead | None, events: list[Event]) -> list[str]:
    """Flags on the lead (listing), on the seller's messages and in the Reader's replies, each once."""
    from .rules import seller_flags

    flags = [f for f in ((lead.attributes or {}).get("guard_flags") or []) if isinstance(f, str)] if lead else []
    flags += seller_flags(deal.id)
    for e in events:
        if e.agent in RULE_AGENTS and (e.data or {}).get("verdict") == "block":
            flags += [f for f in (e.data or {}).get("flags") or [] if f in FLAG_WORDS]
    return list(dict.fromkeys(flags))


def waiting(deal: Deal, messages: list[Message]) -> list[str]:
    """Why the deal waits for a person (empty when it doesn't)."""
    from .agents.portfolio_manager import needs_approval

    reasons = []
    held = sum(1 for m in messages if m.direction == "out" and m.status in ("draft", "pending_approval"))
    if held:
        reasons.append(f"⏳ {held} message{'s' if held != 1 else ''} waiting for approval")
    if deal.stage not in FINAL_STAGES and needs_approval(deal):
        reasons.append("✋ a rule asks a person to approve this deal")
    return reasons


def deal_value(deal: Deal) -> float | None:
    """What the deal is worth to the pipeline, in the lead's currency: agreed price, else walk-away."""
    if deal.stage == "agreed" and deal.agreed_price is not None:
        return deal.agreed_price
    return deal.walk_away_price if deal.walk_away_price is not None else deal.opening_offer


# ---------- the board ----------

def _card(deal: Deal, lead: Lead | None, contact: Contact | None, messages: list[Message],
          events: list[Event]) -> dict:
    progression = offers(deal, messages, events)
    latest = latest_offer(progression)
    valuation = _known_valuation(lead.id) if lead else None
    currency = lead.currency if lead else None
    value = deal_value(deal)
    value_base, ok = _to_base(value, currency)
    times = [deal.created_at] + [m.created_at for m in messages] + [e.ts for e in events]
    last = max((t for t in times if t is not None), default=None)
    return {
        "deal": deal, "lead": lead, "stage": deal.stage or "found", "stage_label": stage_label(deal.stage),
        "seller": {"id": contact.id, "name": contact.name, "channel": contact.channel} if contact else None,
        "currency": currency or "", "asking": lead.asking_price if lead else None,
        "fair_value": valuation.fair_value if valuation else None,
        "opening": deal.opening_offer, "latest": latest, "walk_away": deal.walk_away_price,
        "agreed": deal.agreed_price, "value": value, "value_base": value_base, "convertible": ok,
        "last_activity": local_time(last), "flags": [flag_label(f) for f in deal_flags(deal, lead, events)],
        "waiting": waiting(deal, messages),
    }


def board() -> dict:
    """Every deal as a card, grouped by stage, with counts, values and the committed spend."""
    from .policy import base_currency, fund_policy
    from .rules import committed

    deals = Deal.query.order_by(Deal.created_at.desc(), Deal.id.desc()).all()
    ids = [d.id for d in deals]
    msgs, evs = {}, {}
    if ids:
        for m in Message.query.filter(Message.deal_id.in_(ids)).order_by(Message.created_at, Message.id):
            msgs.setdefault(m.deal_id, []).append(m)
        for e in Event.query.filter(Event.deal_id.in_(ids)).order_by(Event.ts, Event.id):
            evs.setdefault(e.deal_id, []).append(e)
    leads = {lead.id: lead for lead in Lead.query.filter(Lead.id.in_({d.lead_id for d in deals}))} if deals else {}
    contact_ids = {d.contact_id for d in deals if d.contact_id}
    contacts = ({c.id: c for c in Contact.query.filter(Contact.id.in_(contact_ids))} if contact_ids else {})

    stages = list(STAGES) + sorted({d.stage for d in deals if d.stage and d.stage not in STAGES})
    columns = {s: {"stage": s, "label": stage_label(s), "cards": [], "count": 0, "value_base": 0.0,
                   "unconverted": 0, "final": s in FINAL_STAGES} for s in stages}
    for d in deals:
        card = _card(d, leads.get(d.lead_id), contacts.get(d.contact_id), msgs.get(d.id, []), evs.get(d.id, []))
        col = columns[card["stage"]]
        col["cards"].append(card)
        col["count"] += 1
        if card["value_base"] is not None:
            col["value_base"] = round(col["value_base"] + card["value_base"], 2)
        elif not card["convertible"]:
            col["unconverted"] += 1

    policy = fund_policy()
    try:
        spent, spent_ok = committed(), True
    except ValueError:
        spent, spent_ok = None, False
    try:
        budget = float(policy.get("total_budget"))
    except (TypeError, ValueError):
        budget = None
    pct = round(min(spent / budget * 100, 100), 1) if spent is not None and budget else None
    return {"columns": list(columns.values()), "currency": base_currency(), "total": len(deals),
            "open": sum(1 for d in deals if (d.stage or "found") not in FINAL_STAGES),
            "committed": spent, "committed_ok": spent_ok, "budget": budget, "committed_pct": pct,
            "over_budget": spent is not None and budget is not None and spent > budget}


# ---------- one deal ----------

def _deal_events(deal: Deal) -> list[Event]:
    """The deal's events, plus the lead's events from before the deal existed (the Portfolio manager's plan,
    the rule engine's pursue check), which carry the lead id but no deal id. Seller Sim events only with the deal id."""
    from sqlalchemy import func

    own = Event.query.filter_by(deal_id=deal.id).all()
    lead_level = (Event.query.filter(Event.deal_id.is_(None),
                                     func.json_extract(Event.data, "$.lead_id") == deal.lead_id,
                                     Event.agent.notin_(SELLER_AGENTS)).all())
    return sorted(own + lead_level, key=_sort_key)


def safe_data(event: Event) -> dict:
    """The event data the fund page may show: no key that names a secret, nothing from the Seller Sim's internals."""
    data = event.data or {}
    if event.agent in SELLER_AGENTS:
        keep = {"action": data.get("action")}
        if data.get("action") in ("counter", "accept") and isinstance(data.get("price"), (int, float)):
            keep["price"] = data["price"]
        return {k: v for k, v in keep.items() if v is not None}
    return {k: v for k, v in data.items() if not SECRET_KEY.search(str(k))}


def event_text(event: Event, contact_name: str | None = None) -> str:
    """What happened, in words. Seller Sim events get neutral words (their message names the persona)."""
    if event.agent in SELLER_AGENTS:
        action = (event.data or {}).get("action")
        who = contact_name or "The seller"
        return f"{who} {PERSONA_WORDS.get(action, 'replies')} (Seller Sim)"
    return event.message


def _details(data: dict) -> list[tuple[str, str]]:
    out = []
    for key in SHOWN_KEYS:
        value = data.get(key)
        if value in (None, "", [], {}) or value is False:
            continue
        if isinstance(value, list):
            value = "; ".join(str(v) for v in value)
        elif isinstance(value, float):
            value = f"{value:,.2f}".rstrip("0").rstrip(".")
        out.append((key.replace("_", " "), str(value)))
    reply = data.get("seller_reply")
    if isinstance(reply, dict):
        parts = ["accepts" if reply.get("accepts") else "does not accept"]
        if isinstance(reply.get("counter_price"), (int, float)):
            parts.append(f"counter {reply['counter_price']:,.0f}")
        if reply.get("flags"):
            parts.append("flags " + ", ".join(reply["flags"]))
        out.append(("reader", " · ".join(parts)))
    return out


def history(deal: Deal, events: list[Event] | None = None, contact_name: str | None = None) -> list[dict]:
    """Every event of the deal, oldest first, ready for the template (no secret data)."""
    events = _deal_events(deal) if events is None else events
    rows = []
    for e in events[-HISTORY_LIMIT:]:
        icon, name = agent_info(e.agent)
        data = safe_data(e)
        shown = Event(agent=e.agent, message=event_text(e, contact_name), data=data)
        kind = warning_kind(shown)
        rows.append({"id": e.id, "agent": e.agent, "icon": icon, "name": name, "time": local_time(e.ts),
                     "text": shown.message, "details": _details(data), "kind": kind,
                     "is_stage": "stage" in data and "old_stage" in data, "seller_side": e.agent in SELLER_AGENTS})
    return rows


def timeline(deal: Deal, events: list[Event] | None = None, messages: list[Message] | None = None) -> list[dict]:
    """The stage steps, oldest first: {stage, label, time, who, reason, logged}. Built from set_stage events;
    a stage the deal is in without a logged change is added from `deal.stage` with logged=False."""
    events = Event.query.filter_by(deal_id=deal.id).order_by(Event.ts, Event.id).all() if events is None else events
    opened = next((e for e in events if e.deal_id == deal.id and e.agent == "pipeline"), None)
    steps = [{"stage": "found", "label": stage_label("found"), "time": local_time(deal.created_at),
              "who": "🔗 " + agent_info("pipeline")[1] if opened else None,
              "reason": opened.message if opened else "Deal opened", "logged": True}]

    def add_inferred(stage):
        when = None
        if stage == "contacted" and messages:
            when = next((m.created_at for m in messages if m.direction == "out" and m.status == "sent"), None)
        steps.append({"stage": stage, "label": stage_label(stage), "time": local_time(when), "who": None,
                      "reason": "Stage set without a logged event", "logged": False})

    for e in events:
        data = e.data or {}
        if e.deal_id != deal.id or not isinstance(data.get("stage"), str) or "old_stage" not in data:
            continue
        if data["old_stage"] and data["old_stage"] != steps[-1]["stage"]:
            add_inferred(data["old_stage"])
        icon, name = agent_info(e.agent)
        steps.append({"stage": data["stage"], "label": stage_label(data["stage"]), "time": local_time(e.ts),
                      "who": f"{icon} {name}", "reason": e.message, "logged": True})
    current = deal.stage or "found"
    if steps[-1]["stage"] != current:
        add_inferred(current)
    return steps


def detail(deal: Deal) -> dict:
    """Everything the deal page shows."""
    lead = db.session.get(Lead, deal.lead_id)
    contact = db.session.get(Contact, deal.contact_id) if deal.contact_id else None
    messages = Message.query.filter_by(deal_id=deal.id).order_by(Message.created_at, Message.id).all()
    events = _deal_events(deal)
    own = [e for e in events if e.deal_id == deal.id]
    card = _card(deal, lead, contact, messages, own)
    rule_events = [e for e in events if e.agent in RULE_AGENTS]
    pm_reasons = [e for e in events if e.agent == "portfolio_manager"]
    return {
        "card": card, "deal": deal, "lead": lead, "seller": card["seller"],
        "timeline": timeline(deal, own, messages), "offers": offers(deal, messages, own),
        "messages": [{"m": m, "time": local_time(m.created_at), "status": MESSAGE_STATUS.get(m.status, m.status),
                      "offer": _last_amount(m.body) if m.direction == "out" else None,
                      "flags": [flag_label(f) for f in (m.guard_flags or [])]} for m in messages],
        "rules": [{"time": local_time(e.ts), "verdict": (e.data or {}).get("verdict"),
                   "reasons": (e.data or {}).get("reasons") or [e.message],
                   "action": (e.data or {}).get("action")} for e in rule_events],
        "pm": [{"time": local_time(e.ts), "text": e.message} for e in pm_reasons],
        "history": history(deal, events, contact.name if contact else None),
        "stages": [{"stage": s, "label": stage_label(s)} for s in STAGES],
    }
