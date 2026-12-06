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
    return render_template("fund/inbox.html")


@bp.route("/inbox/threads")
def inbox_threads():
    """HTMX partial, polled every few seconds by the inbox page."""
    threads = Message.query.filter_by(status="sent").order_by(Message.created_at.desc()).all()
    contacts = {c.id: c for c in Contact.query.all()}
    return render_template("fund/_threads.html", threads=threads, contacts=contacts)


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
