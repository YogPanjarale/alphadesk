"""One suggestion followed through the markets flow (WP 7C), for the "Follow" page and the live graph (7D).

    trail(suggestion, now=None) -> dict
        {"suggestion", "criterion", "steps": [step, ...], "outcome": str, "state": str, "done": bool}

Each step is one node of the workflow (ids of workflow_graph.NODES, so 7D can light them up):
    {"node", "icon", "title", "detail", "at" (datetime or None), "state", "citations" (headlines only)}
state: "done" | "active" (happening now) | "waiting" (not reached yet) | "blocked" (the flow stopped here).

The steps, in order:
    market_data     the headlines and the price the suggestion cites (with the guard's flags)
    market_watcher  the playbook rule (asset, trigger, version) that fired, and the suggestion it made
    rule_engine     the rule engine's verdict on the simulated trade (it logs only blocks and "needs a person")
    simulator       the position opened (entry, stake), or why it wasn't
    human           your Take / Skip (a label: every suggestion is simulated either way)
    simulator       the result: open (mark, P&L, sim days left) or closed (target hit / stopped / expired)
    market_analyst  the review after the close: the playbook change this trade caused, or "no change"
Everything comes from the stored rows and the event log; nothing is recomputed except an open position's mark.
"""
from datetime import timezone

from .models import Criterion, Event, Suggestion, db

FINISHED = ("target_hit", "stopped", "expired")


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _events_for(suggestion_id: int) -> list[Event]:
    """Every logged event about this suggestion (the event log keeps the id in its data), oldest first."""
    rows = Event.query.filter(Event.agent.in_(("market_watcher", "simulator", "rule_engine", "human"))) \
        .order_by(Event.id).all()
    return [e for e in rows if (e.data or {}).get("suggestion_id") == suggestion_id]


def _headlines(s: Suggestion) -> tuple[list[dict], list[dict]]:
    """The cited headlines (with guard flags from the stored NewsItem) and the cited price points."""
    from .market_data import NewsItem

    news, prices = [], []
    for c in s.citations or []:
        ref = str(c.get("citation") or "")
        if ref.startswith("price:"):
            prices.append(c)
            continue
        flags = []
        if ref.startswith("news:") and ref[5:].isdigit():
            item = db.session.get(NewsItem, int(ref[5:]))
            flags = list(item.guard_flags or []) if item is not None else []
        news.append({**c, "flags": flags})
    return news, prices


def _criterion_name(c: Criterion | None) -> str:
    if c is None:
        return "a playbook rule"
    return f"{c.asset} {c.trigger.replace('_', ' ')} rule v{c.version or 1}"


def _analyst_after(close_event_id: int, criterion_id: int | None) -> tuple[Event | None, Event | None]:
    """The first playbook change to this rule after the close, and the first review after the close."""
    change = None
    for e in Event.query.filter(Event.agent == "market_analyst", Event.id > close_event_id).order_by(Event.id):
        data = e.data or {}
        if data.get("kind") == "change" and change is None and data.get("criterion_id") == criterion_id:
            change = e  # a review logs its changes first, then "review done"
        if data.get("kind") == "review":
            return change, e
    return change, None


def trail(s: Suggestion, now=None) -> dict:
    from . import simulator

    events = _events_for(s.id)
    made = next((e for e in events if e.agent == "market_watcher"), None)
    opened = next((e for e in events if e.agent == "simulator" and (e.data or {}).get("kind") == "open"), None)
    refused = next((e for e in events if e.agent == "simulator" and (e.data or {}).get("kind") == "blocked"), None)
    closed = next((e for e in events if e.agent == "simulator" and (e.data or {}).get("kind") == "close"), None)
    verdicts = [e for e in events if e.agent == "rule_engine"]
    pick = next((e for e in reversed(events) if e.agent == "human"), None)
    criterion = db.session.get(Criterion, s.criterion_id) if s.criterion_id else None
    news, prices = _headlines(s)
    steps = []

    flagged = [n for n in news if n["flags"]]
    steps.append({
        "node": "market_data", "icon": "📰", "title": "News and prices",
        "detail": (f"{len(news)} headline{'' if len(news) == 1 else 's'} and {len(prices)} price point"
                   f"{'' if len(prices) == 1 else 's'} cited" + (f"; {len(flagged)} flagged by the guard"
                                                                 if flagged else "; every headline passed the guard")),
        "at": None, "state": "done", "citations": news, "prices": prices})

    steps.append({
        "node": "market_watcher", "icon": "📈", "title": f"Suggestion: {s.side.upper()} {s.asset}",
        "detail": (f"The {_criterion_name(criterion)} fired. Entry {s.entry:,}, target "
                   f"{s.target if s.target is None else format(s.target, ',')}, stop "
                   f"{s.stop if s.stop is None else format(s.stop, ',')}, {(s.confidence or 0):.0%} confidence."),
        "at": made.ts if made else s.created_at, "state": "done"})

    if verdicts:
        v = verdicts[-1]
        blocked = (v.data or {}).get("verdict") == "block"
        steps.append({"node": "rule_engine", "icon": "⚖️", "title": "Rule engine: " + ("blocked" if blocked
                      else "asked for a person (simulated trades open anyway)"),
                      "detail": "; ".join((v.data or {}).get("reasons") or []) or v.message, "at": v.ts,
                      "state": "blocked" if blocked else "done"})
    else:
        steps.append({"node": "rule_engine", "icon": "⚖️", "title": "Rule engine: allowed",
                      "detail": "No rule in the rulebook objected to this simulated trade.",
                      "at": None, "state": "done"})

    if s.sim_status == "blocked":
        steps.append({"node": "simulator", "icon": "⛔", "title": "Not opened in the simulator",
                      "detail": refused.message if refused else "The simulator refused it.",
                      "at": refused.ts if refused else None, "state": "blocked"})
    elif opened is not None:
        d = opened.data or {}
        steps.append({"node": "simulator", "icon": "🧪", "title": "Opened in the simulator",
                      "detail": (f"{d.get('quantity', 0):,.4f} units at {d.get('entry'):,} "
                                 f"({d.get('stake', 0):,.2f} USD of simulated cash), "
                                 f"{d.get('expiry_days', 0):g} days to run."),
                      "at": opened.ts, "state": "done"})
    else:
        steps.append({"node": "simulator", "icon": "🧪", "title": "Waiting for the simulator", "detail": "",
                      "at": None, "state": "active"})

    pick_word = {"take": "✓ You took it", "skip": "✗ You skipped it"}.get(
        s.user_pick, "No pick (tracked anyway)" if s.sim_status in FINISHED else "No pick yet")
    steps.append({"node": "human", "icon": "🧑", "title": pick_word,
                  "detail": "Take / Skip is a label: the simulator tracks every suggestion, so the playbook is "
                            "judged on all of them.", "at": pick.ts if pick else None,
                  "state": "done" if s.user_pick or s.sim_status in FINISHED + ("blocked",) else "waiting"})

    outcome, state, done = "", s.sim_status or "open", False
    if s.sim_status == "blocked":
        outcome, done = "⛔ Not opened, so there is no result", True
    elif s.sim_status in FINISHED and closed is not None:
        d = closed.data or {}
        label = simulator.STATUS_LABELS[s.sim_status]
        outcome = f"{label} at {d.get('exit'):,} ({d.get('at')}), P&L {s.pnl or 0:+,.2f} USD (simulated)"
        steps.append({"node": "simulator", "icon": "🏁", "title": f"Result: {label}", "detail": outcome,
                      "at": closed.ts, "state": "done"})
        change, review = _analyst_after(closed.id, s.criterion_id)
        if change is not None:
            cd = change.data or {}
            steps.append({"node": "market_analyst", "icon": "🧠", "title": "Market analyst changed the rule",
                          "detail": change.message, "at": change.ts, "state": "done",
                          "new_criterion_id": cd.get("new_criterion_id")})
            done = True
        elif review is not None:
            steps.append({"node": "market_analyst", "icon": "🧠", "title": "Market analyst reviewed: no change",
                          "detail": (f"Not enough evidence to change the {_criterion_name(criterion)} yet "
                                     f"(a rule is tightened after a loss, loosened or switched off only after 3 "
                                     f"trades). {review.message}"),
                          "at": review.ts, "state": "done"})
            done = True
        else:
            steps.append({"node": "market_analyst", "icon": "🧠", "title": "Waiting for the Market analyst",
                          "detail": "It reviews right after a close (and every day at 07:30).", "at": None,
                          "state": "active"})
    elif opened is not None:
        position = {**(opened.data or {})}
        now = now or simulator._now()
        st = simulator._evaluate(s, position, now)
        outcome = (f"⏳ Open: {st['mark']:,} ({st['kind']}), P&L {st['pnl']:+,.2f} USD, "
                   f"sim day {st['sim_days']:.1f} of {st['days_total']:g}")
        steps.append({"node": "simulator", "icon": "⏳", "title": "Tracking: open", "detail": outcome,
                      "at": None, "state": "active", "seconds_left": round(st["seconds_left"])})
        steps.append({"node": "market_analyst", "icon": "🧠", "title": "Market analyst", "detail":
                      "Reviews the playbook once the trade has a result.", "at": None, "state": "waiting"})
    return {"suggestion": s, "criterion": criterion, "steps": steps, "outcome": outcome, "state": state,
            "done": done}


def as_json(t: dict) -> dict:
    """trail() for the JSON route (7D's "follow one" replay): plain values only."""
    s = t["suggestion"]
    steps = []
    for st in t["steps"]:
        row = {k: v for k, v in st.items() if k not in ("at",)}
        row["at"] = _aware(st["at"]).isoformat() if st.get("at") else None
        steps.append(row)
    return {"suggestion_id": s.id, "asset": s.asset, "side": s.side, "sim_status": s.sim_status, "pnl": s.pnl,
            "outcome": t["outcome"], "done": t["done"], "path": [st["node"] for st in t["steps"]], "steps": steps}
