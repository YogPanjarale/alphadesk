"""The pipeline until WP 7A replaces it with the LangGraph workflow.

morning_scan: Scout -> Appraiser -> Portfolio manager's picks (auto-pursued at trust level >= 2, WP 5D).
              Used by the Scan now button, `flask scan` and the scheduler.
start_deal:   Portfolio manager (WP 5D) -> Closer's opening draft (WP 3C) -> trust level (WP 4D).
market_watch: fetch prices and news -> Market watcher -> suggestions (WP 3E).
negotiate_tick: every open deal: Reader -> Risk agent -> Closer (answer / follow up / walk away) -> trust
              level -> deal stage (WP 6A). Run by the scheduler every 5 s; negotiate_deal(deal) does one deal
              (the lead page's "Read new replies").
"""
from datetime import datetime, timezone

from .agents.appraiser import appraise, appraise_many, latest_valuation
from .agents.scout import enabled_asset_types, run_scan
from .models import Contact, Deal, Event, Lead, Message, Suggestion, db, log

PM = "portfolio_manager"  # pipeline decisions about pursuing are logged under the Portfolio manager


def morning_scan(asset_types: list[str] | None = None) -> list[Lead]:
    """Scan, save and value new leads, then let the Portfolio manager pick (and, at trust level >= 2,
    pursue) the best ones. Returns the new leads, best first."""
    new = run_scan(asset_types if asset_types is not None else enabled_asset_types())
    appraise_many(new)
    auto_pursue()
    return new


def auto_pursue(limit: int | None = None) -> list[Deal]:
    """The Portfolio manager's picks after a scan. At trust level >= 2 (SPEC §4) it pursues the top picks
    that already have a seller (lead.contact_id; most plug-in leads don't, R6) through start_deal, so the
    opening goes out only by the trust path (trust.apply). Below level 2 the picks are only logged.
    Never raises: a failure on one lead is logged and the scan goes on. Returns the deals opened."""
    from . import trust
    from .agents import portfolio_manager as pm

    limit = pm.AUTO_PURSUE_LIMIT if limit is None else limit
    try:
        level = trust.trust_level()
        picks = pm.pick_leads(limit=5)
        targets = pm.pick_leads(limit=limit, with_contact=True) if level >= 2 else []
    except Exception as exc:  # never break the morning scan
        db.session.rollback()
        log(PM, f"Picking leads failed ({type(exc).__name__}: {exc}); nothing pursued", error=str(exc))
        db.session.commit()
        return []
    names = [f"{p.lead.title[:40]} ({p.discount_pct:.0f}% below, score {p.score:g})" for p in picks]
    if level < 2:
        if picks:
            log(PM, f"Top picks (suggestions only at trust level {level}): " + "; ".join(names),
                lead_ids=[p.lead.id for p in picks], level=level, auto_pursue=False)
            db.session.commit()
        return []

    with_seller = targets
    without = [p for p in picks if p.lead.contact_id is None]
    if not with_seller and not picks:
        return []
    log(PM, f"Trust level {level}: auto-pursuing {len(with_seller)} pick(s) with a seller"
        + (f"; {len(without)} of the top picks have no seller to contact yet (R6)" if without else ""),
        lead_ids=[p.lead.id for p in with_seller], skipped_no_contact=[p.lead.id for p in without],
        level=level, auto_pursue=True)
    db.session.commit()
    deals = []
    for p in with_seller:
        try:
            deal, _msg, note = start_deal(p.lead)
        except Exception as exc:  # fail safe: nothing more for this lead
            db.session.rollback()
            log(PM, f"Auto-pursue failed for {p.lead.title[:60]} ({type(exc).__name__}: {exc})",
                lead_id=p.lead.id, error=str(exc))
            db.session.commit()
            continue
        log(PM, f"Auto-pursue {p.lead.title[:60]}: {note}", deal_id=deal.id if deal else None,
            lead_id=p.lead.id, auto_pursue=True)
        db.session.commit()
        if deal is not None:
            deals.append(deal)
    return deals


def start_deal(lead: Lead, contact: Contact | None = None) -> tuple[Deal | None, Message | None, str]:
    """Open a deal for a lead and draft the opening message. Commits. Returns (deal, message, note).

    `contact` links the lead to a Seller Sim contact first (leads from the plug-ins have none, R6).
    If the lead already has an open deal, its existing opening message is returned instead of a new one.
    The Portfolio manager (5D) sets both prices or passes (the note says why). The trust level (WP 4D,
    `trust.apply`) decides: at levels 0–1 the draft waits for a person and 4D's Approve sends it; at level 2–3
    it may go out by itself when the limits and the rule engine allow it. If a rule asked a person to approve
    the pursuit, the draft always waits.
    """
    from .agents import closer, portfolio_manager

    if contact is not None:
        lead.contact_id = contact.id
    if lead.contact_id is None:
        return None, None, "No seller to contact for this lead, so it stays a suggestion."

    deal = (Deal.query.filter_by(lead_id=lead.id, contact_id=lead.contact_id)
            .filter(Deal.stage.notin_(["walked_away", "blocked"])).order_by(Deal.id.desc()).first())
    if deal is not None:
        latest = Message.query.filter_by(deal_id=deal.id, direction="out").order_by(Message.id.desc()).first()
        sent = Message.query.filter_by(deal_id=deal.id, direction="out", status="sent").first()
        if latest is not None and latest.status == "rejected" and sent is not None:
            # R27: a person rejected the Closer's latest draft; pursuing again re-drafts the next step
            lead.status = "pursued"
            msg, note = negotiate_step(deal, force=True)
            db.session.commit()
            return deal, msg, note or "Nothing new to draft for this deal."
        if latest is not None and latest.status != "rejected":
            first = Message.query.filter_by(deal_id=deal.id, direction="out").order_by(Message.id).first()
            return deal, first, "This lead already has a deal; showing its opening message."
        # R27: no message yet, or the opening was rejected and never sent: draft a new opening below
    else:
        valuation = latest_valuation(lead.id) or appraise(lead)
        try:
            plan = portfolio_manager.plan(lead, valuation)
        except Exception as exc:  # fail safe: an error never opens a deal
            log(PM, f"Pass on {lead.title[:60]}: planning failed ({type(exc).__name__}: {exc})",
                lead_id=lead.id, decision="pass", error=str(exc))
            plan = portfolio_manager.Plan(None, "planning failed")
        if plan.deal is None:
            db.session.commit()
            return None, None, f"The Portfolio manager decided not to pursue this lead: {plan.reason}."
        deal = plan.deal
        deal.lead_id = lead.id
        deal.contact_id = lead.contact_id
        db.session.add(deal)
        db.session.flush()
        log("pipeline", f"Deal opened for {lead.title[:60]}", deal_id=deal.id, lead_id=lead.id,
            opening_offer=deal.opening_offer, walk_away_price=deal.walk_away_price, terms_from="Portfolio manager",
            needs_approval=plan.needs_approval)
        if plan.needs_approval:
            log(PM, "A rule asks a person to approve this deal: " + "; ".join(plan.reasons), deal_id=deal.id,
                lead_id=lead.id, needs_approval=True, reasons=plan.reasons)

    lead.status = "pursued"
    message = closer.opening_message(deal)
    from . import trust  # WP 4D: the trust level decides whether the opening goes out by itself

    if portfolio_manager.needs_approval(deal):
        level = trust.trust_level()
        message.status = "draft" if level == 0 else "pending_approval"
        log(PM, "Held for a person: a rule asks for approval to pursue this deal", deal_id=deal.id,
            message_id=message.id, needs_approval=True, level=level)
        _log_hold_reason(deal, message, level, "first_contact")  # R36: the Approvals queue shows why
        db.session.commit()
        return deal, message, "Opening message drafted; a rule asks a person to approve this deal first."

    decision = trust.apply(message, deal, kind="first_contact")
    db.session.commit()
    if decision.auto_send:
        return deal, message, f"Opening message sent automatically (trust level {decision.level})."
    return deal, message, "Opening message drafted."


# ---------- negotiation (WP 6A): Reader -> Risk agent -> Closer -> trust level, on every tick ----------

NEGOTIATING = ("contacted", "negotiating")  # deals the Closer keeps working on
CLOSER = "closer"


def _now() -> datetime:
    """Naive UTC now (SQLite stores naive datetimes). Tests patch this to move the demo clock on."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=None) if dt is not None and dt.tzinfo is not None else dt


def _sent_at(msg: Message) -> datetime | None:
    """When a message was delivered: the channel's log line for it (a draft can wait long before it is sent),
    else when it was written."""
    for e in Event.query.filter_by(agent="channel", deal_id=msg.deal_id).order_by(Event.id.desc()).all():
        if (e.data or {}).get("message_id") == msg.id:
            return _naive(e.ts)
    return _naive(msg.created_at)


def follow_up_after_seconds() -> float:
    """FOLLOW_UP_AFTER_SIM_DAYS on the demo clock (Setting demo_clock_seconds_per_day, 30 s by default)."""
    from .agents.portfolio_manager import FOLLOW_UP_AFTER_SIM_DAYS
    from .simulator import seconds_per_day

    return FOLLOW_UP_AFTER_SIM_DAYS * seconds_per_day()


def _log_hold_reason(deal: Deal, msg: Message, level: int, kind: str, reasons: list[str] | None = None) -> None:
    """Log why a message is held under "trust", so the Approvals queue shows the reason (R36)."""
    from . import trust
    from .agents import portfolio_manager

    if reasons is None:
        reasons = []
        for e in Event.query.filter_by(agent=PM, deal_id=deal.id).all():
            reasons += [r for r in (e.data or {}).get("reasons") or [] if r not in reasons]
        why = "a rule asks a person to approve pursuing this deal"
    else:
        why = "a rule asks a person to approve this"
    if not reasons and not portfolio_manager.needs_approval(deal):
        why = "a person approves this message"
    log(trust.AGENT, f"Held for a person: {why}" + (f" ({'; '.join(reasons)})" if reasons else "") + ".",
        deal_id=deal.id, message_id=msg.id, level=level, kind=kind, auto_send=False, reasons=reasons)


def settle(deal: Deal) -> str | None:
    """Move the deal to agreed / walked_away once the Closer's accept or walk-away message has gone out
    (a person approved it, or the trust level sent it). A walk-away a person rejected still walks away,
    without a message. Returns the new stage or None. Doesn't commit."""
    from .deal_stages import OPEN_STAGES, set_stage

    if (deal.stage or "found") not in OPEN_STAGES:
        return None
    for e in Event.query.filter_by(agent=CLOSER, deal_id=deal.id).order_by(Event.id.desc()).all():
        data = e.data or {}
        if data.get("step") not in ("accept", "walk_away") or not data.get("message_id"):
            continue
        msg = db.session.get(Message, data["message_id"])
        if msg is None or msg.status not in ("sent", "rejected"):
            continue
        if data["step"] == "accept" and msg.status == "sent":
            deal.agreed_price = data.get("offer")
            set_stage(deal, "agreed", CLOSER, "Our acceptance was sent", price=data.get("offer"), message_id=msg.id)
            return "agreed"
        if data["step"] == "walk_away":
            set_stage(deal, "walked_away", CLOSER, "Walk-away message sent" if msg.status == "sent"
                      else "A person rejected the walk-away message; walked away without it", message_id=msg.id)
            return "walked_away"
    return None


def _send_rule(msg: Message, deal: Deal, kind: str, level: int) -> tuple[str, list[str]]:
    """rules.check("send_message") before a message is even queued, so a message no one could approve is never
    drafted (R34). ("allow" | "approval" | "block", reasons); an error asks a person."""
    from . import rules, trust

    lead = db.session.get(Lead, deal.lead_id)
    try:
        verdict = rules.check("send_message", trust._payload(msg, deal, lead, trust.classify(msg, deal, kind),
                                                              level, CLOSER))
    except Exception as exc:
        return "approval", [f"the rule engine failed ({type(exc).__name__})"]
    reasons = [str(r) for r in (getattr(verdict, "reasons", None) or [])]
    if not getattr(verdict, "allowed", False):
        return "block", reasons or ["no reason given"]
    return ("approval" if getattr(verdict, "needs_approval", False) else "allow"), reasons


def _dispatch(deal: Deal, step, reply_to: int | None = None) -> tuple[Message | None, str]:
    """Turn a Closer step into a message and route it: blocked -> nothing sent, deal blocked; else trust.apply
    (or held for a person when a rule or the Portfolio manager asks). Doesn't commit (trust may, when it sends)."""
    from . import trust
    from .agents import closer, portfolio_manager
    from .deal_stages import set_stage

    if step.action == "blocked":
        closer.record(deal, step, None, reply_to)
        set_stage(deal, "blocked", CLOSER, step.reason[:1].upper() + step.reason[1:])
        return None, f"Nothing sent: {step.reason}."
    msg = closer.write(deal, step)
    level = trust.trust_level()
    outcome, reasons = _send_rule(msg, deal, step.kind, level)
    if outcome == "block":  # R34: no one could send it, so it is never drafted
        blocked = closer.Step("blocked", price=step.price, round=step.round, reasons=reasons,
                              reason=f"a rule blocks the {step.action.replace('_', ' ')} message: " + "; ".join(reasons))
        return _dispatch(deal, blocked, reply_to)
    closer.record(deal, step, msg, reply_to)
    if outcome == "approval" or step.needs_approval or portfolio_manager.needs_approval(deal):
        msg.status = "draft" if level == 0 else "pending_approval"
        _log_hold_reason(deal, msg, level, step.kind,
                         reasons=(reasons or step.reasons) if (outcome == "approval" or step.needs_approval) else None)
        return msg, f"{closer._SAID[step.action]} drafted; it waits for a person."
    decision = trust.apply(msg, deal, kind=step.kind)
    settle(deal)
    if decision.auto_send:
        return msg, f"{closer._SAID[step.action]} sent automatically (trust level {decision.level})."
    return msg, f"{closer._SAID[step.action]} drafted; it waits for a person."


def negotiate_step(deal: Deal, force: bool = False) -> tuple[Message | None, str]:
    """The Closer's next step on one deal, if it has one: answer the seller's latest reply (once), or follow
    up after FOLLOW_UP_AFTER_SIM_DAYS of silence on the demo clock. Never while a message of the deal waits
    for a person, and never after a person rejected the Closer's last draft (unless `force`, R27: pursuing
    the lead again). Doesn't commit. Returns (message or None, note)."""
    from .agents import closer
    from .agents.reader import latest_reply
    from .deal_stages import OPEN_STAGES

    settle(deal)
    if (deal.stage or "found") not in OPEN_STAGES:
        return None, ""
    outs = Message.query.filter_by(deal_id=deal.id, direction="out")
    if outs.filter(Message.status.in_(["draft", "pending_approval"])).first() is not None:
        return None, "A message of this deal is waiting for a person."
    latest = (Message.query.filter_by(deal_id=deal.id, status="sent").order_by(Message.id.desc())
              .with_entities(Message.id, Message.direction).first())  # never the seller's text (rule 8)
    if latest is None:
        return None, ""
    last_out = outs.order_by(Message.id.desc()).first()
    if not force and last_out is not None and last_out.status == "rejected" and last_out.id > latest.id:
        return None, "A person rejected the Closer's last draft; pursue the lead again to re-draft."
    thread = closer.memory(deal)
    if latest.direction == "in":
        if latest.id in thread.answered and not force:
            return None, ""
        reply = latest_reply(latest.id)
        if reply is None:
            return None, ""  # the Reader hasn't read it yet
        return _dispatch(deal, closer.decide(deal, reply), reply_to=latest.id)
    if thread.steps.get(latest.id) in closer.FINAL_STEPS:
        return None, ""
    if not force:
        sent = _sent_at(db.session.get(Message, latest.id))
        if sent is not None and (_now() - sent).total_seconds() < follow_up_after_seconds():
            return None, ""
    return _dispatch(deal, closer.decide_silence(deal))


def _read(deal: Deal) -> int:
    """Run the Reader on the deal's new seller messages; contacted -> negotiating on the first reply. Commits."""
    from .agents.reader import read_new
    from .deal_stages import set_stage

    results = read_new(deal.id)
    if results and deal.stage == "contacted":
        set_stage(deal, "negotiating", CLOSER, "The seller replied")
        db.session.commit()
    return len(results)


def _risk_review() -> list:
    """The Risk agent (5C) learns from the new flags and outcomes, never from the text. Never raises."""
    from .agents.risk_agent import review

    try:
        return review()
    except Exception as exc:  # a failed review must not lose the Reader's work; no rule is written
        db.session.rollback()
        log("risk_agent", f"Risk review failed ({type(exc).__name__}), no rule written", error=str(exc)[:300])
        db.session.commit()
        return []


def _safe_step(deal_id: int) -> tuple[Message | None, str]:
    deal = db.session.get(Deal, deal_id)
    if deal is None:
        return None, ""
    try:
        result = negotiate_step(deal)
        db.session.commit()
        return result
    except Exception as exc:  # one broken deal must not stop the others; nothing half-done is kept
        db.session.rollback()
        log(CLOSER, f"Negotiation step failed ({type(exc).__name__}: {exc}); nothing sent", deal_id=deal_id,
            error=str(exc)[:300])
        db.session.commit()
        return None, "The Closer's step failed; nothing was sent."


def negotiate_deal(deal: Deal) -> dict:
    """Read new replies, let the Risk agent review if there were any, then the Closer's next step.
    Used by the lead page's "Read new replies" button. Commits."""
    n = _read(deal)
    rules = _risk_review() if n else []
    msg, note = _safe_step(deal.id)
    return {"read": n, "rules": rules, "message": msg, "note": note}


def negotiate_tick() -> dict:
    """The negotiation job (scheduler, every NEGOTIATION_JOB_SECONDS): for every open deal, read new seller
    replies (Reader), run the Risk agent once if anything was read, then let the Closer answer, follow up
    or walk away; every message goes through trust.apply. Idempotent. Commits. Returns counts."""
    ids = [d for (d,) in db.session.query(Deal.id).filter(Deal.stage.in_(NEGOTIATING)).order_by(Deal.id).all()]
    read = 0
    for deal_id in ids:
        try:
            read += _read(db.session.get(Deal, deal_id))
        except Exception as exc:
            db.session.rollback()
            log("reader", f"Reading replies failed ({type(exc).__name__}: {exc})", deal_id=deal_id,
                error=str(exc)[:300])
            db.session.commit()
    rules = _risk_review() if read else []
    drafted = [m for m, _note in (_safe_step(d) for d in ids) if m is not None]
    return {"deals": len(ids), "read": read, "rules": len(rules), "messages": len(drafted)}


def market_watch(ingest: bool = True) -> list[Suggestion]:
    """Fetch the latest prices and news (unless ingest=False), then apply the playbook. Returns new suggestions.
    Live news is slow (GDELT allows one request per 5 s), so pages call it with ingest=False."""
    from . import market_data
    from .agents.market_watcher import scan_markets

    if ingest:
        market_data.ingest_all()
        db.session.commit()
    return scan_markets()
