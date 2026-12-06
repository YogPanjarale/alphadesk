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


# ---------- Dashboard v2 (WP 7F): the story of the day ----------
# Read-only, like the rest of this file. The fund side only: nothing here reads the Seller Sim's secret
# prices (deals_view.board() and timeline() already keep to that).

INBOX_PREVIEW = 5
QUICK_APPROVALS = 4
DEAL_TIMELINES = 5
CHANGES = 3
OUTCOME_WORDS = {"agreed": "agreed", "walked_away": "walked away", "blocked": "blocked"}


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _short(text: str, limit: int) -> str:
    """Cut at a whole word, with an ellipsis."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",.;:-") + "…"


def _rule_title(reason: str | None) -> str:
    """The short name the Risk agent gives a rule: its reason up to the first colon or full stop."""
    head = (reason or "").split(":")[0].split(".")[0]
    return _short(head, 60)


def inbox_preview(limit: int = INBOX_PREVIEW) -> dict:
    """The latest seller threads, unread first (then newest), as the Inbox page shows them."""
    from .fund import _inbox_rows

    rows = _inbox_rows()  # newest first
    rows.sort(key=lambda r: r["unread"] > 0, reverse=True)  # stable: unread first, each part still newest first
    return {"rows": rows[:limit], "threads": len(rows), "unread": sum(r["unread"] for r in rows),
            "more": max(len(rows) - limit, 0)}


def quick_approvals(limit: int = QUICK_APPROVALS) -> dict:
    """Messages waiting for a person (oldest first, as on the Approvals page) and looser rules waiting."""
    from . import trust

    items = trust.queue()
    rules = Rule.query.filter_by(status="pending_approval").order_by(Rule.created_at, Rule.id).all()
    return {"items": items[:limit], "more": max(len(items) - limit, 0), "total": len(items),
            "rules": rules[:limit], "rules_more": max(len(rules) - limit, 0)}


def markets_pnl() -> dict:
    """The simulator in a few numbers: today's P&L, open trades with their P&L, the latest results."""
    from . import simulator

    sim = simulator.summary()
    closed = sorted(sim["closed"], key=lambda r: r["s"].id, reverse=True)
    return {"day_pnl": sim["day_pnl"], "total_pnl": sim["total_pnl"], "realised": sim["realised"],
            "unrealised": sim["unrealised"], "equity": sim["equity"], "starting_cash": sim["starting_cash"],
            "open": sim["open"], "closed": closed[:3], "closed_count": len(closed), "wins": sim["wins"],
            "losses": sim["losses"], "win_rate": sim["win_rate"], "blocked": len(sim["blocked"]),
            "loss_stop_hit": sim["loss_stop_hit"], "loss_limit": sim["loss_limit"]}


def deal_timelines(limit: int = DEAL_TIMELINES) -> list[dict]:
    """The deals with the latest activity, each with its stage steps (found → … → agreed / walked / blocked)."""
    from .deals_view import board, timeline

    cards = [c for col in board()["columns"] for c in col["cards"]]
    cards.sort(key=lambda c: (c["last_activity"] is not None, c["last_activity"] or 0, c["deal"].id), reverse=True)
    return [{**c, "steps": timeline(c["deal"])} for c in cards[:limit]]


def recent_changes(limit: int = CHANGES) -> dict:
    """The newest rules the Risk agent wrote and the newest playbook changes of the Market analyst."""
    from .agents import market_analyst

    rules = (Rule.query.filter_by(author="risk_agent").order_by(Rule.created_at.desc(), Rule.id.desc())
             .limit(limit).all())
    return {"rules": rules, "playbook": market_analyst.change_log(limit)}


def _final_today(today: datetime) -> dict[str, list[Deal]]:
    """Deals that reached agreed / walked away / blocked today: a logged stage change today, or (for a
    stage set without an event) a deal opened today that is already final."""
    ids = {}
    for e in Event.query.filter(Event.ts >= today, Event.deal_id.isnot(None)).all():
        stage = (e.data or {}).get("stage")
        if stage in OUTCOME_WORDS and "old_stage" in (e.data or {}):
            ids[e.deal_id] = stage
    for d in Deal.query.filter(Deal.created_at >= today, Deal.stage.in_(tuple(OUTCOME_WORDS))):
        ids.setdefault(d.id, d.stage)
    out = {stage: [] for stage in OUTCOME_WORDS}
    for deal_id, stage in ids.items():
        deal = db.session.get(Deal, deal_id)
        if deal is not None and deal.stage == stage:  # still in that stage now
            out[stage].append(deal)
    return out


def story(now: datetime | None = None) -> list[dict]:
    """Today in a few short lines, each with an icon and the page that shows it: what was found, which deals
    ended and how, what was caught, which rules changed, what the markets did. All counts are Python."""
    from .market_data import NewsItem
    from .money import fmt

    today = start_of_today_utc()
    lines = []

    found = Lead.query.filter(Lead.first_seen >= today)
    n_found, n_urgent = found.count(), found.filter_by(urgent=True).count()
    if n_found:
        lines.append({"icon": "🔎", "href": url_for("fund.brief"),
                      "text": f"Scout found {_plural(n_found, 'lead')}" + (f", {n_urgent} 🔥 urgent" if n_urgent else "")})

    opened = Deal.query.filter(Deal.created_at >= today).count()
    finals = _final_today(today)
    if opened or any(finals.values()):
        parts = [f"{_plural(opened, 'deal')} opened"] if opened else []
        for d in finals["agreed"]:
            lead = db.session.get(Lead, d.lead_id)
            price = fmt(d.agreed_price, lead.currency if lead else "USD") if d.agreed_price is not None else "?"
            parts.append(f"✅ {_short(lead.title, 40) if lead else f'deal #{d.id}'} agreed at {price}")
        if finals["walked_away"]:
            parts.append(f"🚶 {_plural(len(finals['walked_away']), 'walk-away', 'walk-aways')}")
        if finals["blocked"]:
            parts.append(f"⛔ {_plural(len(finals['blocked']), 'deal')} blocked")
        lines.append({"icon": "🤝", "href": url_for("fund.deals"), "text": " · ".join(parts)})

    flagged_msgs = _count_truthy(f for (f,) in Message.query.filter(Message.direction == "in",
                                                                    Message.created_at >= today)
                                 .with_entities(Message.guard_flags))
    flagged_news = _count_truthy(f for (f,) in NewsItem.query.filter(NewsItem.fetched_at >= today)
                                 .with_entities(NewsItem.guard_flags))
    flagged_leads = _count_truthy((a or {}).get("guard_flags") for (a,) in
                                  found.with_entities(Lead.attributes))
    caught = []
    if flagged_msgs:
        caught.append(f"{_plural(flagged_msgs, 'seller message')}")
    if flagged_leads:
        caught.append(f"{_plural(flagged_leads, 'listing')}")
    if flagged_news:
        caught.append(f"{_plural(flagged_news, 'headline')}")
    if caught:
        lines.append({"icon": "⚠", "href": url_for("fund.dashboard", agent=FILTER_WARNINGS) + "#activity",
                      "text": "Guard flagged " + ", ".join(caught) + " (never acted on)"})

    new_rules = Rule.query.filter(Rule.author == "risk_agent", Rule.created_at >= today).all()
    if new_rules:
        waiting = sum(1 for r in new_rules if r.status == "pending_approval")
        newest = _rule_title(new_rules[-1].reason)
        lines.append({"icon": "🛡️", "href": url_for("fund.rulebook"),
                      "text": f"Risk agent wrote {_plural(len(new_rules), 'rule')}"
                              + (f" ({waiting} waiting for you)" if waiting else "")
                              + (f", newest: “{newest}”" if newest else "")})

    suggestions = Suggestion.query.filter(Suggestion.created_at >= today).count()
    changes = [e for e in Event.query.filter(Event.agent == "market_analyst", Event.ts >= today)
               if (e.data or {}).get("kind") == "change"]
    if suggestions or changes:
        m = markets_pnl()
        parts = [f"{_plural(suggestions, 'market idea')}"] if suggestions else []
        if m["closed_count"]:
            parts.append(f"{m['closed_count']} closed ({m['wins']} won, {m['losses']} lost)")
        if m["open"]:
            parts.append(f"{len(m['open'])} open")
        parts.append(f"today's simulated P&L {m['day_pnl']:+,.2f} USD")
        if changes:
            parts.append(f"playbook changed {_plural(len(changes), 'time')}")
        lines.append({"icon": "📈", "href": url_for("fund.markets"), "text": " · ".join(parts)})
    return lines
