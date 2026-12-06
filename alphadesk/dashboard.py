"""Dashboard data (WP 4F): the key numbers row and the activity feed. Read-only views of the database.

The fund blueprint renders them on `/` and as HTMX-polled partials (`/dashboard/kpis`, `/dashboard/feed`).
7F (Dashboard v2) can add KPIs in `kpis()` and agent kinds in `AGENTS`.

Event times are stored in UTC without a time zone (SQLite drops it). The dashboard shows them in the
server's local time, and "today" means since local midnight.
"""
from datetime import datetime, time, timezone

from flask import url_for

from .models import Deal, Event, Lead, Message, Rule, Suggestion, Valuation, db

# Event.agent -> (icon, readable name). "plugin:<type>" is handled in agent_info().
AGENTS = {
    "scout": ("🔎", "Scout"),
    "appraiser": ("🧮", "Appraiser"),
    "portfolio_manager": ("💼", "Portfolio manager"),
    "closer": ("🤝", "Closer"),
    "reader": ("📖", "Reader"),
    "risk_agent": ("🛡️", "Risk agent"),
    "market_analyst": ("📊", "Market analyst"),
    "market_watcher": ("📈", "Market watcher"),
    "guard": ("🚨", "Guard"),
    "rules": ("⚖️", "Rule engine"),
    "rule_engine": ("⚖️", "Rule engine"),
    "simulator": ("🎲", "Simulator"),
    "scheduler": ("⏰", "Scheduler"),
    "pipeline": ("🔗", "Pipeline"),
    "channel": ("✉️", "Message channel"),
    "market_data": ("📰", "Market data"),
    "persona": ("🎭", "Seller persona"),
    "human": ("👤", "You"),
    "llm": ("💬", "LLM"),
}
PLUGIN_PREFIX = "plugin:"

# Feed filter values besides a plain agent name.
FILTER_WARNINGS = "warnings"
FILTER_PLUGINS = "plugin"

FEED_LIMIT = 25
ACTIVE_STAGES = ("contacted", "negotiating")

# Best discount KPI: only valuations this sure count. Scams look like the biggest bargains but are valued
# with less confidence (TEAM_NOTES R13).
BEST_DISCOUNT_MIN_CONFIDENCE = 0.8

# Warning badges in the feed (word + icon, never colour alone). Checked in this order.
PROBLEM_WORDS = ("failed", "unusable", "not built yet", "loss stop")
SECURITY_WORDS = ("injection", "scam", "blocked", "upfront_payment", "fake_news")
RULE_WORDS = ("rule",)
# Seller Sim events name their persona ("Omar (scammer) decided: …"): they are not catches, so their words
# don't count. Only the buyer side's flags make a security warning.
NO_WORD_MATCH_AGENTS = ("persona",)
WARNINGS = {
    "security": ("⚠", "Security"),
    "rule": ("📜", "Rule change"),
    "problem": ("⚠", "Problem"),
}


# ---------- times ----------

def local_time(ts: datetime | None) -> datetime | None:
    """A stored UTC time (naive or aware) in the server's local time zone."""
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone()


def start_of_today_utc() -> datetime:
    """Local midnight today, as a naive UTC time (the way SQLite stores our timestamps)."""
    now = datetime.now().astimezone()
    midnight = datetime.combine(now.date(), time(0), tzinfo=now.tzinfo)
    return midnight.astimezone(timezone.utc).replace(tzinfo=None)


# ---------- key numbers ----------

def _count_truthy(values) -> int:
    return sum(1 for v in values if v)


def threats_caught() -> int:
    """Attacks and scams caught: flagged seller messages, listings and headlines, listings the guard dropped
    before they were saved, and deals the rule engine blocked."""
    from .market_data import NewsItem

    messages = _count_truthy(f for (f,) in Message.query.filter_by(direction="in").with_entities(Message.guard_flags))
    leads = _count_truthy((a or {}).get("guard_flags") for (a,) in Lead.query.with_entities(Lead.attributes))
    news = _count_truthy(f for (f,) in NewsItem.query.with_entities(NewsItem.guard_flags))
    dropped = _count_truthy((d or {}).get("flags") for (d,) in
                            Event.query.filter_by(agent="scout").with_entities(Event.data))
    blocked_deals = Deal.query.filter_by(stage="blocked").count()
    return messages + leads + news + dropped + blocked_deals


def best_discount() -> tuple[Valuation, Lead] | None:
    """The biggest confident discount among the latest valuations of leads still in play and not guard-flagged."""
    latest: dict[int, Valuation] = {}
    for v in Valuation.query.order_by(Valuation.created_at, Valuation.id).all():
        latest[v.lead_id] = v
    best = None
    for v in sorted(latest.values(), key=lambda v: v.discount_pct, reverse=True):
        if v.discount_pct <= 0:
            break
        if (v.confidence or 0) < BEST_DISCOUNT_MIN_CONFIDENCE:
            continue
        lead = db.session.get(Lead, v.lead_id)
        if lead is not None and lead.status != "dismissed" and not (lead.attributes or {}).get("guard_flags"):
            best = (v, lead)
            break
    return best


def kpis() -> list[dict]:
    """The key numbers row: label, icon, value, a short hint and the page it links to."""
    new_leads = Lead.query.filter_by(status="new")
    waiting_msgs = Message.query.filter_by(status="pending_approval").count()
    waiting_rules = Rule.query.filter_by(status="pending_approval").count()
    today = start_of_today_utc()
    msgs_today = Message.query.filter(Message.status == "sent", Message.created_at >= today)
    best = best_discount()
    return [
        {"key": "new_leads", "icon": "✨", "label": "New leads", "value": new_leads.count(),
         "hint": "not yet pursued", "href": url_for("fund.brief")},
        {"key": "urgent", "icon": "🔥", "label": "Urgent", "value": new_leads.filter_by(urgent=True).count(),
         "hint": "big discount, fresh listing", "href": url_for("fund.brief")},
        {"key": "active_deals", "icon": "🤝", "label": "Active deals",
         "value": Deal.query.filter(Deal.stage.in_(ACTIVE_STAGES)).count(),
         "hint": "contacted or negotiating", "href": url_for("fund.deals")},
        {"key": "waiting_approval", "icon": "✋", "label": "Waiting approval", "value": waiting_msgs + waiting_rules,
         "hint": f"{waiting_msgs} message{'s' * (waiting_msgs != 1)}, {waiting_rules} rule{'s' * (waiting_rules != 1)}",
         "href": url_for("fund.approvals")},
        {"key": "threats", "icon": "⚠", "label": "Threats caught", "value": threats_caught(),
         "hint": "injections, scams, blocks", "href": url_for("fund.dashboard", agent=FILTER_WARNINGS) + "#activity"},
        {"key": "open_trades", "icon": "📈", "label": "Open sim trades",
         "value": Suggestion.query.filter_by(sim_status="open").count(),
         "hint": "simulated, nothing real", "href": url_for("fund.markets")},
        {"key": "messages_today", "icon": "✉️", "label": "Messages today", "value": msgs_today.count(),
         "hint": f"{msgs_today.filter(Message.direction == 'in').count()} from sellers",
         "href": url_for("fund.inbox")},
        {"key": "best_discount", "icon": "🏷️", "label": "Best discount",
         "value": f"{best[0].discount_pct:.0f}%" if best else "—",
         "hint": best[1].title[:40] if best else "no confident valuation yet",
         "href": url_for("fund.lead", lead_id=best[1].id) if best else url_for("fund.brief")},
    ]


# ---------- activity feed ----------

def agent_info(agent: str) -> tuple[str, str]:
    """(icon, readable name) for an Event.agent value."""
    if agent in AGENTS:
        return AGENTS[agent]
    if agent.startswith(PLUGIN_PREFIX):
        return "🧩", f"Plug-in · {agent[len(PLUGIN_PREFIX):]}"
    return "⚙️", agent.replace("_", " ").capitalize()


def warning_kind(event: Event) -> str | None:
    """'security', 'rule', 'problem' or None. From the agent, the message words and the logged data."""
    data = event.data or {}
    text = "" if event.agent in NO_WORD_MATCH_AGENTS else event.message.lower()
    if any(w in text for w in PROBLEM_WORDS) or data.get("error"):
        return "problem"
    flags = data.get("flags") or (data.get("seller_reply") or {}).get("flags") or data.get("guard_flags")
    if flags or event.agent == "guard" or any(w in text for w in SECURITY_WORDS) or event.message.startswith("⚠"):
        return "security"
    if event.agent in ("risk_agent", "market_analyst") or data.get("rule_id") or any(w in text for w in RULE_WORDS):
        return "rule"
    return None


def _link(event: Event, deals: dict[int, Deal]) -> tuple[str, str] | None:
    """(url, label) of the page this event is about, if any."""
    data = event.data or {}
    deal = deals.get(event.deal_id) if event.deal_id else None
    if deal is not None:
        return url_for("fund.lead", lead_id=deal.lead_id), f"deal #{deal.id}"
    if isinstance(data.get("lead_id"), int):
        return url_for("fund.lead", lead_id=data["lead_id"]), f"lead #{data['lead_id']}"
    if data.get("suggestion_id") or data.get("suggestions") or data.get("news_id"):
        return url_for("fund.markets"), "markets"
    if data.get("rule_id"):
        return url_for("fund.rulebook"), "rulebook"
    if data.get("message_id"):
        return url_for("fund.inbox"), "inbox"
    return None


def _filtered(query, agent: str | None):
    if not agent or agent == FILTER_WARNINGS:
        return query
    if agent == FILTER_PLUGINS:
        return query.filter(Event.agent.startswith(PLUGIN_PREFIX))
    return query.filter(Event.agent == agent)


def feed(agent: str | None = None, limit: int = FEED_LIMIT) -> list[dict]:
    """The latest events, newest first, ready for the template. `agent` filters: an agent name, "plugin"
    (all plug-ins) or "warnings" (only events with a warning badge)."""
    query = _filtered(Event.query, agent).order_by(Event.ts.desc(), Event.id.desc())
    events = query.limit(limit * 8 if agent == FILTER_WARNINGS else limit).all()
    rows = []
    for e in events:
        kind = warning_kind(e)
        if agent == FILTER_WARNINGS and kind is None:
            continue
        rows.append({"event": e, "kind": kind})
        if len(rows) >= limit:
            break
    deal_ids = {r["event"].deal_id for r in rows if r["event"].deal_id}
    deals = {d.id: d for d in Deal.query.filter(Deal.id.in_(deal_ids))} if deal_ids else {}
    for r in rows:
        e = r["event"]
        r["icon"], r["name"] = agent_info(e.agent)
        r["time"] = local_time(e.ts)
        r["link"] = _link(e, deals)
        r["warning"] = WARNINGS.get(r["kind"])
    return rows


def feed_filters() -> list[tuple[str, str]]:
    """(value, label) options for the feed's agent filter: all, warnings, then every agent that has logged."""
    agents = sorted({a for (a,) in Event.query.with_entities(Event.agent).distinct()})
    options = [("", "All agents"), (FILTER_WARNINGS, "⚠ Warnings only")]
    if any(a.startswith(PLUGIN_PREFIX) for a in agents):
        options.append((FILTER_PLUGINS, "🧩 All plug-ins"))
    for a in agents:
        icon, name = agent_info(a)
        options.append((a, f"{icon} {name}"))
    return options
