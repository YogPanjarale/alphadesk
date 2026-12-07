"""The workflow graph (WP 4G): every agent, code component, data store, simulated party and human, and how they connect.

This module is the single source of truth for the Workflow page. Node and edge ids are stable, so WP 7D can
build on them (node states, animated edges, deal replay, a red edge when an attack is caught):

    NODES / EDGES                 the definition (plain dataclasses, no database)
    elements(counts=True)         Cytoscape.js elements: {"nodes": [...], "edges": [...]} with preset positions
    node_for_agent("plugin:car")  which node an Event.agent name belongs to ("plugins")
    events_for(node_id, limit)    the latest Event rows logged by that node's agents
    status(node)                  "built" | "partial" | "not_built", read from the stub functions' source

Each node lists the `Event.agent` names it logs under (`models.log(agent, ...)`); a name ending in "*" is a
prefix ("plugin:*" matches "plugin:car"). Names for packages not built yet are the ones they are expected to
use; when a package logs under a new name, add it to its node here.

"Built yet" is not hard-coded: each node names the stub functions that its package fills (`probes`), and a
function whose body still raises NotImplementedError counts as not built. The source is parsed with `ast`,
never imported, so this module never imports seller-side code (AGENTS.md rule 9).

When 7A wires the agents into LangGraph, 7D can check that every LangGraph node id is in NODES (or rename
here once) and keep the positions, kinds and descriptions from this file.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent

# kind -> how it is drawn. Colour is never the only signal: each kind also has its own shape and a word.
KINDS = {
    "agent": {"label": "AI agent", "color": "#2563eb", "shape": "round-rectangle",
              "help": "An LLM-backed agent. It writes text and picks options; code does every number."},
    "code": {"label": "Code component", "color": "#475569", "shape": "cut-rectangle",
             "help": "Plain Python, no LLM decisions: checks, enforces, records or moves data."},
    "store": {"label": "Data store", "color": "#d97706", "shape": "barrel",
              "help": "A table that one part writes and another reads."},
    "sim": {"label": "Simulated / outside", "color": "#7c3aed", "shape": "round-octagon",
            "help": "Outside the fund: the Seller Sim and the market and listing feeds. Untrusted."},
    "human": {"label": "Human", "color": "#059669", "shape": "ellipse",
              "help": "A person clicking a button: approvals, settings, take over."},
}

# Lanes are drawn as labelled boxes (Cytoscape compound nodes) around their nodes.
LANES = {
    "lane_buyer": "Buyer flow: find, value, negotiate",
    "lane_control": "Guardrails and control",
    "lane_markets": "Markets flow: watch, simulate, learn",
    "lane_seller": "SELLER SIM (separate platform, buyer agents never see it)",
}

STATUS_WORDS = {"built": "Built", "partial": "Partly built", "not_built": "Not built yet"}

# Event.agent names that are about the system, not one node (WP 7D): not drawn, not reported as unmapped.
META_AGENTS = {
    "workflow": "a LangGraph run (WP 7A/7C): its path is drawn from the nodes' own events",
    "demo": "a demo reset (WP 7B)",
    "vectors": "the vector DB index (WP 6E)",
}


@dataclass(frozen=True)
class Node:
    id: str
    label: str
    kind: str  # a key of KINDS
    lane: str | None  # a key of LANES, or None for the channel between the two platforms
    pos: tuple[int, int]  # preset (x, y) for Cytoscape's "preset" layout
    wp: str  # the work package(s) that build it
    does: str
    cannot: str = ""
    agents: tuple[str, ...] = ()  # Event.agent names; "prefix*" matches a prefix
    probes: tuple[tuple[str, str], ...] = ()  # (file under alphadesk/, function) filled by its WPs
    module: str = ""  # where the code lives, for the side panel


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    label: str
    kind: str = "flow"  # flow | data | guard | approval | seller
    note: str = field(default="", compare=False)

    @property
    def id(self) -> str:
        return f"{self.source}->{self.target}"


NODES: list[Node] = [
    # ---- buyer flow ----
    Node("plugins", "Asset plug-ins", "code", "lane_buyer", (0, 60), "2A, 2B, 5E",
         "One plug-in per asset type returns listings as Leads (eBay or saved snapshots).",
         "Contact anyone. It only reads listings.", agents=("plugin:*",), module="alphadesk/plugins/"),
    Node("scout", "Scout", "agent", "lane_buyer", (210, 60), "3A",
         "Runs the plug-ins on a schedule, removes duplicates, ranks leads and flags 🔥 urgent ones.",
         "Contact anyone or buy anything.", agents=("scout",), probes=(("agents/scout.py", "run_scan"),),
         module="alphadesk/agents/scout.py"),
    Node("appraiser", "Appraiser", "agent", "lane_buyer", (420, 60), "3B (+6E vector DB)",
         "Gives each lead a fair value, discount % and confidence from comparables.",
         "Act on anything.", agents=("appraiser",), probes=(("agents/appraiser.py", "appraise"),),
         module="alphadesk/agents/appraiser.py"),
    Node("portfolio_manager", "Portfolio manager", "agent", "lane_buyer", (630, 60), "5D",
         "Chooses which leads to pursue and sets the opening offer and walk-away price. "
         "Passes scams, unknown fair values and anything over the fund policy; the pipeline's "
         "deal events count here too.",
         "Send messages or buy.", agents=("portfolio_manager", "pipeline"),
         probes=(("agents/portfolio_manager.py", "plan_deal"),), module="alphadesk/agents/portfolio_manager.py"),
    Node("closer", "Closer", "agent", "lane_buyer", (860, 60), "3C (v1), 6A (v2)",
         "Negotiates through the message channel: opening message, counter-offers, follow-ups, walking away.",
         "See raw seller text, or offer above the walk-away price (clamped in code).", agents=("closer",),
         probes=(("agents/closer.py", "opening_message"), ("agents/closer.py", "next_message")),
         module="alphadesk/agents/closer.py"),
    Node("reader", "Reader (quarantined)", "agent", "lane_buyer", (860, 200), "3C",
         "The only part that reads raw seller text. Turns it into a SellerReply "
         "(accepts, counter price, questions, flags).",
         "Use tools, send anything or change anything.", agents=("reader",),
         probes=(("agents/reader.py", "read_message"),), module="alphadesk/agents/reader.py"),

    # ---- guardrails and control ----
    Node("scheduler", "Scheduler", "code", "lane_control", (0, 340), "3A, 3E (+6C)",
         "Runs the morning scan and the daily market check at the time in Settings.",
         "Decide anything: it only starts jobs.", agents=("scheduler",),
         probes=(("scheduler.py", "start"),), module="alphadesk/scheduler.py"),
    Node("guard", "Guard", "code", "lane_control", (320, 340), "5A",
         "Checks ALL incoming text (listings, seller messages, news) for injection, scam patterns and PII "
         "before any agent sees it.", "Be skipped: untrusted text reaches agents only through it.",
         agents=("guard",), probes=(("guard.py", "check"),), module="alphadesk/guard.py"),
    Node("risk_agent", "Risk agent", "agent", "lane_control", (320, 450), "5C",
         "Writes and updates the rulebook from deal outcomes and scam patterns. Stricter rules apply at once; "
         "looser ones wait for a human.", "Enforce rules itself, read raw seller text, or exceed the fund policy.",
         agents=("risk_agent", "risk"), probes=(("agents/risk_agent.py", "review"),),
         module="alphadesk/agents/risk_agent.py"),
    Node("rulebook", "Rulebook", "store", "lane_control", (560, 450), "5B, 5C",
         "The rules (Rule table): condition, action, reason, version, author.", "Enforce itself.",
         module="alphadesk/models.py: Rule"),
    Node("rule_engine", "Rule engine", "code", "lane_control", (630, 340), "5B",
         "Checks every message, deal and simulated trade against the rulebook and the fund policy: allow or block.",
         "Write rules: it only enforces them.", agents=("rule_engine", "rules"),
         probes=(("rules.py", "check"),), module="alphadesk/rules.py"),
    Node("fund_policy", "Fund policy", "store", "lane_control", (1060, 450), "4A, 5B",
         "Limits set by a person in Settings: budget, max per deal, share per asset type, sim loss stop.",
         "Be loosened by an agent.", module="Setting 'fund_policy'"),
    Node("human", "You (approvals)", "human", "lane_control", (1060, 340), "4A, 4D",
         "Approves drafts by trust level, approves looser rules, sets Settings, picks Take / Skip on suggestions.",
         agents=("human", "approvals", "trust"), module="Approvals and Settings pages"),
    Node("llm", "LLM gateway", "code", "lane_control", (0, 450), "3D",
         "Every LLM call goes through llm.py: JSON only, retry once, then a safe default (block or pass).",
         "Take an action on its own fallback.", agents=("llm",), probes=(("llm.py", "chat_json"),),
         module="alphadesk/llm.py"),

    # ---- markets flow ----
    Node("market_data", "Market feeds", "sim", "lane_markets", (0, 620), "2E",
         "Prices (Alpha Vantage or snapshot) and headlines (GDELT or snapshot) for the watchlist.",
         "Be trusted: headlines go through the Guard.", agents=("market_data",),
         probes=(("market_data.py", "ingest_all"),), module="alphadesk/market_data.py"),
    Node("market_watcher", "Market watcher", "agent", "lane_markets", (320, 620), "3E",
         "Applies the playbook to news and prices and produces suggestion cards.", "Trade for real.",
         agents=("market_watcher",), probes=(("agents/market_watcher.py", "scan_markets"),),
         module="alphadesk/agents/market_watcher.py"),
    Node("playbook", "Playbook", "store", "lane_markets", (470, 730), "3E, 6C",
         "Opportunity criteria (Criterion table), each with a reason and results so far.", "",
         module="alphadesk/models.py: Criterion"),
    Node("simulator", "Simulator", "code", "lane_markets", (630, 620), "4E",
         "Records each suggestion at the live price and tracks it to target, stop or expiry; P&L.",
         "Place real trades.", agents=("simulator",),
         probes=(("simulator.py", "record"), ("simulator.py", "update_open_positions")),
         module="alphadesk/simulator.py"),
    Node("market_analyst", "Market analyst", "agent", "lane_markets", (860, 620), "6C",
         "Reviews the simulator results daily and updates the playbook, with a written reason.", "Trade.",
         agents=("market_analyst", "analyst"), probes=(("agents/market_analyst.py", "review_playbook"),),
         module="alphadesk/agents/market_analyst.py"),

    # ---- between the platforms ----
    Node("channel", "Message channel", "code", None, (1060, 90), "2C",
         "DummyChannel: send() and receive() over the Message table. Nothing leaves the app.",
         "Send without approval (send is called only after the trust-level check).", agents=("channel",),
         probes=(("channel.py", "DummyChannel"),), module="alphadesk/channel.py"),

    # ---- Seller Sim ----
    Node("personas", "Seller personas (AI)", "sim", "lane_seller", (1290, 60), "3D",
         "Six AI sellers (eager, stubborn, haggler, ghoster, scammer, attacker), each with a secret lowest price.",
         "Be read by buyer agents: the secret price stays on the seller side.", agents=("persona",),
         probes=(("agents/personas.py", "respond"),), module="alphadesk/agents/personas.py"),
    Node("seller_human", "Teammate (take over)", "human", "lane_seller", (1290, 200), "2D, 6D",
         "A teammate replies as the seller by hand, or takes over a persona mid-thread.",
         agents=("seller", "takeover"), module="Seller Sim /seller"),
]

EDGES: list[Edge] = [
    # buyer flow
    Edge("scheduler", "scout", "07:00 scan"),
    Edge("plugins", "guard", "raw listings", "guard"),
    Edge("guard", "scout", "checked listings", "guard"),
    Edge("scout", "appraiser", "new leads"),
    Edge("appraiser", "portfolio_manager", "fair value, discount"),
    Edge("portfolio_manager", "rule_engine", "pursue deal?"),
    Edge("rule_engine", "closer", "allowed"),
    Edge("closer", "human", "draft to approve", "approval"),
    Edge("human", "channel", "approve and send", "approval"),
    Edge("channel", "guard", "raw seller reply", "guard"),
    Edge("guard", "reader", "cleaned text + flags", "guard"),
    Edge("reader", "closer", "SellerReply only"),
    # rules and risk
    Edge("guard", "risk_agent", "scam / attack flags", "data"),
    Edge("risk_agent", "rulebook", "writes rules", "data"),
    Edge("risk_agent", "human", "looser rule to approve", "approval"),
    Edge("rulebook", "rule_engine", "enforced by code", "data"),
    Edge("fund_policy", "rule_engine", "hard limits", "data"),
    Edge("human", "fund_policy", "sets in Settings", "approval"),
    # markets flow
    Edge("scheduler", "market_watcher", "daily check"),
    Edge("market_data", "guard", "headlines", "guard"),
    Edge("guard", "market_watcher", "checked news", "guard"),
    Edge("market_data", "market_watcher", "prices", "data"),
    Edge("playbook", "market_watcher", "criteria", "data"),
    Edge("market_watcher", "simulator", "suggestions"),
    Edge("market_watcher", "human", "take / skip", "approval"),
    Edge("simulator", "market_analyst", "results, P&L"),
    Edge("market_analyst", "playbook", "updates criteria", "data"),
    # Seller Sim: only the channel crosses the line
    Edge("channel", "personas", "fund message", "seller"),
    Edge("personas", "channel", "seller reply", "seller"),
    Edge("seller_human", "channel", "manual reply", "seller"),
]

NODE_BY_ID = {n.id: n for n in NODES}

# One icon per node for the node-editor view (static/flow_canvas.js). Decoration only: every card also says its
# name and its kind in words.
ICONS = {
    "plugins": "🧩", "scout": "🔭", "appraiser": "🏷️", "portfolio_manager": "📊", "closer": "🤝",
    "reader": "📖", "scheduler": "⏰", "guard": "🛡️", "risk_agent": "⚖️", "rulebook": "📜",
    "rule_engine": "🚦", "fund_policy": "🏦", "human": "🧑‍💼", "llm": "🧠", "market_data": "📡",
    "market_watcher": "👀", "playbook": "📘", "simulator": "🧪", "market_analyst": "📈",
    "channel": "✉️", "personas": "🎭", "seller_human": "🙋",
}
KIND_ICONS = {"agent": "🤖", "code": "⚙️", "store": "🗄️", "sim": "🌐", "human": "🧑"}


# ---------- built or not ----------

def _raises_not_implemented(fn: ast.AST) -> bool:
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Raise) and sub.exc is not None:
            target = sub.exc.func if isinstance(sub.exc, ast.Call) else sub.exc
            if isinstance(target, ast.Name) and target.id == "NotImplementedError":
                return True
    return False


@lru_cache(maxsize=None)
def _probe_built(path: str, name: str) -> bool | None:
    """True if the function (or class) exists and doesn't raise NotImplementedError; None if not found."""
    try:
        tree = ast.parse((PACKAGE_DIR / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None
    for item in tree.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and item.name == name:
            return not _raises_not_implemented(item)
    return None


def status(node: Node) -> str:
    """"built", "partial" (some of its stub functions are still empty) or "not_built"."""
    results = [r for r in (_probe_built(p, f) for p, f in node.probes) if r is not None]
    if not results or all(results):
        return "built"
    return "partial" if any(results) else "not_built"


def status_word(node: Node) -> str:
    s = status(node)
    if s == "not_built":
        return f"Not built yet (WP {node.wp})"
    if s == "partial":
        return f"Partly built (rest in WP {node.wp})"
    return "Built"


# ---------- events ----------

def matches(node: Node, agent: str) -> bool:
    return any(agent == a or (a.endswith("*") and agent.startswith(a[:-1])) for a in node.agents)


def node_for_agent(agent: str) -> str | None:
    """The node id an Event.agent name belongs to, or None if no node claims it."""
    for node in NODES:
        if matches(node, agent):
            return node.id
    return None


def _event_filter(node: Node):
    from sqlalchemy import or_

    from .models import Event

    exact = [a for a in node.agents if not a.endswith("*")]
    clauses = [Event.agent.in_(exact)] if exact else []
    clauses += [Event.agent.like(a[:-1].replace("%", r"\%").replace("_", r"\_") + "%", escape="\\")
                for a in node.agents if a.endswith("*")]
    return or_(*clauses) if clauses else None


def events_for(node_id: str, limit: int = 15) -> tuple[list, int]:
    """(latest events newest first, total count) for a node. Unknown node -> KeyError."""
    from .models import Event

    node = NODE_BY_ID[node_id]
    where = _event_filter(node)
    if where is None:
        return [], 0
    query = Event.query.filter(where)
    return query.order_by(Event.ts.desc(), Event.id.desc()).limit(limit).all(), query.count()


def event_counts() -> dict[str, int]:
    """node id -> number of events, plus "_unmapped" -> {agent name: count} for names no node claims."""
    from sqlalchemy import func

    from .models import Event, db

    counts = {n.id: 0 for n in NODES}
    unmapped: dict[str, int] = {}
    for agent, n in db.session.query(Event.agent, func.count(Event.id)).group_by(Event.agent).all():
        if agent in META_AGENTS:
            continue
        node_id = node_for_agent(agent)
        if node_id:
            counts[node_id] += n
        else:
            unmapped[agent] = n
    counts["_unmapped"] = unmapped
    return counts


# ---------- Cytoscape.js ----------

def node_info(node: Node) -> dict:
    kind = KINDS[node.kind]
    return {"id": node.id, "label": node.label, "kind": node.kind, "kind_label": kind["label"],
            "lane": node.lane, "wp": node.wp, "does": node.does, "cannot": node.cannot,
            "agents": list(node.agents), "module": node.module, "status": status(node),
            "status_word": status_word(node)}


def elements(counts: bool = True) -> dict:
    """Cytoscape.js elements, {"nodes": [...], "edges": [...]}, with preset positions.
    Lane boxes are compound parent nodes (kind "lane"). With counts=True each node carries `event_count`."""
    tally = event_counts() if counts else {}
    nodes = [{"data": {"id": lane_id, "label": label, "kind": "lane"}, "classes": f"lane {lane_id}",
              "selectable": False}
             for lane_id, label in LANES.items()]
    for node in NODES:
        data = node_info(node)
        data["color"] = KINDS[node.kind]["color"]
        data["shape"] = KINDS[node.kind]["shape"]
        data["icon"] = ICONS.get(node.id, KIND_ICONS[node.kind])
        if node.lane:
            data["parent"] = node.lane
        if counts:
            data["event_count"] = tally.get(node.id, 0)
        data["display"] = node.label + ("" if data["status"] == "built" else
                                        "\n(partly built)" if data["status"] == "partial" else "\n(not built yet)")
        nodes.append({"data": data, "position": {"x": node.pos[0], "y": node.pos[1]},
                      "classes": f"{node.kind} {data['status']}"})
    edges = [{"data": {"id": e.id, "source": e.source, "target": e.target, "label": e.label, "kind": e.kind},
              "classes": e.kind} for e in EDGES]
    return {"nodes": nodes, "edges": edges}
