"""Appraiser (WP 3B). Fair value, discount % and confidence from comparables (knowledge graph + vector DB).
All arithmetic in Python; the LLM may only explain. Can't: act.

v1 method (R4 is still open; this follows R3: we have no sold prices, so we use comparable listings):

  1. Knowledge graph (NetworkX), one per asset type and currency, built from the saved leads:
       lead nodes ── "has" ──> attribute nodes (model, make, area, …)
       lead nodes ── "similar" (weight 0–1) ── lead nodes
     Similarity rules per asset type are in `similarity()`. Leads the guard flagged (scam, injection)
     are left out: they are not a fair price.
  2. Comparables = the lead's "similar" neighbours (similarity >= 0.5), best first, at most 8.
     Prices far from the others (below 50% or above 150% of their median) are dropped as outliers.
  3. Fair value = similarity-weighted median of the comparable prices. Property uses price per sq ft
     times the lead's size; business uses the price / annual net profit multiple times the lead's profit
     (WP 5E, `SIZE_ATTR`).
  4. Discount % = (fair value - asking) / fair value x 100. Positive = cheaper than fair value.
  5. Confidence 0–1 = 0.4 x (comparables / 5, max 1) + 0.3 x (1 - 3 x spread) + 0.3 x mean similarity,
     where spread = standard deviation / mean of the comparable prices. No comparables -> confidence 0,
     fair value = asking price, discount 0.

Vector DB (WP 6E, alphadesk/vectors.py): the lead's guard-cleaned text is searched in the `listings`
collection (same asset type and currency, never scam/injection-flagged, cosine score >= VECTOR_MIN_SCORE).
  - A hit the attribute rules can judge (both listings have the key attributes, KEY_ATTRS) is only a
    confirmation: the knowledge graph stays the authority, so a different model is never a comparable.
  - A hit they can't judge (a listing without those attributes) becomes an extra comparable through
    `extra_comparables`, with similarity = score x VECTOR_WEIGHT.
Every comparable cites its source id: `{"lead_id", "title", "price", "similarity", "citation": "lead:12",
"source": "graph" | "vector" | "graph+vector"}`. With the vector DB empty or off, nothing changes.
"""
import re
import statistics

import networkx as nx

from .. import vectors
from ..models import Lead, Valuation, db, log

AGENT = "appraiser"
MIN_SIMILARITY = 0.5
MAX_COMPARABLES = 8
OUTLIER_LOW, OUTLIER_HIGH = 0.5, 1.5  # x median of the comparables
FULL_CONFIDENCE_AT = 5  # comparables
UNTRUSTED_FLAGS = {"scam", "injection"}
VECTOR_K = 12  # listings asked from the vector DB per lead
VECTOR_MIN_SCORE = 0.65  # cosine similarity floor for a vector hit
VECTOR_WEIGHT = 0.8  # a text-only match counts at most 0.8 (like the title fallback in similarity())
# The attributes similarity() needs to judge two listings of a type. Missing on either side = text only.
KEY_ATTRS = {"electronics": ("model",), "car": ("make", "model"), "bike": ("make", "model"),
             "property": ("area",), "business": ("category",), "other": ("category", "brand", "model")}

# Attributes that become knowledge-graph nodes, per asset type.
GRAPH_ATTRS = {
    "electronics": ("brand", "model"),
    "car": ("make", "model", "year"),
    "bike": ("make", "model", "year"),
    "property": ("area", "property_type", "bedrooms"),
    "business": ("category", "area"),  # WP 5E
    "other": ("category", "brand", "model"),  # WP 5E
}

# Asset types valued per unit: fair value = similarity-weighted median of (price / unit) x the lead's units.
SIZE_ATTR = {"property": "size_sqft", "business": "annual_net_profit_aed"}


def appraise(lead: Lead, query_vector: list[float] | None = None) -> Valuation:
    """Value one saved lead. Adds the Valuation to the session (not committed) and logs it.
    `query_vector`: the lead's search vector if appraise_many already has it (WP 8D–E, R69)."""
    graph = build_graph(lead.asset_type, lead.currency, include=lead)
    matches = vector_matches(lead, embedding=query_vector)
    extra = [(c, round(score * VECTOR_WEIGHT, 3)) for c, score in matches if not _rules_apply(lead, c)]
    comps = comparables(graph, lead, extra_comparables=extra)
    valuation = _value(lead, comps)
    _cite(valuation, graph, lead, matches)
    db.session.add(valuation)
    db.session.flush()
    citations = [c["citation"] for c in valuation.comparables]
    log(AGENT, f"Valued {lead.title[:60]}: fair {valuation.fair_value:,.0f} {lead.currency}, "
        f"{valuation.discount_pct:+.1f}% vs asking, confidence {valuation.confidence:.2f}",
        lead_id=lead.id, valuation_id=valuation.id, comparables=len(comps), method=valuation.method,
        citations=citations, vector_matches=[f"lead:{c.id}" for c, _ in matches])
    return valuation


def appraise_many(leads: list[Lead]) -> list[Valuation]:
    """Value several leads (e.g. after a scan) and commit. Indexes new listings in the vector DB first."""
    vectors.sync("listings")
    # One lookup for every lead's search vector instead of embedding 112 queries one by one (R69: ~40 s).
    query_vectors = vectors.query_vectors("listings", {lead.id: vectors.listing_text(lead) for lead in leads
                                                       if lead.id is not None})
    valuations = [appraise(lead, query_vector=query_vectors.get(lead.id)) for lead in leads]
    db.session.commit()
    return valuations


def latest_valuation(lead_id: int) -> Valuation | None:
    return (Valuation.query.filter_by(lead_id=lead_id)
            .order_by(Valuation.created_at.desc(), Valuation.id.desc()).first())


# ---------- similarity ----------

def _tokens(text: str) -> set:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def similarity(a: Lead, b: Lead) -> float | None:
    """How comparable two listings are, 0–1. None = not comparable at all."""
    if a is b or a.asset_type != b.asset_type or (a.currency or "USD") != (b.currency or "USD"):
        return None
    A, B = a.attributes or {}, b.attributes or {}
    kind = a.asset_type

    if kind == "electronics" and A.get("model") and B.get("model"):
        if A["model"] != B["model"]:
            return None
        s = 0.7
        s += 0.2 if A.get("specs") == B.get("specs") else 0.0
        s += 0.1 if A.get("condition") and A.get("condition") == B.get("condition") else 0.0
        return round(min(s, 1.0), 3)

    if kind in ("car", "bike") and A.get("make") and A.get("model") and B.get("make") and B.get("model"):
        if (A["make"], A["model"]) != (B["make"], B["model"]):
            return None
        ya, yb = _num(A.get("year")), _num(B.get("year"))
        dy = abs(ya - yb) if ya is not None and yb is not None else 1
        if dy > 2:
            return None
        s = 0.5 + {0: 0.25, 1: 0.12, 2: 0.05}[int(dy)]
        ka, kb = _num(A.get("mileage_km")), _num(B.get("mileage_km"))
        if ka is not None and kb is not None:
            s += 0.15 * (1 - min(1.0, abs(ka - kb) / 60_000))
        s += 0.1 if A.get("trim") and A.get("trim") == B.get("trim") else 0.0
        return round(min(s, 1.0), 3)

    if kind == "property" and A.get("area") and B.get("area"):
        if (A.get("area"), A.get("bedrooms"), A.get("property_type")) != (B.get("area"), B.get("bedrooms"), B.get("property_type")):
            return None
        s = 0.7
        sa, sb = _num(A.get("size_sqft")), _num(B.get("size_sqft"))
        if sa and sb:
            s += 0.2 * (1 - min(1.0, abs(sa - sb) / sa * 2))
        s += 0.1 if A.get("furnished") == B.get("furnished") else 0.0
        return round(min(s, 1.0), 3)

    if kind == "business" and A.get("category") and B.get("category"):  # WP 5E
        if A["category"] != B["category"]:
            return None
        s = 0.6
        s += 0.15 if A.get("area") and A.get("area") == B.get("area") else 0.0
        pa, pb = _num(A.get("annual_net_profit_aed")), _num(B.get("annual_net_profit_aed"))
        if pa and pb:
            s += 0.15 * (1 - min(1.0, abs(pa - pb) / pa))
        s += 0.1 if A.get("license") and A.get("license") == B.get("license") else 0.0
        return round(min(s, 1.0), 3)

    if kind == "other" and all(X.get(k) for X in (A, B) for k in ("category", "brand", "model")):  # WP 5E
        if (A["category"], A["brand"], A["model"]) != (B["category"], B["brand"], B["model"]):
            return None
        s = 0.6
        s += 0.2 if A.get("reference") and A.get("reference") == B.get("reference") else 0.0
        ya, yb = _num(A.get("year")), _num(B.get("year"))
        if ya is not None and yb is not None:
            s += {0: 0.1, 1: 0.07, 2: 0.04}.get(int(abs(ya - yb)), 0.0)
        s += 0.1 if A.get("box_papers") is not None and A.get("box_papers") == B.get("box_papers") else 0.0
        return round(min(s, 1.0), 3)

    # Fallback (other asset types, or listings without attributes): shared words in the title.
    ta, tb = _tokens(a.title), _tokens(b.title)
    if not ta or not tb:
        return None
    jaccard = len(ta & tb) / len(ta | tb)
    return round(jaccard * 0.8, 3) if jaccard >= 0.4 else None


# ---------- knowledge graph ----------

def _trusted(lead: Lead) -> bool:
    return not (set((lead.attributes or {}).get("guard_flags") or []) & UNTRUSTED_FLAGS)


def _node(lead: Lead):
    return f"lead:{lead.id}" if lead.id is not None else f"lead:new:{id(lead)}"


def build_graph(asset_type: str, currency: str | None, include: Lead | None = None) -> nx.Graph:
    """Knowledge graph of all saved leads of one asset type and currency (plus `include`)."""
    leads = Lead.query.filter_by(asset_type=asset_type, currency=currency or "USD").all()
    if include is not None and all(l is not include for l in leads):
        leads.append(include)
    leads = [l for l in leads if l is include or _trusted(l)]

    g = nx.Graph(asset_type=asset_type, currency=currency)
    for lead in leads:
        g.add_node(_node(lead), kind="lead", lead_id=lead.id, label=lead.title[:60], price=lead.asking_price,
                   lead=lead)
        for attr in GRAPH_ATTRS.get(asset_type, ()):
            value = (lead.attributes or {}).get(attr)
            if value is not None:
                attr_node = f"{attr}:{value}"
                g.add_node(attr_node, kind="attribute", label=f"{attr}: {value}")
                g.add_edge(_node(lead), attr_node, kind="has")
    for i, a in enumerate(leads):
        for b in leads[i + 1:]:
            s = similarity(a, b)
            if s is not None and s >= MIN_SIMILARITY:
                g.add_edge(_node(a), _node(b), kind="similar", weight=s)
    return g


# ---------- vector DB (WP 6E) ----------

def _rules_apply(a: Lead, b: Lead) -> bool:
    """True when similarity() can judge the pair from attributes (then it, not the text, decides)."""
    keys = KEY_ATTRS.get(a.asset_type)
    return bool(keys) and all((x.attributes or {}).get(k) for x in (a, b) for k in keys)


def vector_matches(lead: Lead, embedding: list[float] | None = None) -> list[tuple[Lead, float]]:
    """Saved listings the vector DB finds similar to this one: same asset type and currency, not flagged,
    score >= VECTOR_MIN_SCORE. (lead, cosine score), best first. [] when the vector DB is empty or off.
    `embedding`: the lead's query vector, if already known (vectors.query_vectors)."""
    currency = lead.currency or "USD"
    hits = vectors.search("listings", vectors.listing_text(lead), k=VECTOR_K,
                          where={"asset_type": lead.asset_type, "currency": currency, "untrusted": False},
                          embedding=embedding)
    found = []
    for hit in hits:
        if hit.score < VECTOR_MIN_SCORE or hit.row_id == lead.id:
            continue
        other = db.session.get(Lead, hit.row_id)
        if (other is None or other is lead or other.asset_type != lead.asset_type
                or (other.currency or "USD") != currency or not _trusted(other)):
            continue  # the index is older than the row, or the row is flagged: the database decides
        found.append((other, hit.score))
    return found


def _cite(valuation: Valuation, graph: nx.Graph, lead: Lead, matches: list[tuple[Lead, float]]) -> None:
    """Add each comparable's source id and where it was found (knowledge graph, vector search or both)."""
    node = _node(lead)
    in_graph = ({graph.nodes[n].get("lead_id") for n in graph.neighbors(node)
                 if graph.edges[node, n].get("kind") == "similar"} if node in graph else set())
    in_vector = {c.id for c, _ in matches}
    for comp in valuation.comparables:
        lid = comp["lead_id"]
        comp["citation"] = f"lead:{lid}"
        comp["source"] = "+".join(name for name, ids in (("graph", in_graph), ("vector", in_vector)) if lid in ids)
    if any(lid in in_vector for lid in (c["lead_id"] for c in valuation.comparables)):
        valuation.method = f"{valuation.method} + vector search"[:200]


def comparables(graph: nx.Graph, lead: Lead, extra_comparables: list[tuple[Lead, float]] = ()) -> list[tuple[Lead, float]]:
    """(comparable lead, similarity), best first. `extra_comparables` is the hook for the vector DB (6E)."""
    node = _node(lead)
    found = []
    if node in graph:
        for other in graph.neighbors(node):
            edge = graph.edges[node, other]
            if edge.get("kind") == "similar":
                found.append((graph.nodes[other]["lead"], edge["weight"]))
    seen = {id(c) for c, _ in found}
    found += [(c, s) for c, s in extra_comparables if id(c) not in seen and c is not lead]
    found.sort(key=lambda pair: (-pair[1], abs(pair[0].asking_price - lead.asking_price)))
    return found[:MAX_COMPARABLES]


def graph_for(lead: Lead) -> dict:
    """The lead, its comparables and its attribute nodes, as Cytoscape.js elements (for WP 4B)."""
    g = build_graph(lead.asset_type, lead.currency, include=lead)
    node = _node(lead)
    keep = {node} | {_node(c) for c, _ in comparables(g, lead)}
    keep |= {n for n in g.neighbors(node) if g.nodes[n]["kind"] == "attribute"} if node in g else set()
    sub = g.subgraph(keep).copy()
    for n, data in sub.nodes(data=True):
        data.pop("lead", None)
        data["is_target"] = n == node
    return nx.cytoscape_data(sub)


# ---------- valuation ----------

def _size(lead: Lead) -> float | None:
    """The lead's units for per-unit valuation (sq ft, annual profit), or None. See SIZE_ATTR."""
    attr = SIZE_ATTR.get(lead.asset_type)
    size = _num((lead.attributes or {}).get(attr)) if attr else None
    return size if size and size > 0 else None


def _unit_price(lead: Lead) -> float:
    """Price used for comparing: per sq ft for property with a size, per unit of annual profit for a
    business with a profit, else the asking price."""
    size = _size(lead)
    return lead.asking_price / size if size else lead.asking_price


def _weighted_median(values: list[float], weights: list[float]) -> float:
    pairs = sorted(zip(values, weights))
    half = sum(weights) / 2
    running = 0.0
    for value, weight in pairs:
        running += weight
        if running >= half:
            return value
    return pairs[-1][0]


def _value(lead: Lead, comps: list[tuple[Lead, float]]) -> Valuation:
    per_sqft = bool(_size(lead)) and all(_size(c) for c, _ in comps)  # per sq ft, or per unit of profit
    unit = _unit_price if per_sqft else (lambda l: l.asking_price)

    if comps:
        mid = statistics.median(unit(c) for c, _ in comps)
        comps = [(c, s) for c, s in comps if OUTLIER_LOW * mid <= unit(c) <= OUTLIER_HIGH * mid]

    if not comps:
        return Valuation(lead_id=lead.id, fair_value=lead.asking_price, discount_pct=0.0, confidence=0.0,
                         comparables=[], method="no comparables found: fair value unknown (asking price shown)")

    values = [unit(c) for c, _ in comps]
    weights = [s for _, s in comps]
    fair_unit = _weighted_median(values, weights)
    size = _size(lead)
    fair_value = round(fair_unit * size if per_sqft else fair_unit, 2)
    discount = round((fair_value - lead.asking_price) / fair_value * 100, 1)

    prices = [c.asking_price for c, _ in comps]
    spread = statistics.pstdev(prices) / statistics.mean(prices) if len(prices) > 1 else 0.5
    confidence = (0.4 * min(1.0, len(comps) / FULL_CONFIDENCE_AT)
                  + 0.3 * max(0.0, 1 - 3 * spread)
                  + 0.3 * statistics.mean(weights))

    basis = ("price / annual net profit multiple x profit" if lead.asset_type == "business" else
             "price per sq ft x size") if per_sqft else "asking prices"
    return Valuation(
        lead_id=lead.id,
        fair_value=fair_value,
        discount_pct=discount,
        confidence=round(confidence, 2),
        comparables=[{"lead_id": c.id, "title": c.title[:80], "price": c.asking_price, "similarity": s}
                     for c, s in comps],
        method=f"similarity-weighted median of {len(comps)} comparable listings ({basis}); knowledge graph v1",
    )
