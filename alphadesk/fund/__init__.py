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

    lead = db.session.get(Lead, lead_id) or abort(404)
    return render_template("fund/lead.html", lead=lead, valuation=latest_valuation(lead_id))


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
    return render_template("fund/markets.html",
                           suggestions=Suggestion.query.order_by(Suggestion.created_at.desc()).all(),
                           playbook=Criterion.query.filter_by(active=True).all())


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
