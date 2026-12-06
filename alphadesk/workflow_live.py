"""The live Workflow view (WP 7D): what the graph should show right now, and replays of one deal or suggestion.

    state(since=0, now=None) -> dict     polled by the Workflow page and the dashboard every 1.5 s
    replay(deal_id=None, suggestion_id=None) -> dict    "follow one deal": the steps in order, with edges
    replay_choices() -> dict             the deals and suggestions the page offers to replay

Everything is read from the event log (`models.log`) and mapped to the 4G node ids with
`workflow_graph.node_for_agent`. Node and edge ids are those of /workflow/graph.json, so the page only sets
classes on elements it already has. Nothing here writes to the database.

state():
  "events"   new events since `since` (oldest first, at most MAX_NEW), each with its node, the edge it most
             likely came along (the latest earlier event whose node has an edge to this node, LINK_S seconds
             back at most, same deal if both have one) and whether it is a caught attack. The page plays them
             one by one, so a run lights up step by step even when its events arrive in one poll.
             The first poll (since=0) gets no events, only `last_event_id`: the page starts from "now".
  "nodes"    node id -> {"state": "working" | "active" | "alert" | "idle", "count", "last"}:
             working = an event in the last WORKING_S s; alert = it caught something in the last ALERT_S s;
             active = an event in the last RECENT_S s.
  "attacks"  edge id -> {"label", "event_id"}: the red edges, for caught attacks in the last ALERT_S s.
             A seller message caught by the guard or the Reader: channel -> guard -> reader. A listing:
             plug-ins -> guard -> scout. A headline: market feeds -> guard -> market watcher. A rule engine
             block: rulebook -> rule engine.
  "rules"    the rules the Risk agent wrote (newest MAX_RULES): drawn as new nodes under the rulebook with a
             link from the Risk agent ("new link when a rule is written"); "new" for NEW_RULE_S s.
  "runs"     the latest LangGraph runs (WP 7A/7C) with their paths.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import workflow_graph as wg
from .models import Event, Rule, db

WORKING_S = 5
RECENT_S = 60
ALERT_S = 300
NEW_RULE_S = 600
LINK_S = 30
LOOKBACK = 15  # earlier events searched for the edge an event came along
MAX_NEW = 60
MAX_RULES = 4
EDGE_IDS = {e.id for e in wg.EDGES}

# Attack edges per catching node. The guard is shared, so its edges depend on who used it (the next event).
ATTACK_PATHS = {
    "reader": ("channel->guard", "guard->reader"),
    "closer": ("channel->guard", "guard->reader"),
    "scout": ("plugins->guard", "guard->scout"),
    "market_watcher": ("market_data->guard", "guard->market_watcher"),
    "rule_engine": ("rulebook->rule_engine",),
}
GUARD_DEFAULT = ("guard->risk_agent",)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # stored timestamps are naive UTC


def _naive(ts: datetime | None) -> datetime | None:
    if ts is None:
        return None
    return ts.astimezone(timezone.utc).replace(tzinfo=None) if ts.tzinfo else ts


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(tzinfo=timezone.utc).isoformat() if ts is not None else None


def node_of(event: Event) -> str | None:
    """The 4G node an event belongs to; None for meta events (LangGraph runs, demo resets, indexing)."""
    if event.agent in wg.META_AGENTS:
        return None
    return wg.node_for_agent(event.agent)


def is_attack(event: Event) -> bool:
    """A caught attack or scam: the guard flagged text, the Reader saw flags, the rule engine blocked, or a
    listing was blocked. Seller Sim events never count (they describe the attack, they don't catch it)."""
    from .dashboard import warning_kind

    node = node_of(event)
    if node in (None, "personas", "seller_human"):
        return False
    data = event.data or {}
    if node == "rule_engine":
        return data.get("verdict") == "block"
    if node in ("guard", "reader", "scout", "market_watcher"):
        return warning_kind(event) == "security"
    return False


def _link(events: list[Event], i: int) -> str | None:
    """The edge event i most likely came along: from the latest earlier event (LINK_S s, LOOKBACK events back)
    whose node has an edge to this event's node. Events of another deal don't count."""
    e = events[i]
    node = node_of(e)
    if node is None:
        return None
    for j in range(i - 1, max(i - 1 - LOOKBACK, -1), -1):
        prev = events[j]
        if e.ts and prev.ts and (e.ts - prev.ts).total_seconds() > LINK_S:
            break
        prev_node = node_of(prev)
        if prev_node is None or prev_node == node:
            continue
        if e.deal_id and prev.deal_id and e.deal_id != prev.deal_id:
            continue
        if f"{prev_node}->{node}" in EDGE_IDS:
            return f"{prev_node}->{node}"
    return None


def _attack_edges(events: list[Event], i: int) -> tuple[str, ...]:
    e = events[i]
    node = node_of(e)
    if node != "guard":
        return ATTACK_PATHS.get(node, ())
    for j in list(range(i + 1, min(i + 4, len(events)))) + list(range(i - 1, max(i - 4, -1), -1)):
        other = node_of(events[j])
        if other in ATTACK_PATHS and other != "rule_engine":
            return ATTACK_PATHS[other]
    return GUARD_DEFAULT


def _event_row(events: list[Event], i: int) -> dict:
    e = events[i]
    attack = is_attack(e)
    return {"id": e.id, "ts": _iso(e.ts), "agent": e.agent, "node": node_of(e), "message": e.message[:200],
            "deal_id": e.deal_id, "edge": _link(events, i), "attack": attack,
            "attack_edges": list(_attack_edges(events, i)) if attack else []}


def _rules(now: datetime) -> list[dict]:
    rows = Rule.query.filter(Rule.author == "risk_agent").order_by(Rule.id.desc()).limit(MAX_RULES).all()
    out = []
    for r in reversed(rows):
        reason = (r.reason or "").split(":")[0].split(".")[0].strip()
        created = _naive(r.created_at)
        out.append({"id": r.id, "node": f"rule_{r.id}", "label": f"📜 Rule #{r.id}\n{reason[:28]}",
                    "status": r.status, "action": r.action,
                    "new": bool(created and (now - created).total_seconds() <= NEW_RULE_S)})
    return out


def state(since: int = 0, now: datetime | None = None) -> dict:
    now = _naive(now) or _utcnow()
    last_id = db.session.query(db.func.max(Event.id)).scalar() or 0

    window = Event.query.filter(Event.ts >= now - timedelta(seconds=ALERT_S)).order_by(Event.id).all()
    counts = wg.event_counts()
    counts.pop("_unmapped", None)
    nodes = {}
    for node in wg.NODES:
        nodes[node.id] = {"state": "idle", "count": counts.get(node.id, 0), "last": None}
    attacks = {}
    for i, e in enumerate(window):
        node = node_of(e)
        if node is None or node not in nodes:
            continue
        age = (now - e.ts).total_seconds() if e.ts else ALERT_S + 1
        n = nodes[node]
        n["last"] = e.message[:140]
        if is_attack(e):
            n["state"] = "alert"
            for edge in _attack_edges(window, i):
                attacks[edge] = {"label": "⚠ attack caught", "event_id": e.id, "message": e.message[:140]}
        if age <= WORKING_S:
            n["state"] = "working"
        elif age <= RECENT_S and n["state"] == "idle":
            n["state"] = "active"

    events = []
    if since and since < last_id:
        context = Event.query.filter(Event.id <= since).order_by(Event.id.desc()).limit(LOOKBACK).all()[::-1]
        new = Event.query.filter(Event.id > since).order_by(Event.id.desc()).limit(MAX_NEW).all()[::-1]
        rows = context + new
        events = [_event_row(rows, i) for i in range(len(context), len(rows))]

    runs = Event.query.filter_by(agent="workflow").order_by(Event.id.desc()).limit(5).all()
    return {"now": _iso(now), "last_event_id": last_id, "events": events, "nodes": nodes, "attacks": attacks,
            "rules": _rules(now),
            "runs": [{"id": r.id, "ts": _iso(r.ts), "mode": (r.data or {}).get("mode"),
                      "path": (r.data or {}).get("path") or [], "deal_id": r.deal_id} for r in runs]}


# ---------- replay: follow one deal (or one suggestion) ----------

def _deal_events(deal) -> list[Event]:
    """Everything logged about one deal, oldest first: its own events, its lead's (the scan, the valuation, the
    Portfolio manager), its messages', the guard checks just before its Reader steps, and the Risk agent's
    review right after them."""
    from .models import Message

    message_ids = {m.id for m in Message.query.filter_by(deal_id=deal.id)}
    rows = Event.query.order_by(Event.id).all()
    picked = set()
    for i, e in enumerate(rows):
        data = e.data or {}
        if node_of(e) is None:
            continue
        mine = (e.deal_id == deal.id or data.get("lead_id") == deal.lead_id
                or (data.get("message_id") is not None and data.get("message_id") in message_ids))
        if e.deal_id and e.deal_id != deal.id:
            mine = False
        if not mine:
            continue
        picked.add(i)
        if node_of(e) == "reader":
            for j in range(i - 1, max(i - 4, -1), -1):  # the guard check of this reply
                # since 8D–E the guard logs the deal; older logs have none, so they're still matched by position
                if node_of(rows[j]) == "guard" and rows[j].deal_id in (None, deal.id):
                    picked.add(j)
                    break
            for j in range(i + 1, min(i + 8, len(rows))):  # the Risk agent's review of it
                if node_of(rows[j]) in ("risk_agent",) and not rows[j].deal_id:
                    picked.add(j)
    return [rows[i] for i in sorted(picked)]


def _edge_from(previous: list[str], node: str) -> str | None:
    """The edge into `node` from the latest of the previous steps' nodes that has one (5 steps back at most)."""
    for prev in reversed(previous[-5:]):
        if prev != node and f"{prev}->{node}" in EDGE_IDS:
            return f"{prev}->{node}"
    return None


def _steps(events: list[Event]) -> list[dict]:
    steps, seen = [], []
    for i, e in enumerate(events):
        node = node_of(e)
        edge = None if seen and seen[-1] == node else _edge_from(seen, node)
        attack = is_attack(e)
        steps.append({"n": len(steps) + 1, "event_id": e.id, "ts": _iso(e.ts), "node": node, "edge": edge,
                      "label": wg.NODE_BY_ID[node].label, "message": e.message[:220], "attack": attack,
                      "attack_edges": list(_attack_edges(events, i)) if attack else []})
        seen.append(node)
    return steps


def replay(deal_id: int | None = None, suggestion_id: int | None = None) -> dict | None:
    """The steps of one deal or one suggestion in order, for the page to play back. None if not found."""
    from .models import Deal, Lead, Suggestion

    if deal_id is not None:
        deal = db.session.get(Deal, deal_id)
        if deal is None:
            return None
        lead = db.session.get(Lead, deal.lead_id)
        title = f"Deal #{deal.id}: {lead.title[:60] if lead else 'lead'} ({deal.stage})"
        return {"kind": "deal", "id": deal.id, "title": title, "steps": _steps(_deal_events(deal))}
    if suggestion_id is not None:
        from .markets_view import trail

        s = db.session.get(Suggestion, suggestion_id)
        if s is None:
            return None
        t = trail(s)
        steps, seen = [], []
        for st in t["steps"]:
            if st["state"] == "waiting":
                continue
            node = st["node"]
            edge = None if seen and seen[-1] == node else _edge_from(seen, node)
            steps.append({"n": len(steps) + 1, "event_id": None, "ts": _iso(_naive(st.get("at"))), "node": node,
                          "edge": edge, "label": wg.NODE_BY_ID[node].label,
                          "message": f"{st['title']}. {st['detail']}"[:220], "attack": st["state"] == "blocked",
                          "attack_edges": []})
            seen.append(node)
        return {"kind": "suggestion", "id": s.id, "title": f"Suggestion #{s.id}: {s.side.upper()} {s.asset}",
                "steps": steps}
    return None


def replay_choices(limit: int = 15) -> dict:
    from .models import Deal, Lead, Suggestion

    deals = []
    for d in Deal.query.order_by(Deal.id.desc()).limit(limit):
        lead = db.session.get(Lead, d.lead_id)
        deals.append({"id": d.id, "label": f"Deal #{d.id} · {(lead.title if lead else 'lead')[:50]} · {d.stage}"})
    suggestions = [{"id": s.id, "label": f"Suggestion #{s.id} · {s.side.upper()} {s.asset} · {s.sim_status}"}
                   for s in Suggestion.query.order_by(Suggestion.id.desc()).limit(limit)]
    return {"deals": deals, "suggestions": suggestions}
