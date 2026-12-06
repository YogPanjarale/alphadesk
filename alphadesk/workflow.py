"""The buyer workflow as one LangGraph graph (WP 7A).

    Scout -> Appraiser -> Portfolio manager -> Rule engine -> Closer -> You (trust level) ... Reader <-> Closer

One compiled graph, five ways in (the `mode` in the state picks the first node):

    "scan"       scout -> appraiser -> portfolio_manager                 (Scan now, `flask scan`, 07:00 job)
                 The Portfolio manager's picks are pursued (trust level >= 2) by running "pursue" for each.
    "pursue"     appraiser -> portfolio_manager -> rule_engine -> closer -> human     (the Pursue button)
                 or closer -> human when the deal already exists (re-drafting a rejected opening, R27).
    "negotiate"  reader -> [risk_agent if anything was read] -> closer -> human   ("Read new replies")
                 After the opening goes out, the seller's replies come back through this loop
                 (Closer <-> Reader). The scheduler's negotiation job runs the same steps for every open deal.
    "markets"    market_data -> market_watcher -> simulator -> [market_analyst if a trade closed]   (WP 7C)
                 (Check markets now, `flask watch-markets`, the daily market job): fresh prices and marks ->
                 new suggestions, each opened in the simulator -> open positions checked -> the analyst
                 reviews the playbook as soon as a simulated trade has a result.
    "track"      simulator -> [market_analyst if a trade closed]   (the simulator job every 10 s, WP 7C)
                 A track run that closed nothing is a heartbeat and is not logged.

The nodes do no work of their own: each one calls the agent or component it is named after, through
`pipeline.py` (node_scout, node_appraiser, ...), so the behaviour is exactly the one the earlier packages
built and tested. What LangGraph adds is the definition: one place that says which step follows which, which
7D can draw (`definition()`), and a record of the path each run took (logged as agent "workflow").

Node ids are the ids of `workflow_graph.NODES` (WP 4G), so the Workflow page can light them up:
scout, appraiser, portfolio_manager, rule_engine, closer, human, reader, risk_agent, and for the markets
(7C) market_data, market_watcher, simulator, market_analyst. Two honest notes:
  - rules.check("pursue_deal") is called inside portfolio_manager.plan (WP 5D); the rule_engine node then acts
    on that verdict (save the deal, or stop when the rule engine blocked it).
  - In "negotiate" the Closer's step already passes the rule engine and the trust level inside
    pipeline.negotiate_step (WP 6A); the human node only records whether the message went out or waits.

    run(mode, **state)  -> dict     the final state (lead, deal, message, note, path, ...)
    definition()        -> dict     {"nodes": [...], "edges": [[source, target, conditional], ...]}
    last_path(lead_id=None, deal_id=None, after_event_id=0) -> list[str]   nodes of the latest run for a lead/deal
    describe(path)      -> str      "Appraiser → Portfolio manager → …" with the Workflow page's labels
"""
from __future__ import annotations

import operator
import threading
from typing import Annotated, Any, TypedDict

from .models import db, log

AGENT = "workflow"
MODES = ("scan", "pursue", "negotiate", "markets", "track")
NODES = ("scout", "appraiser", "portfolio_manager", "rule_engine", "closer", "human", "reader", "risk_agent",
         "market_data", "market_watcher", "simulator", "market_analyst")

_lock = threading.Lock()
_graph = None


class State(TypedDict, total=False):
    mode: str  # scan | pursue | negotiate
    asset_types: list[str] | None  # scan
    new_leads: list  # scan: Lead objects, best first
    deals: list  # scan: deals the Portfolio manager auto-pursued
    lead: Any  # pursue
    valuation: Any
    plan: Any  # portfolio_manager.Plan
    deal: Any  # pursue / negotiate
    message: Any  # the message the Closer drafted or sent, if any
    note: str  # one line for the person who clicked
    read: int  # negotiate: seller messages the Reader read
    rules: list  # negotiate: rules the Risk agent wrote
    ingest: bool  # markets: fetch prices and news first
    suggestions: list  # markets: new Suggestion objects
    closed: list  # markets / track: simulated positions closed in this run
    changes: list  # markets / track: new playbook versions the Market analyst saved
    path: Annotated[list[str], operator.add]  # the nodes this run went through, in order


# ---------- routing (no side effects) ----------

def _start(state: State) -> str:
    mode = state.get("mode")
    if mode == "scan":
        return "scout"
    if mode == "negotiate":
        return "reader"
    if mode == "pursue":
        return "closer" if state.get("deal") is not None else "appraiser"
    if mode == "markets":
        return "market_data"
    if mode == "track":
        return "simulator"
    raise ValueError(f"unknown workflow mode {mode!r}; use one of {MODES}")


def _after_portfolio_manager(state: State) -> str:
    if state.get("mode") != "pursue":
        return "end"
    plan = state.get("plan")
    if plan is not None and plan.deal is None and not str(plan.reason).startswith("blocked by the rule engine"):
        return "end"  # the Portfolio manager passed on its own (screen, prices, policy)
    return "rule_engine"


def _after_rule_engine(state: State) -> str:
    return "closer" if state.get("deal") is not None else "end"


def _after_reader(state: State) -> str:
    return "risk_agent" if state.get("read") else "closer"


def _after_simulator(state: State) -> str:
    return "market_analyst" if state.get("closed") else "end"


# ---------- the graph ----------

def _node(name: str):
    """Wrap pipeline.node_<name> so the run's path records the node. Looked up at call time (tests can patch)."""
    def run(state: State) -> dict:
        from . import pipeline

        update = getattr(pipeline, f"node_{name}")(state) or {}
        return {**update, "path": [name]}

    run.__name__ = f"node_{name}"
    return run


def build():
    """Build and compile the graph (imports LangGraph, about 2 s the first time)."""
    from langgraph.graph import END, START, StateGraph

    g = StateGraph(State)
    for name in NODES:
        g.add_node(name, _node(name))
    g.add_conditional_edges(START, _start, {"scout": "scout", "appraiser": "appraiser", "closer": "closer",
                                            "reader": "reader", "market_data": "market_data",
                                            "simulator": "simulator"})
    g.add_edge("scout", "appraiser")
    g.add_edge("appraiser", "portfolio_manager")
    g.add_conditional_edges("portfolio_manager", _after_portfolio_manager, {"rule_engine": "rule_engine", "end": END})
    g.add_conditional_edges("rule_engine", _after_rule_engine, {"closer": "closer", "end": END})
    g.add_edge("closer", "human")
    g.add_edge("human", END)
    g.add_conditional_edges("reader", _after_reader, {"risk_agent": "risk_agent", "closer": "closer"})
    g.add_edge("risk_agent", "closer")
    g.add_edge("market_data", "market_watcher")  # WP 7C: the markets flow
    g.add_edge("market_watcher", "simulator")
    g.add_conditional_edges("simulator", _after_simulator, {"market_analyst": "market_analyst", "end": END})
    g.add_edge("market_analyst", END)
    return g.compile()


def graph():
    """The compiled graph, built once per process."""
    global _graph
    if _graph is None:
        with _lock:
            if _graph is None:
                _graph = build()
    return _graph


def definition() -> dict:
    """Nodes and edges as LangGraph sees them, for the Workflow page (7D). __start__ / __end__ included."""
    drawn = graph().get_graph()
    return {"nodes": [n for n in drawn.nodes],
            "edges": [[e.source, e.target, bool(e.conditional)] for e in drawn.edges]}


def run(mode: str, **state) -> dict:
    """Run the graph once and return its final state. Logs the path the run took under agent "workflow".
    Raises what a node raises (the nodes keep the earlier packages' own error handling)."""
    if mode not in MODES:
        raise ValueError(f"unknown workflow mode {mode!r}; use one of {MODES}")
    final = graph().invoke({"mode": mode, "path": [], **state})
    path = final.get("path") or []
    if mode == "track" and not final.get("closed"):
        db.session.commit()
        return final  # a heartbeat: nothing closed, nothing to log
    deal, lead = final.get("deal"), final.get("lead")
    log(AGENT, f"{mode.capitalize()}: " + " → ".join(path) + (f" ({final['note']})" if final.get("note") else ""),
        deal_id=getattr(deal, "id", None), mode=mode, path=path, lead_id=getattr(lead, "id", None),
        message_id=getattr(final.get("message"), "id", None),
        **({"suggestion_ids": [s.id for s in final.get("suggestions") or []],
            "closed_ids": [s.id for s in final.get("closed") or []],
            "criterion_ids": [c.id for c in final.get("changes") or []]} if mode in ("markets", "track") else {}))
    db.session.commit()
    return final


def last_path(lead_id: int | None = None, deal_id: int | None = None, after_event_id: int = 0) -> list[str]:
    """The path of the latest workflow run for this lead or deal (from the "workflow" log), or []. Only runs
    logged after `after_event_id` count, so a click that ran no graph shows no stale path."""
    from .models import Event

    q = Event.query.filter_by(agent=AGENT).filter(Event.id > after_event_id)
    if deal_id is not None:
        q = q.filter_by(deal_id=deal_id)
    for e in q.order_by(Event.id.desc()).limit(200):
        data = e.data or {}
        if lead_id is None or data.get("lead_id") == lead_id:
            return list(data.get("path") or [])
    return []


def describe(path: list[str]) -> str:
    """Node ids -> the labels the Workflow page uses (WP 4G), joined with arrows."""
    from .workflow_graph import NODE_BY_ID

    return " → ".join(NODE_BY_ID[n].label if n in NODE_BY_ID else n for n in path)
