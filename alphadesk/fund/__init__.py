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
    """Home screen: KPIs, mini workflow graph, top leads, inbox preview, approvals, activity feed, markets.
    The key numbers and the activity feed (WP 4F) come from alphadesk/dashboard.py and refresh by HTMX polling."""
    from .. import dashboard as dash

    agent = request.args.get("agent") or ""
    return render_template("fund/dashboard.html", kpis=dash.kpis(), feed=dash.feed(agent), agent=agent,
                           feed_filters=dash.feed_filters(),
                           leads=Lead.query.filter_by(status="new").order_by(Lead.urgent.desc(),
                                                                             Lead.first_seen.desc()).limit(5).all())


@bp.route("/dashboard/kpis")
def dashboard_kpis():
    """HTMX partial (WP 4F): the key numbers row, polled every few seconds by the dashboard."""
    from .. import dashboard as dash

    return render_template("fund/_dashboard_kpis.html", kpis=dash.kpis())


@bp.route("/dashboard/feed")
def dashboard_feed():
    """HTMX partial (WP 4F): the activity feed, newest first. ?agent= filters (an agent, "plugin" or "warnings")."""
    from .. import dashboard as dash

    agent = request.args.get("agent") or ""
    return render_template("fund/_dashboard_feed.html", feed=dash.feed(agent), agent=agent)


@bp.route("/brief")
def brief():
    """Morning brief (WP 4A): leads grouped by status (new, watching, pursued, dismissed).
    In each group: 🔥 urgent first, then the Appraiser's discount (a valuation with confidence 0 means
    "fair value unknown" and counts as no discount), then its confidence, then the Scout's score."""
    from ..config import DEFAULT_SETTINGS

    valuations = {}  # lead id -> latest Valuation (WP 3B)
    for v in Valuation.query.order_by(Valuation.created_at, Valuation.id).all():
        valuations[v.lead_id] = v

    def rank(lead):
        v = valuations.get(lead.id)
        known = v is not None and (v.confidence or 0) > 0
        scout_score = ((lead.attributes or {}).get("scout") or {}).get("score") or 0
        return (not lead.urgent, -(v.discount_pct if known else 0.0), not known,
                -(v.confidence if known else 0.0), -scout_score)

    groups = {"new": [], "watching": [], "pursued": [], "dismissed": []}
    for lead in sorted(Lead.query.order_by(Lead.first_seen.desc(), Lead.id.desc()).all(), key=rank):
        groups.get(lead.status or "new", groups["new"]).append(lead)
    stored = {s.key: s.value for s in Setting.query.all()}
    current = {k: stored.get(k, DEFAULT_SETTINGS.get(k)) for k in ("asset_types", "location", "scan_schedule",
                                                                    "trust_level")}
    return render_template("fund/brief.html", groups=groups, valuations=valuations, current=current,
                           leads=groups["new"] + groups["watching"] + groups["pursued"],
                           scanned=request.args.get("scanned", type=int), urgent=request.args.get("urgent", type=int),
                           note=request.args.get("note"))


# Watch / Dismiss on the brief (WP 4A). "pursued" is set only by Pursue (POST /leads/<id>/pursue).
LEAD_STATUS_LABELS = {"new": "Moved back to new leads", "watching": "Watching", "dismissed": "Dismissed"}


@bp.route("/leads/<int:lead_id>/status", methods=["POST"])
def set_lead_status(lead_id):
    """Watch, Dismiss or Restore a lead from the morning brief. A pursued lead keeps its deal and can't change here."""
    from ..models import log

    lead = db.session.get(Lead, lead_id) or abort(404)
    status = request.form.get("status")
    if status not in LEAD_STATUS_LABELS:
        abort(400)
    if lead.status == "pursued":
        return redirect(url_for("fund.brief", note="This lead already has a deal; manage it from its lead page."))
    old = lead.status or "new"
    lead.status = status
    log("human", f"{LEAD_STATUS_LABELS[status]}: {lead.title[:60]}", lead_id=lead.id, status=status, previous=old)
    db.session.commit()
    return redirect(url_for("fund.brief", note=f"{LEAD_STATUS_LABELS[status]}: {lead.title[:60]}"))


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
    valuation = latest_valuation(lead_id)
    deal = Deal.query.filter_by(lead_id=lead_id).order_by(Deal.id.desc()).first()
    messages = (Message.query.filter_by(deal_id=deal.id).order_by(Message.created_at, Message.id).all()
                if deal else [])

    # WP 4B: positions (0–100 %) on the price scale, worked out here so the template does no arithmetic.
    price_scale = None
    if valuation and valuation.confidence > 0:
        comps = [c for c in (valuation.comparables or []) if isinstance(c.get("price"), (int, float))]
        prices = [lead.asking_price, valuation.fair_value] + [c["price"] for c in comps]
        lo, hi = min(prices), max(prices)
        pad = (hi - lo) * 0.08 or abs(hi) * 0.1 or 1.0
        lo, hi = max(0.0, lo - pad), hi + pad

        def pos(price):
            return round((price - lo) / (hi - lo) * 100, 1)

        price_scale = {
            "lo": lo, "hi": hi, "asking": pos(lead.asking_price), "fair": pos(valuation.fair_value),
            "comps": [{**c, "pos": pos(c["price"])} for c in comps],
            "comp_lo": pos(min(c["price"] for c in comps)) if comps else None,
            "comp_hi": pos(max(c["price"] for c in comps)) if comps else None,
            "gap": round(abs(valuation.fair_value - lead.asking_price), 2),
        }
    # Comparables the valuation used (the graph also shows similar listings dropped as outliers). None = not valued.
    used_ids = [c.get("lead_id") for c in (valuation.comparables or [])] if valuation else None

    return render_template("fund/lead.html", lead=lead, valuation=valuation, deal=deal,
                           messages=messages, readings={m.id: latest_reply(m.id) for m in messages if m.direction == "in"},
                           contact=db.session.get(Contact, lead.contact_id) if lead.contact_id else None,
                           contacts=Contact.query.order_by(Contact.name).all(), note=request.args.get("note"),
                           price_scale=price_scale, used_ids=used_ids)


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
    """A person approves a draft and it goes to the seller (WP 4D: `trust.approve` re-checks the walk-away
    limit and the rule engine, logs the click as "human", sends through DummyChannel("fund") and moves the
    deal to `contacted`). Used by the lead page and the Approvals page (form field next=approvals)."""
    from .. import trust

    msg = db.session.get(Message, message_id) or abort(404)
    if msg.direction != "out" or msg.status not in ("draft", "pending_approval"):
        abort(400)
    _ok, note = trust.approve(msg)
    if request.form.get("next") == "approvals":
        return redirect(url_for("fund.approvals", note=note))
    deal = db.session.get(Deal, msg.deal_id) if msg.deal_id else None
    lead_id = deal.lead_id if deal else None
    return redirect(url_for("fund.lead", lead_id=lead_id, note=note) if lead_id else url_for("fund.approvals", note=note))


@bp.route("/deals/<int:deal_id>/read", methods=["POST"])
def read_replies(deal_id):
    """Run the Reader on the seller's new messages for this deal (WP 3C). 6A will do this by itself."""
    from ..agents.reader import read_new

    deal = db.session.get(Deal, deal_id) or abort(404)
    results = read_new(deal.id)
    note = f"The Reader read {len(results)} new repl{'y' if len(results) == 1 else 'ies'}."
    if results:  # the Risk agent (5C) learns from the new flags and outcomes; never from the text
        from ..agents.risk_agent import review
        from ..models import log

        try:
            rules = review()
        except Exception as exc:  # a failed review must not lose the Reader's work; no rule is written
            db.session.rollback()
            log("risk_agent", f"Risk review failed ({type(exc).__name__}), no rule written", error=str(exc)[:300])
            db.session.commit()
            rules = []
        if rules:
            note += f" The Risk agent wrote {len(rules)} rule change{'s' if len(rules) != 1 else ''}."
    return redirect(url_for("fund.lead", lead_id=deal.lead_id, note=note))


@bp.route("/risk/review", methods=["POST"])
def risk_review():
    """Run the Risk agent now (WP 5C). The rulebook page (5B) has the button; the scheduler runs it daily."""
    from ..agents.risk_agent import review

    rules = review()
    active = sum(r.status == "active" for r in rules)
    note = (f"The Risk agent wrote {active} active rule{'s' if active != 1 else ''} and "
            f"{len(rules) - active} change{'s' if len(rules) - active != 1 else ''} waiting for approval."
            if rules else "The Risk agent found nothing new to change.")
    return redirect(url_for("fund.rulebook", note=note))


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
    """The approval queue (WP 4D): outgoing messages waiting for a person, and rules that loosen a limit."""
    from .. import trust

    return render_template("fund/approvals.html", note=request.args.get("note"), **_approvals_context(trust))


def _approvals_context(trust):
    items = trust.queue()
    level = trust.trust_level()
    return {"items": items, "pending": [i["msg"] for i in items if i["msg"].status == "pending_approval"],
            "rules": Rule.query.filter_by(status="pending_approval").order_by(Rule.created_at, Rule.id).all(),
            "level": level, "level_text": trust.LEVELS[level]}


@bp.route("/approvals/queue")
def approvals_queue():
    """HTMX partial, polled by the Approvals page (paused while an edit box is open)."""
    from .. import trust

    return render_template("fund/_approvals_queue.html", **_approvals_context(trust))


@bp.route("/approvals/messages/<int:message_id>/edit", methods=["POST"])
def approvals_edit(message_id):
    """Edit, then approve. An amount above the walk-away price is refused and nothing changes (rule 5)."""
    from .. import trust

    msg = db.session.get(Message, message_id) or abort(404)
    _ok, note = trust.edit_and_approve(msg, request.form.get("body", ""), request.form.get("subject"))
    return redirect(url_for("fund.approvals", note=note))


@bp.route("/approvals/messages/<int:message_id>/reject", methods=["POST"])
def approvals_reject(message_id):
    from .. import trust

    msg = db.session.get(Message, message_id) or abort(404)
    _ok, note = trust.reject(msg, request.form.get("reason", ""))
    return redirect(url_for("fund.approvals", note=note))


@bp.route("/approvals/rules/<int:rule_id>/<decision>", methods=["POST"])
def approvals_rule(rule_id, decision):
    """Approve or reject a pending rule (a looser rule from the Risk agent, WP 5C)."""
    from .. import trust

    rule = db.session.get(Rule, rule_id) or abort(404)
    if decision not in ("approve", "reject"):
        abort(400)
    _ok, note = (trust.approve_rule if decision == "approve" else trust.reject_rule)(rule)
    return redirect(url_for("fund.approvals", note=note))


@bp.route("/deals")
def deals():
    return render_template("fund/deals.html", deals=Deal.query.order_by(Deal.created_at.desc()).all())


@bp.route("/markets")
def markets():
    from .. import simulator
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
                           news=recent_news(limit=12), checked=request.args.get("checked", type=int),
                           sim=simulator.summary(), updated=request.args.get("updated", type=int))


@bp.route("/markets/check", methods=["POST"])
def check_markets():
    """The "Check markets now" button (WP 3E): apply the playbook to the stored prices and news.
    Fetches data first only when nothing is stored yet (live news is slow: TEAM_NOTES R9)."""
    from .. import simulator
    from ..market_data import PricePoint
    from ..pipeline import market_watch

    simulator.update_open_positions()  # fresh marks first: the daily loss stop counts them (WP 4E)
    new = market_watch(ingest=PricePoint.query.first() is None)
    return redirect(url_for("fund.markets", checked=len(new)))


@bp.route("/suggestions/<int:suggestion_id>/pick", methods=["POST"])
def pick_suggestion(suggestion_id):
    """Take or Skip on a suggestion card. Only a label: every suggestion is simulated either way, and the
    Markets page splits the simulator's P&L by pick (WP 4E)."""
    s = db.session.get(Suggestion, suggestion_id) or abort(404)
    pick = request.form.get("pick")
    if pick not in ("take", "skip"):
        abort(400)
    s.user_pick = pick
    db.session.add(Event(agent="human", message=f"{pick.capitalize()} on suggestion: {s.side} {s.asset}",
                         data={"suggestion_id": s.id, "pick": pick}))
    db.session.commit()
    return redirect(url_for("fund.markets"))


@bp.route("/markets/positions")
def market_positions():
    """HTMX partial (WP 4E), polled by the Markets page: simulator totals, open and closed trades."""
    from .. import simulator

    return render_template("fund/_markets_sim.html", sim=simulator.summary())


@bp.route("/markets/positions/update", methods=["POST"])
def update_positions():
    """The "Update positions now" button (WP 4E): check open trades against target, stop and expiry."""
    from .. import simulator

    closed = simulator.update_positions()
    db.session.commit()
    if request.headers.get("HX-Request"):
        return render_template("fund/_markets_sim.html", sim=simulator.summary(), updated=len(closed))
    return redirect(url_for("fund.markets", updated=len(closed)) + "#simulator")


@bp.route("/workflow")
def workflow():
    """Node graph of the multi-agent system (Cytoscape.js). Static in WP 4G, live in WP 7D.
    The nodes and edges come from alphadesk/workflow_graph.py; the page fetches /workflow/graph.json."""
    from .. import workflow_graph as wg

    counts = wg.event_counts()
    return render_template("fund/workflow.html", kinds=wg.KINDS, unmapped=counts.pop("_unmapped"),
                           nodes=[dict(wg.node_info(n), event_count=counts[n.id]) for n in wg.NODES],
                           edge_count=len(wg.EDGES), focus=request.args.get("node"))


@bp.route("/workflow/graph.json")
def workflow_graph_json():
    """Cytoscape.js elements for the workflow graph (WP 4G). WP 7D can add node states to the same ids."""
    from .. import workflow_graph as wg

    return jsonify({"elements": wg.elements(), "kinds": wg.KINDS})


@bp.route("/workflow/nodes/<node_id>/events")
def workflow_node_events(node_id):
    """HTMX partial: the side panel for one node, polled every few seconds (WP 4G)."""
    from .. import workflow_graph as wg

    node = wg.NODE_BY_ID.get(node_id) or abort(404)
    events, total = wg.events_for(node_id, limit=max(1, min(request.args.get("limit", 15, type=int), 100)))
    incoming = [(wg.NODE_BY_ID[e.source], e) for e in wg.EDGES if e.target == node_id]
    outgoing = [(wg.NODE_BY_ID[e.target], e) for e in wg.EDGES if e.source == node_id]
    return render_template("fund/_workflow_node.html", node=wg.node_info(node), kind=wg.KINDS[node.kind],
                           events=events, total=total, incoming=incoming, outgoing=outgoing)


@bp.route("/rulebook")
def rulebook():
    return render_template("fund/rulebook.html", rules=Rule.query.order_by(Rule.created_at.desc()).all(),
                           events=Event.query.filter_by(agent="risk_agent").order_by(Event.ts.desc()).limit(20).all())


@bp.route("/settings")
def settings():
    """Settings (WP 4A): asset types, location, scan time and trust level are editable; the fund policy is shown
    read-only here (its own editing page is WP 5B)."""
    from ..config import DEFAULT_SETTINGS

    stored = {s.key: s.value for s in Setting.query.all()}
    current = {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if v is not None}}
    hour, minute = _scan_time(current.get("scan_schedule"))
    form = {"asset_types": list(current.get("asset_types") or []), "location": current.get("location") or "",
            "scan_time": f"{hour:02d}:{minute:02d}", "trust_level": _as_trust_level(current.get("trust_level"))}
    return _render_settings(form, current, errors=[], note=request.args.get("note"))


# Trust levels as SPEC §5 explains them (WP 4A shows and stores them; WP 4D makes the Closer follow them).
TRUST_LEVELS = [
    (0, "Suggest", "The AI only writes drafts. A person sends every message."),
    (1, "Approve each", "The AI writes each message; it is sent only after a person clicks Approve. (Default)"),
    (2, "Auto first contact", "The AI may send the first message of a deal by itself, with its opening offer "
                              "(set in code, never above the walk-away price). Every later message waits for "
                              "approval."),
    (3, "Autonomous", "The AI negotiates alone, within the fund policy and the rulebook. A person approves the "
                      "final deal."),
]


def _scan_time(text) -> tuple[int, int]:
    from ..scheduler import parse_schedule

    return parse_schedule(text if isinstance(text, str) else None)


def _as_trust_level(value) -> int:
    try:
        level = int(value)
    except (TypeError, ValueError):
        return 1
    return level if 0 <= level <= 3 else 1


def _render_settings(form, current, errors, note=None, status=200):
    from ..config import ASSET_TYPES
    from ..plugins import REGISTRY

    return render_template("fund/settings.html", settings=current, form=form, errors=errors, note=note,
                           asset_types=ASSET_TYPES, plugins=set(REGISTRY), trust_levels=TRUST_LEVELS), status


@bp.route("/settings", methods=["POST"])
def save_settings():
    """Save asset types, location, scan time and trust level. A new scan time moves the scheduler's jobs (R12)."""
    import re

    from .. import scheduler
    from ..config import ASSET_TYPES, DEFAULT_SETTINGS
    from ..models import log

    errors = []
    ticked = request.form.getlist("asset_types")
    if set(ticked) - set(ASSET_TYPES):
        errors.append("Unknown asset type: " + ", ".join(sorted(set(ticked) - set(ASSET_TYPES))) + ".")
    asset_types = [t for t in ASSET_TYPES if t in ticked]
    location = " ".join((request.form.get("location") or "").split())
    if not location:
        errors.append("Location can't be empty.")
    elif len(location) > 100:
        errors.append("Location must be at most 100 characters.")
    scan_time = (request.form.get("scan_time") or "").strip()
    match = re.fullmatch(r"(?:daily\s+)?(\d{1,2}):(\d{2})(?::\d{2})?", scan_time)
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        errors.append("Scan time must be a time of day such as 07:00.")
        schedule = None
    else:
        schedule = f"daily {int(match.group(1)):02d}:{int(match.group(2)):02d}"
    trust_level = request.form.get("trust_level", type=int)
    if trust_level not in (0, 1, 2, 3):
        errors.append("Pick a trust level from 0 to 3.")

    if errors:
        stored = {s.key: s.value for s in Setting.query.all()}
        current = {**DEFAULT_SETTINGS, **{k: v for k, v in stored.items() if v is not None}}
        form = {"asset_types": asset_types, "location": location, "scan_time": scan_time, "trust_level": trust_level}
        return _render_settings(form, current, errors, status=400)

    changes = {}
    for key, value in (("asset_types", asset_types), ("location", location), ("scan_schedule", schedule),
                       ("trust_level", trust_level)):
        row = db.session.get(Setting, key)
        if row is None:
            row = Setting(key=key, value=DEFAULT_SETTINGS.get(key))
            db.session.add(row)
        if row.value != value:
            changes[key] = {"from": row.value, "to": value}
            row.value = value
    if not changes:
        return redirect(url_for("fund.settings", note="Nothing changed."))
    log("human", "Settings changed: " + ", ".join(changes), changes=changes)
    db.session.commit()

    note = "Saved: " + ", ".join(k.replace("_", " ") for k in changes) + "."
    if "scan_schedule" in changes:
        moved = scheduler.reschedule_scan(schedule)
        note += (f" The morning scan now runs {schedule}." if moved
                 else f" The morning scan will run {schedule} once the server's scheduler starts.")
    if not asset_types:
        note += " No asset types are ticked, so the Scout will find nothing."
    return redirect(url_for("fund.settings", note=note))
