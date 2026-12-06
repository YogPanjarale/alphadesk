"""Fund platform (/). Each page is a shell; the work package that fills it is shown on the page."""
from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for

from ..models import Contact, Criterion, Deal, Event, Lead, Message, Rule, Setting, Suggestion, Valuation, db

bp = Blueprint("fund", __name__)

NAV = [
    ("fund.dashboard", "Dashboard"),
    ("fund.brief", "Morning brief"),
    ("fund.inbox", "Inbox"),
    ("fund.approvals", "Approvals"),
    ("fund.deals", "Deals"),
    ("fund.markets", "Markets"),
    ("fund.workflow", "Workflow"),
    ("fund.rulebook", "Rulebook"),
    ("fund.settings", "Settings"),
]


@bp.app_context_processor
def nav():
    return {"fund_nav": NAV}


@bp.route("/")
def dashboard():
    """Home screen: KPIs, mini workflow graph, top leads, inbox preview, approvals, activity feed, markets."""
    kpis = {
        "New leads": Lead.query.filter_by(status="new").count(),
        "Urgent": Lead.query.filter_by(status="new", urgent=True).count(),
        "Active deals": Deal.query.filter(Deal.stage.in_(["contacted", "negotiating"])).count(),
        "Waiting approval": Message.query.filter_by(status="pending_approval").count()
        + Rule.query.filter_by(status="pending_approval").count(),
        "Open sim trades": Suggestion.query.filter_by(sim_status="open").count(),
    }
    return render_template("fund/dashboard.html", kpis=kpis,
                           leads=Lead.query.filter_by(status="new").order_by(Lead.urgent.desc()).limit(5).all(),
                           events=Event.query.order_by(Event.ts.desc()).limit(10).all())


@bp.route("/brief")
def brief():
    leads = Lead.query.filter(Lead.status != "dismissed").order_by(Lead.urgent.desc(), Lead.first_seen.desc()).all()
    # Urgent first, then the Scout's rank (WP 3A). 4A can switch to the Appraiser's discount.
    leads.sort(key=lambda l: (not l.urgent, -((l.attributes or {}).get("scout") or {}).get("score", 0)))
    valuations = {}  # lead id -> latest Valuation (WP 3B)
    for v in Valuation.query.order_by(Valuation.created_at, Valuation.id).all():
        valuations[v.lead_id] = v
    return render_template("fund/brief.html", leads=leads, valuations=valuations, scanned=request.args.get("scanned", type=int),
                           urgent=request.args.get("urgent", type=int))


@bp.route("/scan", methods=["POST"])
def scan_now():
    """The "Scan now" button (WP 3A): run the Scout on the asset types ticked in Settings, then the Appraiser."""
    from ..pipeline import morning_scan

    new = morning_scan()
    return redirect(url_for("fund.brief", scanned=len(new), urgent=sum(lead.urgent for lead in new)))


@bp.route("/leads/<int:lead_id>")
def lead(lead_id):
    from ..agents.appraiser import latest_valuation

    from ..agents.reader import latest_reply

    lead = db.session.get(Lead, lead_id) or abort(404)
    deal = Deal.query.filter_by(lead_id=lead_id).order_by(Deal.id.desc()).first()
    messages = (Message.query.filter_by(deal_id=deal.id).order_by(Message.created_at, Message.id).all()
                if deal else [])
    return render_template("fund/lead.html", lead=lead, valuation=latest_valuation(lead_id), deal=deal,
                           messages=messages, readings={m.id: latest_reply(m.id) for m in messages if m.direction == "in"},
                           contact=db.session.get(Contact, lead.contact_id) if lead.contact_id else None,
                           contacts=Contact.query.order_by(Contact.name).all(), note=request.args.get("note"))


@bp.route("/leads/<int:lead_id>/pursue", methods=["POST"])
def pursue(lead_id):
    """Open a deal and let the Closer draft the opening message (WP 3C). Nothing is sent.
    4A's Pursue button on the brief can post here too."""
    from ..pipeline import start_deal

    lead = db.session.get(Lead, lead_id) or abort(404)
    contact_id = request.form.get("contact_id", type=int)
    contact = db.session.get(Contact, contact_id) if contact_id else None
    _deal, _message, note = start_deal(lead, contact)
    return redirect(url_for("fund.lead", lead_id=lead_id, note=note))


@bp.route("/messages/<int:message_id>/send", methods=["POST"])
def approve_and_send(message_id):
    """A person approves a draft and it goes to the seller. Minimal until 4D's approval queue replaces it."""
    from ..channel import DummyChannel

    msg = db.session.get(Message, message_id) or abort(404)
    if msg.direction != "out" or msg.status not in ("draft", "pending_approval"):
        abort(400)
    DummyChannel("fund").send(msg)
    deal = db.session.get(Deal, msg.deal_id) if msg.deal_id else None
    if deal is not None and deal.stage == "found":
        deal.stage = "contacted"
        db.session.commit()
    lead_id = deal.lead_id if deal else None
    return redirect(url_for("fund.lead", lead_id=lead_id, note="Approved and sent to the seller.")
                    if lead_id else url_for("fund.approvals"))


@bp.route("/deals/<int:deal_id>/read", methods=["POST"])
def read_replies(deal_id):
    """Run the Reader on the seller's new messages for this deal (WP 3C). 6A will do this by itself."""
    from ..agents.reader import read_new

    deal = db.session.get(Deal, deal_id) or abort(404)
    results = read_new(deal.id)
    return redirect(url_for("fund.lead", lead_id=deal.lead_id, note=f"The Reader read {len(results)} new repl"
                            f"{'y' if len(results) == 1 else 'ies'}."))


@bp.route("/leads/<int:lead_id>/graph.json")
def lead_graph(lead_id):
    """The comparables knowledge graph as Cytoscape.js elements (WP 3B; drawn by WP 4B)."""
    from ..agents.appraiser import graph_for

    lead = db.session.get(Lead, lead_id) or abort(404)
    return jsonify(graph_for(lead))


@bp.route("/inbox")
def inbox():
    """WP 4C: one row per seller conversation (email or WhatsApp style), refreshed live by HTMX."""
    return render_template("fund/inbox.html", rows=_inbox_rows())


@bp.route("/inbox/threads")
def inbox_threads():
    """HTMX partial, polled every 3 s by the inbox page: one row per contact, newest conversation first."""
    return render_template("fund/_threads.html", rows=_inbox_rows())


# ---- WP 4C: inbox helpers and the thread view (kept next to inbox_threads so other WPs merge cleanly) ----

def _inbox_messages(contact_id: int) -> list[Message]:
    """Every message of a conversation, oldest first. Drafts, pending and rejected ones are included so the
    thread can show them as such; only `sent` ones were delivered."""
    return (Message.query.filter_by(contact_id=contact_id)
            .order_by(Message.created_at, Message.id).all())


def _inbox_deal(contact: Contact, messages: list[Message]):
    """The deal (and its lead) this conversation is about: the newest deal named on a message, else the
    newest deal opened with this contact. (None, None) when there is none."""
    deal_ids = [m.deal_id for m in messages if m.deal_id]
    deal = (db.session.get(Deal, max(deal_ids)) if deal_ids
            else Deal.query.filter_by(contact_id=contact.id).order_by(Deal.id.desc()).first())
    lead = db.session.get(Lead, deal.lead_id) if deal else None
    return deal, lead


def _inbox_flags(messages: list[Message]) -> list[str]:
    """Guard flags on the seller's delivered messages, each once, in the order first seen."""
    flags = []
    for m in messages:
        if m.direction == "in" and m.status == "sent":
            flags += [f for f in (m.guard_flags or []) if f not in flags]
    return flags


def _inbox_rows() -> list[dict]:
    """One row per contact that has at least one message (any status except rejected)."""
    rows = []
    for c in Contact.query.all():
        messages = [m for m in _inbox_messages(c.id) if m.status != "rejected"]
        if not messages:
            continue
        sent = [m for m in messages if m.status == "sent"]
        deal, lead = _inbox_deal(c, messages)
        rows.append({
            "contact": c,
            "last": sent[-1] if sent else None,  # the preview shows only delivered messages
            "last_any": messages[-1],
            "unread": sum(1 for m in sent if m.direction == "in" and not m.read),
            "waiting": sum(1 for m in messages if m.direction == "out" and m.status in ("draft", "pending_approval")),
            "flags": _inbox_flags(messages),
            "deal": deal,
            "lead": lead,
        })
    rows.sort(key=lambda r: (r["last_any"].created_at, r["last_any"].id), reverse=True)
    return rows


def _inbox_mark_read(contact_id: int) -> set[int]:
    """The person has now seen every delivered seller message in this thread; returns the ids that were
    unread until now, so the thread can mark them "New" once. (The Reader keeps its own record of what it
    has read in the event log, so this does not affect it.)"""
    unread = Message.query.filter_by(contact_id=contact_id, direction="in", status="sent", read=False).all()
    for m in unread:
        m.read = True
    if unread:
        db.session.commit()
    return {m.id for m in unread}


def _inbox_mailto(contact: Contact, messages: list[Message]) -> str:
    """A `mailto:` link that opens the user's own mail app with the latest *approved* fund message filled
    in. User-initiated only: the app itself never sends anything."""
    from urllib.parse import quote

    last_out = next((m for m in reversed(messages) if m.direction == "out" and m.status == "sent"), None)
    subject = (last_out.subject if last_out else None) or next(
        (m.subject for m in reversed(messages) if m.subject), None) or ""
    params = [("subject", subject), ("body", last_out.body if last_out else "")]
    query = "&".join(f"{k}={quote(v, safe='')}" for k, v in params if v)
    return f"mailto:{quote(contact.address or '', safe='@+')}" + (f"?{query}" if query else "")


@bp.route("/inbox/<int:contact_id>")
def inbox_thread(contact_id):
    """WP 4C: one conversation, as an email thread or a WhatsApp chat. Opening it marks seller messages read."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    new_ids = _inbox_mark_read(contact_id)
    messages = _inbox_messages(contact_id)
    deal, lead = _inbox_deal(contact, messages)
    return render_template("fund/inbox_thread.html", contact=contact, messages=messages, deal=deal, lead=lead,
                           new_ids=new_ids,
                           flags=_inbox_flags(messages),
                           mailto=_inbox_mailto(contact, messages) if contact.channel != "whatsapp" else None)


@bp.route("/inbox/<int:contact_id>/messages")
def inbox_thread_messages(contact_id):
    """HTMX partial, polled every 3 s by the thread page, so a new seller reply appears without reloading."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    new_ids = _inbox_mark_read(contact_id)
    return render_template("fund/_inbox_messages.html", contact=contact, messages=_inbox_messages(contact_id),
                           new_ids=new_ids)


@bp.route("/approvals")
def approvals():
    pending = Message.query.filter_by(status="pending_approval").all()
    rules = Rule.query.filter_by(status="pending_approval").all()
    return render_template("fund/approvals.html", pending=pending, rules=rules)


@bp.route("/deals")
def deals():
    return render_template("fund/deals.html", deals=Deal.query.order_by(Deal.created_at.desc()).all())


@bp.route("/markets")
def markets():
    from ..agents.market_watcher import asset_summary
    from ..config import DEFAULT_SETTINGS
    from ..market_data import recent_news

    row = db.session.get(Setting, "watchlist")
    watchlist = (row.value if row and row.value else None) or DEFAULT_SETTINGS["watchlist"]
    suggestions = Suggestion.query.all()  # newest day first, then the most confident
    suggestions.sort(key=lambda s: (s.created_at.date() if s.created_at else None, s.confidence or 0), reverse=True)
    return render_template("fund/markets.html", suggestions=suggestions,
                           playbook=Criterion.query.filter_by(active=True).order_by(Criterion.id).all(),
                           summaries=[s for s in (asset_summary(a) for a in watchlist) if s],
                           news=recent_news(limit=12), checked=request.args.get("checked", type=int))


@bp.route("/markets/check", methods=["POST"])
def check_markets():
    """The "Check markets now" button (WP 3E): apply the playbook to the stored prices and news.
    Fetches data first only when nothing is stored yet (live news is slow: TEAM_NOTES R9)."""
    from ..market_data import PricePoint
    from ..pipeline import market_watch

    new = market_watch(ingest=PricePoint.query.first() is None)
    return redirect(url_for("fund.markets", checked=len(new)))


@bp.route("/suggestions/<int:suggestion_id>/pick", methods=["POST"])
def pick_suggestion(suggestion_id):
    """Take or Skip on a suggestion card. Only a label for now: every suggestion is simulated either way (4E)."""
    s = db.session.get(Suggestion, suggestion_id) or abort(404)
    pick = request.form.get("pick")
    if pick not in ("take", "skip"):
        abort(400)
    s.user_pick = pick
    db.session.add(Event(agent="human", message=f"{pick.capitalize()} on suggestion: {s.side} {s.asset}",
                         data={"suggestion_id": s.id, "pick": pick}))
    db.session.commit()
    return redirect(url_for("fund.markets"))


@bp.route("/workflow")
def workflow():
    """Node graph of the multi-agent system (Cytoscape.js). Static in WP 4G, live in WP 7D."""
    return render_template("fund/workflow.html")


@bp.route("/rulebook")
def rulebook():
    return render_template("fund/rulebook.html", rules=Rule.query.order_by(Rule.created_at.desc()).all(),
                           events=Event.query.filter_by(agent="risk_agent").order_by(Event.ts.desc()).limit(20).all())


@bp.route("/settings")
def settings():
    return render_template("fund/settings.html", settings={s.key: s.value for s in Setting.query.all()})
