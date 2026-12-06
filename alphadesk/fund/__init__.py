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
    from .display import tz_label

    return {"fund_nav": NAV, "tz_label": tz_label()}


def _register_display_filters(state):
    """WP 11A: app-wide display filters (localtime, money, words, asset_name), for the fund and the Seller Sim."""
    from .display import FILTERS, TESTS

    state.app.jinja_env.filters.update(FILTERS)
    state.app.jinja_env.tests.update(TESTS)


bp.record_once(_register_display_filters)


@bp.route("/")
def dashboard():
    """Home screen: KPIs, mini workflow graph, top leads, inbox preview, approvals, activity feed, markets.
    The key numbers and the activity feed (WP 4F) come from alphadesk/dashboard.py and refresh by HTMX polling."""
    from .. import dashboard as dash

    agent = request.args.get("agent") or ""
    groups, valuations = _ranked_leads()
    return render_template("fund/dashboard.html", kpis=dash.kpis(), feed=dash.feed(agent), agent=agent,
                           feed_filters=dash.feed_filters(), note=request.args.get("note"), **_today(dash),
                           leads=groups["new"][:5], valuations=valuations)


def _today(dash) -> dict:
    """WP 7F (Dashboard v2): the story of the day, inbox preview, quick approvals, markets P&L, deal timelines,
    and the newest rule and playbook changes."""
    return {"story": dash.story(), "inbox": dash.inbox_preview(), "quick": dash.quick_approvals(),
            "pnl": dash.markets_pnl(), "timelines": dash.deal_timelines(), "changes": dash.recent_changes()}


@bp.route("/dashboard/today")
def dashboard_today():
    """HTMX partial (WP 7F): everything under the workflow graph, polled every 5 s by the dashboard."""
    from .. import dashboard as dash

    return render_template("fund/_dashboard_today.html", **_today(dash))


def _back(note: str):
    """Where an approval button goes afterwards: the dashboard's quick approvals (form field next=dashboard)
    or the Approvals page."""
    if request.form.get("next") == "dashboard":
        return redirect(url_for("fund.dashboard", note=note) + "#approve-now")
    return redirect(url_for("fund.approvals", note=note))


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
    "fair value unknown" and counts as no discount), then its confidence, then the Scout's score.
    Guard-flagged leads (scam, injection) go to the bottom of their group (R30, WP 5D), so scams never top it."""
    from ..config import DEFAULT_SETTINGS

    groups, valuations = _ranked_leads()
    stored = {s.key: s.value for s in Setting.query.all()}
    current = {k: stored.get(k, DEFAULT_SETTINGS.get(k)) for k in ("asset_types", "location", "scan_schedule",
                                                                    "trust_level")}
    return render_template("fund/brief.html", groups=groups, valuations=valuations, current=current,
                           leads=groups["new"] + groups["watching"] + groups["pursued"],
                           scanned=request.args.get("scanned", type=int), urgent=request.args.get("urgent", type=int),
                           note=request.args.get("note"))


def _ranked_leads() -> tuple[dict, dict]:
    """The brief's order (WP 4A, R30), shared with the dashboard's "Top leads" (WP 11A): ({status: [Lead]},
    {lead id: latest Valuation}). In each group: 🔥 urgent first, then the Appraiser's discount (confidence 0 =
    "fair value unknown" = no discount), its confidence, the Scout's score; guard-flagged leads last."""
    from ..agents.portfolio_manager import is_flagged

    valuations = {}  # lead id -> latest Valuation (WP 3B)
    for v in Valuation.query.order_by(Valuation.created_at, Valuation.id).all():
        valuations[v.lead_id] = v

    def rank(lead):
        v = valuations.get(lead.id)
        known = v is not None and (v.confidence or 0) > 0
        scout_score = ((lead.attributes or {}).get("scout") or {}).get("score") or 0
        return (is_flagged(lead), not lead.urgent, -(v.discount_pct if known else 0.0), not known,
                -(v.confidence if known else 0.0), -scout_score)

    groups = {"new": [], "watching": [], "pursued": [], "dismissed": []}
    for lead in sorted(Lead.query.order_by(Lead.first_seen.desc(), Lead.id.desc()).all(), key=rank):
        groups.get(lead.status or "new", groups["new"]).append(lead)
    return groups, valuations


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
    from .. import workflow

    before = db.session.query(db.func.max(Event.id)).scalar() or 0
    _deal, _message, note = start_deal(lead, contact)
    path = workflow.last_path(lead_id=lead.id, after_event_id=before)
    if path:
        note += f" Chain: {workflow.describe(path)}."  # WP 7A: the LangGraph path this click ran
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
    if request.form.get("next") in ("approvals", "dashboard"):
        return _back(note)
    deal = db.session.get(Deal, msg.deal_id) if msg.deal_id else None
    lead_id = deal.lead_id if deal else None
    return redirect(url_for("fund.lead", lead_id=lead_id, note=note) if lead_id else url_for("fund.approvals", note=note))


@bp.route("/deals/<int:deal_id>/read", methods=["POST"])
def read_replies(deal_id):
    """Run the Reader on the seller's new messages for this deal (WP 3C), then the Risk agent (5C) if anything
    was read, then the Closer's next step (WP 6A: counter, accept, follow up or walk away, through the trust
    level). The scheduler's negotiation job does the same for every open deal every few seconds."""
    from ..pipeline import negotiate_deal

    from .. import workflow

    deal = db.session.get(Deal, deal_id) or abort(404)
    before = db.session.query(db.func.max(Event.id)).scalar() or 0
    result = negotiate_deal(deal)
    n, rules = result["read"], result["rules"]
    note = f"The Reader read {n} new repl{'y' if n == 1 else 'ies'}."
    if rules:
        note += f" The Risk agent wrote {len(rules)} rule change{'s' if len(rules) != 1 else ''}."
    if result["note"]:
        note += f" Closer: {result['note']}"
    path = workflow.last_path(deal_id=deal.id, after_event_id=before)
    if path:
        note += f" Chain: {workflow.describe(path)}."  # WP 7A
    return redirect(url_for("fund.lead", lead_id=deal.lead_id, note=note))


@bp.route("/risk/review", methods=["POST"])
def risk_review():
    """Run the Risk agent now (WP 5C). The rulebook page (5B) has the button; the scheduler runs it daily."""
    from ..pipeline import risk_review

    rules = risk_review()  # WP 7E: one at a time with negotiations
    active = sum(r.status == "active" for r in rules)
    note = (f"The Risk agent wrote {active} active rule{'s' if active != 1 else ''} and "
            f"{len(rules) - active} change{'s' if len(rules) - active != 1 else ''} waiting for approval."
            if rules else "The Risk agent found nothing new to change.")
    return redirect(url_for("fund.rulebook", note=note))


@bp.route("/leads/<int:lead_id>/graph.json")
def lead_graph(lead_id):
    """The comparables knowledge graph as Cytoscape.js elements (WP 3B; drawn by WP 4B)."""
    from ..agents.appraiser import graph_for

    from ..agents.appraiser import latest_valuation

    lead = db.session.get(Lead, lead_id) or abort(404)
    return jsonify(with_vector_comparables(graph_for(lead), lead, latest_valuation(lead_id)))


def with_vector_comparables(data: dict, lead: Lead, valuation: Valuation | None) -> dict:
    """WP 11A (R43, display only): add the comparables the valuation used that the knowledge graph doesn't hold
    (found only by vector search) to the graph's Cytoscape elements, each linked to the lead with its
    similarity and marked `via: "vector"`, so the picture shows every listing the fair value rests on."""
    elements = data.setdefault("elements", {})
    nodes, edges = elements.setdefault("nodes", []), elements.setdefault("edges", [])
    target = next((n["data"]["id"] for n in nodes if n.get("data", {}).get("is_target")), f"lead:{lead.id}")
    have = {n.get("data", {}).get("lead_id") for n in nodes}
    for c in (valuation.comparables or []) if valuation else []:
        lid = c.get("lead_id")
        if lid is None or lid in have or not isinstance(c.get("price"), (int, float)):
            continue
        have.add(lid)
        node_id = f"lead:{lid}"
        nodes.append({"data": {"id": node_id, "kind": "lead", "lead_id": lid, "label": (c.get("title") or "")[:60],
                               "price": c["price"], "is_target": False, "via": "vector",
                               "citation": c.get("citation") or node_id}})
        edges.append({"data": {"id": f"vector:{target}:{node_id}", "source": target, "target": node_id,
                               "kind": "similar", "weight": float(c.get("similarity") or 0), "via": "vector"}})
    return data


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


@bp.app_template_filter("guard_reasons")
def _guard_reasons(text) -> list[str]:
    """WP 5A: why the guard flags a seller's text, shown in both threads (fund inbox and Seller Sim).
    Recomputed with guard.explain() (rules only, no logging, no LLM), since Message stores only the flags."""
    from .. import guard

    return guard.explain(text)


@bp.app_template_filter("rule_change")
def _rule_change(rule) -> str:
    """WP 8B: what approving a pending rule change does, in words (rules.describe_change)."""
    from .. import rules

    return rules.describe_change(rule)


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
    return _back(note)


@bp.route("/approvals/rules/<int:rule_id>/<decision>", methods=["POST"])
def approvals_rule(rule_id, decision):
    """Approve or reject a pending rule (a looser rule from the Risk agent, WP 5C)."""
    from .. import trust

    rule = db.session.get(Rule, rule_id) or abort(404)
    if decision not in ("approve", "reject"):
        abort(400)
    _ok, note = (trust.approve_rule if decision == "approve" else trust.reject_rule)(rule)
    return _back(note)


@bp.route("/deals")
def deals():
    """WP 6B: the pipeline board, one column per stage (alphadesk/deals_view.py), refreshed by HTMX."""
    from .. import deals_view

    return render_template("fund/deals.html", board=deals_view.board())


# ---- WP 6B: the board partial and one deal's page (kept next to deals() so other WPs merge cleanly) ----

@bp.route("/deals/board")
def deals_board():
    """HTMX partial, polled every 5 s by the Deals page."""
    from .. import deals_view

    return render_template("fund/_deals_board.html", board=deals_view.board())


@bp.route("/deals/<int:deal_id>")
def deal_detail(deal_id):
    """WP 6B: one deal: stage timeline, offers, messages, rule verdicts and the full event history."""
    from .. import deals_view

    deal = db.session.get(Deal, deal_id) or abort(404)
    return render_template("fund/deal_detail.html", **deals_view.detail(deal))


@bp.route("/deals/<int:deal_id>/history")
def deal_history(deal_id):
    """HTMX partial, polled every 5 s by the deal page: everything below the header."""
    from .. import deals_view

    deal = db.session.get(Deal, deal_id) or abort(404)
    return render_template("fund/_deals_detail_body.html", **deals_view.detail(deal))


@bp.route("/markets")
def markets():
    from .. import simulator
    from ..agents import market_analyst
    from ..agents.market_watcher import asset_summary
    from ..config import DEFAULT_SETTINGS
    from ..market_data import recent_news

    row = db.session.get(Setting, "watchlist")
    watchlist = (row.value if row and row.value else None) or DEFAULT_SETTINGS["watchlist"]
    suggestions = Suggestion.query.all()  # newest day first, then the most confident
    suggestions.sort(key=lambda s: (s.created_at.date() if s.created_at else None, s.confidence or 0), reverse=True)
    return render_template("fund/markets.html", suggestions=suggestions,
                           playbook=Criterion.query.filter_by(active=True).order_by(Criterion.id).all(),
                           rules=market_analyst.playbook_history(), changes=market_analyst.change_log(),
                           reviewed=request.args.get("reviewed", type=int),
                           summaries=[s for s in (asset_summary(a) for a in watchlist) if s],
                           news=recent_news(limit=12), checked=request.args.get("checked", type=int),
                           sim=simulator.summary(), updated=request.args.get("updated", type=int),
                           chain=request.args.get("chain"))


@bp.route("/markets/check", methods=["POST"])
def check_markets():
    """The "Check markets now" button (WP 3E): apply the playbook to the stored prices and news.
    Fetches data first only when nothing is stored yet (live news is slow: TEAM_NOTES R9)."""
    from .. import workflow
    from ..market_data import PricePoint
    from ..pipeline import market_watch

    before = db.session.query(db.func.max(Event.id)).scalar() or 0
    new = market_watch(ingest=PricePoint.query.first() is None)  # WP 7C: the workflow's "markets" path
    path = workflow.last_path(after_event_id=before)
    return redirect(url_for("fund.markets", checked=len(new), chain=workflow.describe(path) if path else None))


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
    from ..pipeline import track_markets

    closed = track_markets()["closed"]  # WP 7C: a close is reviewed by the Market analyst right away
    if request.headers.get("HX-Request"):
        return render_template("fund/_markets_sim.html", sim=simulator.summary(), updated=len(closed))
    return redirect(url_for("fund.markets", updated=len(closed)) + "#simulator")


@bp.route("/markets/suggestions/<int:suggestion_id>")
def follow_suggestion(suggestion_id):
    """WP 7C: one suggestion followed through the markets flow, from the headline to the analyst's review."""
    from ..markets_view import trail

    s = db.session.get(Suggestion, suggestion_id) or abort(404)
    return render_template("fund/suggestion.html", t=trail(s))


@bp.route("/markets/suggestions/<int:suggestion_id>/trail")
def suggestion_trail(suggestion_id):
    """HTMX partial polled by the Follow page every 3 s until the trail is done."""
    from ..markets_view import trail

    s = db.session.get(Suggestion, suggestion_id) or abort(404)
    return render_template("fund/_suggestion_trail.html", t=trail(s))


@bp.route("/markets/suggestions/<int:suggestion_id>.json")
def suggestion_trail_json(suggestion_id):
    """The same trail as JSON, with workflow node ids (for 7D's "follow one" replay)."""
    from ..markets_view import as_json, trail

    s = db.session.get(Suggestion, suggestion_id) or abort(404)
    return as_json(trail(s))


@bp.route("/markets/review", methods=["POST"], endpoint="review_playbook")
def review_playbook_now():
    """The "Review playbook now" button (WP 6C): the Market analyst judges the simulator's closed trades and
    may save new playbook versions (logged in the change log). Positions are updated first, so fresh closes count."""
    from ..pipeline import review_playbook, track_markets

    tracked = track_markets()  # fresh closes first, reviewed at once (WP 7C); one at a time (WP 7E)
    changed = tracked["changes"] + ([] if tracked["closed"] else review_playbook())
    return redirect(url_for("fund.markets", reviewed=len(changed)) + "#playbook")


@bp.route("/workflow")
def workflow():
    """Node graph of the multi-agent system (Cytoscape.js). Static in WP 4G, live in WP 7D.
    The nodes and edges come from alphadesk/workflow_graph.py; the page fetches /workflow/graph.json."""
    from .. import workflow_graph as wg

    from .. import workflow_live

    counts = wg.event_counts()
    return render_template("fund/workflow.html", kinds=wg.KINDS, unmapped=counts.pop("_unmapped"),
                           nodes=[dict(wg.node_info(n), event_count=counts[n.id]) for n in wg.NODES],
                           edge_count=len(wg.EDGES), focus=request.args.get("node"),
                           choices=workflow_live.replay_choices(),
                           replay_deal=request.args.get("deal", type=int),
                           replay_suggestion=request.args.get("suggestion", type=int))


@bp.route("/workflow/state.json")
def workflow_state_json():
    """WP 7D: what the live graph shows now (node states, red edges, new rules) and the events since `since`.
    Polled every 1.5 s by the Workflow page and the dashboard. Read-only."""
    from .. import workflow_live

    return jsonify(workflow_live.state(since=request.args.get("since", 0, type=int)))


@bp.route("/workflow/replay.json")
def workflow_replay_json():
    """WP 7D: "follow one deal" (?deal=ID) or one suggestion (?suggestion=ID), step by step."""
    from .. import workflow_live

    data = workflow_live.replay(deal_id=request.args.get("deal", type=int),
                                suggestion_id=request.args.get("suggestion", type=int))
    return jsonify(data) if data is not None else (jsonify({"error": "not found"}), 404)


@bp.route("/workflow/graph.json")
def workflow_graph_json():
    """Cytoscape.js elements for the workflow graph (WP 4G). WP 7D can add node states to the same ids."""
    from .. import workflow_graph as wg

    return jsonify({"elements": wg.elements(), "kinds": wg.KINDS})


@bp.route("/workflow/langgraph.json")
def workflow_langgraph_json():
    """The buyer workflow as LangGraph defines it (WP 7A): nodes, edges (conditional or not) and the latest
    runs. 7D can light up these node ids; they are the same ids as /workflow/graph.json."""
    from .. import workflow

    runs = (Event.query.filter_by(agent=workflow.AGENT).order_by(Event.id.desc()).limit(20).all())
    return jsonify({**workflow.definition(), "modes": list(workflow.MODES),
                    "runs": [{"id": e.id, "ts": e.ts.isoformat() if e.ts else None, "deal_id": e.deal_id,
                              **{k: (e.data or {}).get(k) for k in ("mode", "path", "lead_id", "message_id")}}
                             for e in runs]})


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
    """Rulebook (WP 5B): active, pending and retired rules in plain words, who wrote each, the rule engine's
    recent decisions, and forms to add or retire a rule. The Risk review button posts to /risk/review (5C)."""
    return render_template("fund/rulebook.html", **_rulebook_context(),
                           note=request.args.get("note"), error=request.args.get("error"))


RULEBOOK_FIELDS = ["discount_pct", "confidence", "amount_base", "amount", "seller_flags", "guard_flags",
                   "deposit_requested", "asset_type", "currency", "offer", "asking_price", "fair_value", "kind",
                   "trust_level", "deal_stage", "price", "stake", "asset", "side"]


def _rulebook_context() -> dict:
    from .. import rules
    from ..config import ASSET_TYPES
    from ..policy import BUCKETS, fund_policy

    def row(r):
        return {"rule": r, "words": rules.describe_rule(r), "problem": rules.rule_problem(r),
                "replaces": (r.condition or {}).get("replaces") if isinstance(r.condition, dict) else None}

    all_rules = Rule.query.order_by(Rule.created_at.desc(), Rule.id.desc()).all()
    scopes = ["all"] + ASSET_TYPES + sorted({b for b in BUCKETS.values()} - set(ASSET_TYPES))
    return {
        "active": [row(r) for r in all_rules if r.status == "active"],
        "pending": [row(r) for r in all_rules if r.status == "pending_approval"],
        "retired": [row(r) for r in all_rules if r.status not in ("active", "pending_approval")],
        "decisions": _rulebook_decisions(),
        "risk_events": Event.query.filter_by(agent="risk_agent").order_by(Event.ts.desc(), Event.id.desc())
        .limit(10).all(),
        "policy": fund_policy(), "scopes": scopes, "fields": RULEBOOK_FIELDS, "field_words": rules.FIELD_WORDS,
        "ops": rules.OP_WORDS, "actions": rules.ACTION_WORDS,
    }


def _rulebook_decisions(limit: int = 20) -> list[Event]:
    return (Event.query.filter_by(agent="rule_engine").order_by(Event.ts.desc(), Event.id.desc()).limit(limit).all())


@bp.route("/rulebook/decisions")
def rulebook_decisions():
    """HTMX partial (WP 5B): the rule engine's latest blocks and approval requests, polled by the Rulebook."""
    return render_template("fund/_rulebook_decisions.html", decisions=_rulebook_decisions())


def _rule_value(text: str, op: str):
    """A typed value from the form: a list for in / not_in, else a number, yes/no, or text."""
    def one(t):
        t = t.strip()
        if t.lower() in ("true", "yes"):
            return True
        if t.lower() in ("false", "no"):
            return False
        try:
            number = float(t.replace(",", ""))
            return int(number) if number.is_integer() else number
        except ValueError:
            return t
    if op in ("in", "not_in"):
        return [one(t) for t in text.split(",") if t.strip()]
    return one(text)


@bp.route("/rulebook/rules", methods=["POST"])
def add_rule():
    """A person adds a rule (author "human"). It is active at once: a rule can only block or ask for approval,
    so it never loosens the fund policy."""
    from .. import rules
    from ..models import log

    ctx = _rulebook_context()
    f = request.form
    field, op, action = f.get("field", ""), f.get("op", ""), f.get("rule_action", "")
    scope, applies = f.get("scope", "all"), f.get("applies_to", "any")
    text, reason = (f.get("value") or "").strip(), " ".join((f.get("reason") or "").split())
    errors = []
    if field not in RULEBOOK_FIELDS:
        errors.append("Pick what the rule looks at.")
    if op not in rules.OPS:
        errors.append("Pick a comparison.")
    if action not in rules.RULE_ACTIONS:
        errors.append("Pick block or ask a person.")
    if scope not in ctx["scopes"]:
        errors.append("Pick where the rule applies.")
    if applies != "any" and applies not in rules.ACTIONS:
        errors.append("Pick which action the rule checks.")
    if not text:
        errors.append("Give a value to compare with.")
    if not reason:
        errors.append("Say why (the reason is shown with every block).")
    value = _rule_value(text, op)
    if op in (">", ">=", "<", "<=") and (isinstance(value, bool) or not isinstance(value, (int, float))):
        errors.append("Above / below need a number.")
    if errors:
        return redirect(url_for("fund.rulebook", error=" ".join(errors)))
    condition = {"field": field, "op": op, "value": value}
    if applies != "any":
        condition = {"all": [{"field": "action", "op": "==", "value": applies}, condition]}
    try:
        rules.validate(condition)
    except rules.RuleError as exc:
        return redirect(url_for("fund.rulebook", error=f"That rule can't be read: {exc}."))
    rule = Rule(scope=scope, condition=condition, action=action, reason=reason[:500], author="human", status="active")
    db.session.add(rule)
    db.session.flush()
    log("human", f"Added rule #{rule.id}: {rules.describe_rule(rule)}", rule_id=rule.id, condition=condition,
        action=action, scope=scope, reason=rule.reason)
    db.session.commit()
    return redirect(url_for("fund.rulebook", note=f"Rule #{rule.id} added and active."))


@bp.route("/rulebook/rules/<int:rule_id>/retire", methods=["POST"])
def retire_rule(rule_id):
    """A person retires an active or pending rule. Logged as "human"."""
    from .. import rules
    from ..models import log

    rule = db.session.get(Rule, rule_id) or abort(404)
    if rule.status not in ("active", "pending_approval"):
        return redirect(url_for("fund.rulebook", error=f"Rule #{rule.id} is already {rule.status}."))
    was = rule.status
    rule.status = "retired"
    log("human", f"Retired rule #{rule.id} v{rule.version}: {rules.describe_rule(rule)}", rule_id=rule.id,
        version=rule.version, was=was, condition=rule.condition, action=rule.action, scope=rule.scope)
    db.session.commit()
    return redirect(url_for("fund.rulebook", note=f"Rule #{rule.id} retired; it is no longer enforced."))


@bp.route("/settings")
def settings():
    """Settings (WP 4A): asset types, location, scan time and trust level. The fund policy has its own form
    (WP 5B, POST /settings/policy) with the base currency selector."""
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


def _render_settings(form, current, errors, note=None, status=200, policy_form=None, policy_errors=None):
    from ..config import ASSET_TYPES, SUPPORTED_CURRENCIES
    from ..money import AED_PER_USD
    from ..plugins import REGISTRY
    from ..policy import fund_policy

    policy = fund_policy()  # never the raw Setting: an old database without a policy currency shows the defaults
    return render_template("fund/settings.html", settings=current, form=form, errors=errors, note=note,
                           asset_types=ASSET_TYPES, plugins=set(REGISTRY), trust_levels=TRUST_LEVELS,
                           policy=policy, policy_form=policy_form or _policy_form(policy),
                           policy_errors=policy_errors or [], currencies=SUPPORTED_CURRENCIES,
                           aed_per_usd=AED_PER_USD), status


POLICY_AMOUNTS = ("total_budget", "max_per_deal")  # in the policy currency; converted when it changes


def _policy_form(policy: dict) -> dict:
    """The policy as the form shows it (numbers as plain text without separators)."""
    def plain(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return ""
        return f"{v:.0f}" if v.is_integer() else f"{v:.2f}"
    shares = policy.get("max_share_pct") or {}
    return {"currency": policy.get("currency") or "AED",
            **{k: plain(policy.get(k)) for k in (*POLICY_AMOUNTS, "sim_starting_cash", "sim_daily_loss_stop_pct")},
            "shares": {b: plain(shares.get(b)) for b in _policy_buckets(policy)}}


def _policy_buckets(policy: dict) -> list[str]:
    from ..policy import BUCKETS

    known = list(dict.fromkeys(["property", "business", "marketplace", "markets", *BUCKETS.values()]))
    return known + [b for b in (policy.get("max_share_pct") or {}) if b not in known]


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


@bp.route("/settings/reset-demo", methods=["POST"])
def reset_demo():
    """The "Reset the demo" button (WP 7B): same as `flask seed-demo`. Wipes every table. The form must send
    confirm=RESET (typed by the person), so a stray click can't wipe the database."""
    from .. import demo

    if request.form.get("confirm", "").strip().upper() != "RESET":
        return redirect(url_for("fund.settings", note="Not reset: type RESET to confirm."))
    s = demo.reset(scan=request.form.get("scan") == "1")
    note = f"Demo reset: {len(s['sellers'])} sellers, {s['prices']} prices, {s['news']} headlines."
    if request.form.get("scan") == "1":
        note += f" Scanned {s['leads']} leads, {s['linked']} with a demo seller."
    return redirect(url_for("fund.settings", note=note))


@bp.route("/settings/policy", methods=["POST"])
def save_policy():
    """Edit the fund policy (WP 5B). The amounts are entered in the CURRENT policy currency; picking the other
    currency converts them at the peg (money.convert, rounded to cents). Logged as "human"."""
    from ..config import SUPPORTED_CURRENCIES
    from ..models import log
    from ..money import convert
    from ..policy import fund_policy

    old = fund_policy()
    old_cur = old.get("currency") or "AED"
    f = request.form
    errors = []

    def number(key, label, low=0.0, high=None, low_ok=False):
        text = (f.get(key) or "").replace(",", "").strip()
        try:
            value = float(text)
        except ValueError:
            errors.append(f"{label} must be a number.")
            return None
        if value != value or value in (float("inf"), float("-inf")) or (value < low if low_ok else value <= low) \
                or (high is not None and value > high):
            errors.append(f"{label} must be {'at least' if low_ok else 'above'} {low:g}"
                          + (f" and at most {high:g}." if high is not None else "."))
            return None
        return value

    new_cur = (f.get("currency") or old_cur).upper()
    if new_cur not in SUPPORTED_CURRENCIES:
        errors.append("Pick AED or USD for the policy currency.")
    total = number("total_budget", "Total fund budget")
    per_deal = number("max_per_deal", "Maximum per deal")
    if total is not None and per_deal is not None and per_deal > total:
        errors.append("The maximum per deal can't be more than the total fund budget.")
    shares = {}
    for bucket in _policy_buckets(old):
        if f.get(f"share_{bucket}") is not None:
            shares[bucket] = number(f"share_{bucket}", f"Maximum share for {bucket}", 0, 100, low_ok=True)
    sim_cash = number("sim_starting_cash", "Simulator starting cash (USD)")
    loss_stop = number("sim_daily_loss_stop_pct", "Daily loss stop", 0, 100)

    if errors:
        from ..config import DEFAULT_SETTINGS

        current = {**DEFAULT_SETTINGS, **{s.key: s.value for s in Setting.query.all() if s.value is not None}}
        hour, minute = _scan_time(current.get("scan_schedule"))
        form = {"asset_types": list(current.get("asset_types") or []), "location": current.get("location") or "",
                "scan_time": f"{hour:02d}:{minute:02d}", "trust_level": _as_trust_level(current.get("trust_level"))}
        policy_form = {"currency": new_cur if new_cur in SUPPORTED_CURRENCIES else old_cur,
                       **{k: f.get(k, "") for k in (*POLICY_AMOUNTS, "sim_starting_cash", "sim_daily_loss_stop_pct")},
                       "shares": {b: f.get(f"share_{b}", "") for b in _policy_buckets(old)}}
        return _render_settings(form, current, [], status=400, policy_form=policy_form, policy_errors=errors)

    def whole(v):
        return int(v) if float(v).is_integer() else round(v, 2)

    new = dict(old)
    new["currency"] = new_cur
    new["total_budget"] = whole(round(convert(total, old_cur, new_cur), 2))
    new["max_per_deal"] = whole(round(convert(per_deal, old_cur, new_cur), 2))
    new["max_share_pct"] = {**(old.get("max_share_pct") or {}), **{b: whole(v) for b, v in shares.items()}}
    new["sim_starting_cash"] = whole(sim_cash)
    new["sim_daily_loss_stop_pct"] = whole(loss_stop)

    changes = {k: {"from": old.get(k), "to": v} for k, v in new.items() if old.get(k) != v}
    if not changes:
        return redirect(url_for("fund.settings", note="Fund policy: nothing changed."))
    row = db.session.get(Setting, "fund_policy")
    if row is None:
        row = Setting(key="fund_policy")
        db.session.add(row)
    row.value = new
    switched = f" Switched the policy currency from {old_cur} to {new_cur} (converted at the peg)." \
        if new_cur != old_cur else ""
    log("human", "Fund policy changed: " + ", ".join(k.replace("_", " ") for k in changes) + "." + switched,
        changes=changes, currency=new_cur)
    db.session.commit()
    return redirect(url_for("fund.settings", note="Fund policy saved." + switched))
