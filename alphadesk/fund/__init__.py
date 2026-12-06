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
    return render_template("fund/inbox.html")


@bp.route("/inbox/threads")
def inbox_threads():
    """HTMX partial, polled every few seconds by the inbox page."""
    threads = Message.query.filter_by(status="sent").order_by(Message.created_at.desc()).all()
    contacts = {c.id: c for c in Contact.query.all()}
    return render_template("fund/_threads.html", threads=threads, contacts=contacts)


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
    return render_template("fund/settings.html", settings={s.key: s.value for s in Setting.query.all()})
