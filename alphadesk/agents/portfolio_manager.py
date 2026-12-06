"""Portfolio manager (WP 5D). Decides which leads to pursue and sets opening offer and walk-away price,
within the fund policy and never above fair value. Auto-pursues only at trust level >= 2.
Can't: send messages or buy.

Plain code, no LLM: every number here is set in Python (AGENTS.md rule 5).

    plan_deal(lead, valuation) -> Deal | None    an UNSAVED Deal with both prices, or None to pass (logged)
    plan(lead, valuation) -> Plan                the same, with the reason and whether a rule asks for approval
    terms(lead, valuation) -> (opening, walk_away)   the tactics alone (needs a known fair value)
    pick_leads(limit, with_contact=False) -> list[Pick]   pursue-worthy leads, best first
    needs_approval(deal) -> bool                 a rule asked a person to approve pursuing this deal
    is_flagged(lead) -> bool                     the guard flagged the listing as scam or injection

Prices (decision D5 is still open: tune the constants below before 6A):
    base        = min(asking price, fair value)              never above fair value, never above asking
    walk-away   = round_down(base x WALK_AWAY_SHARE)
    opening     = min(round_down(base x OPENING_SHARE), walk-away)
    so opening <= walk-away <= min(fair value, asking), in the lead's currency.

plan() passes (returns no deal, logs the reason under "portfolio_manager") when:
    1. there is no valuation, or confidence == 0 (fair value unknown, TEAM_NOTES §4 Appraiser);
    2. confidence < MIN_CONFIDENCE;
    3. the guard flagged the listing (lead.attributes["guard_flags"] has "scam" or "injection");
    4. the prices round to nothing;
    5. the fund policy is broken, checked here in the policy currency (policy.to_base) whatever the rule
       engine says: walk-away > max_per_deal, or the exposure (see `exposure`) plus this walk-away goes over
       total_budget or the asset type's max_share_pct of the total budget. 5B's engine does the full check;
    6. the rule engine (rules.check("pursue_deal", ...), WP 5B) blocks, raises an unexpected error, or
       returns something that isn't a Verdict. Fail safe = pass.
    If the rule engine is not built yet (NotImplementedError), checks 1–5 are enough and the deal goes on.
    If a rule asks for approval (needs_approval), the deal IS opened but nothing may go out by itself:
    pipeline.start_deal drafts the opening message and holds it for a person (draft at level 0,
    pending_approval otherwise), skipping trust.apply. Approving that message = approving the pursuit.
"""
from dataclasses import dataclass, field

from ..models import Deal, Event, Lead, Valuation, db, log
from ..money import fmt, round_down

AGENT = "portfolio_manager"

# ---- Negotiation tactics (decision D5, still open: the team tunes these before 6A) ----
OPENING_SHARE = 0.80  # open at 80% of the lower of asking price and fair value
WALK_AWAY_SHARE = 0.95  # never pay more than 95% of it
NO_VALUATION_WALK_AWAY_SHARE = 0.90  # only the Closer's fallback uses it: the PM passes when fair value is unknown

# ---- When to pursue ----
MIN_CONFIDENCE = 0.5  # below this the fair value is too shaky to bet on (real bargains score 0.9+, R13)
MIN_PICK_DISCOUNT_PCT = 10.0  # pick_leads only suggests leads at least this far below fair value
TOO_GOOD_TO_BE_TRUE_PCT = 60.0  # R13: the scams look 56–68% cheap. Never auto-picked; a person can still pursue
# D5 negotiation tactics, decided 6 Dec 2026: "Balanced". Used by the Closer v2 (WP 6A).
CONCESSION_SHARE = 0.40  # after a counter-offer, move 40% of the gap towards the seller's price (never past walk-away)
MAX_ROUNDS = 5  # offers the fund makes on one deal, the opening offer included; then walk away
FOLLOW_UP_AFTER_SIM_DAYS = 2  # a seller silent this many simulated days gets a follow-up (Ghoster)
MAX_FOLLOW_UPS = 3  # then the deal is walked away from
URGENT_BOOST = 1.2  # a 🔥 urgent lead's score is multiplied by this
AUTO_PURSUE_LIMIT = 3  # at trust level >= 2 the morning scan pursues at most this many picks
UNTRUSTED_FLAGS = {"scam", "injection"}  # the same flags the Appraiser drops from comparables
CLOSED_STAGES = ("walked_away", "blocked")


@dataclass
class Plan:
    deal: Deal | None  # unsaved; None = pass
    reason: str  # why we pass, or a one-line summary of the terms
    needs_approval: bool = False
    reasons: list[str] = field(default_factory=list)  # the rule engine's reasons, if any


@dataclass
class Pick:
    lead: Lead
    valuation: Valuation
    score: float
    discount_pct: float
    opening_offer: float
    walk_away_price: float


# ---------- small helpers ----------

def is_flagged(lead: Lead) -> bool:
    """True if the guard flagged the listing as a scam or an injection."""
    flags = (lead.attributes or {}).get("guard_flags") or []
    return any(f in UNTRUSTED_FLAGS for f in flags)


def _known(valuation: Valuation | None) -> bool:
    return valuation is not None and (valuation.confidence or 0) > 0 and (valuation.fair_value or 0) > 0


def discount_pct(lead: Lead, valuation: Valuation) -> float:
    """% below fair value, worked out from the numbers (not trusting the stored discount_pct)."""
    return round((valuation.fair_value - lead.asking_price) / valuation.fair_value * 100, 1)


def terms(lead: Lead, valuation: Valuation) -> tuple[float, float]:
    """(opening_offer, walk_away_price) in the lead's currency: opening <= walk-away <= min(fair, asking).
    Needs a known fair value (confidence > 0)."""
    base = min(lead.asking_price, valuation.fair_value)
    walk_away = round_down(base * WALK_AWAY_SHARE)
    opening = min(round_down(base * OPENING_SHARE), walk_away)
    return opening, walk_away


def _screen(lead: Lead, valuation: Valuation | None) -> str | None:
    """Why this lead must not be pursued at all, before any price is set (checks 1–3)."""
    if valuation is None:
        return "no valuation yet"
    if not _known(valuation):
        return "fair value unknown (no comparables, confidence 0)"
    if valuation.confidence < MIN_CONFIDENCE:
        return f"confidence {valuation.confidence:.2f} is below {MIN_CONFIDENCE:.2f}"
    if is_flagged(lead):
        flags = [f for f in (lead.attributes or {}).get("guard_flags") or [] if f in UNTRUSTED_FLAGS]
        return f"the guard flagged the listing ({', '.join(flags)})"
    return None


# ---------- fund policy (always enforced here too; 5B's rule engine does the full check) ----------

def exposure(exclude_lead_id: int | None = None) -> tuple[float, dict[str, float]]:
    """Money the fund may commit, in the policy currency: the agreed price of agreed deals plus the walk-away
    price of every open deal (not walked away or blocked). Returns (total, {bucket: amount}).
    Deliberately conservative: an open negotiation counts as if it closes at its walk-away price."""
    from ..policy import bucket_for, to_base

    total, buckets = 0.0, {}
    rows = (db.session.query(Deal, Lead).join(Lead, Deal.lead_id == Lead.id)
            .filter(Deal.stage.notin_(CLOSED_STAGES)).all())
    for deal, lead in rows:
        if exclude_lead_id is not None and lead.id == exclude_lead_id:
            continue
        amount = deal.agreed_price if deal.stage == "agreed" and deal.agreed_price else deal.walk_away_price
        if not amount:
            continue
        try:
            value = to_base(amount, lead.currency)
        except ValueError:
            continue
        total += value
        bucket = bucket_for(lead.asset_type)
        buckets[bucket] = buckets.get(bucket, 0.0) + value
    return total, buckets


def policy_problem(lead: Lead, walk_away: float) -> str | None:
    """None if pursuing at `walk_away` (lead's currency) fits the fund policy, else why not."""
    from ..policy import base_currency, bucket_for, fund_policy, to_base

    policy = fund_policy()
    base = base_currency()
    try:
        amount = to_base(walk_away, lead.currency)
    except ValueError as exc:
        return f"can't check the fund policy ({exc})"
    shown = fmt(amount, base)
    max_per_deal = policy.get("max_per_deal")
    if max_per_deal is not None and amount > max_per_deal:
        return f"walk-away {shown} is above the max per deal {fmt(max_per_deal, base)}"
    total_budget = policy.get("total_budget")
    if total_budget:
        committed, buckets = exposure(exclude_lead_id=lead.id)
        if committed + amount > total_budget:
            return (f"open deals already use {fmt(committed, base)}; with {shown} more the fund goes over its "
                    f"total budget {fmt(total_budget, base)}")
        bucket = bucket_for(lead.asset_type)
        share = (policy.get("max_share_pct") or {}).get(bucket)
        if share is not None:
            cap = total_budget * share / 100
            used = buckets.get(bucket, 0.0)
            if used + amount > cap:
                return (f"{bucket} deals already use {fmt(used, base)}; with {shown} more they go over their "
                        f"{share:g}% share ({fmt(cap, base)})")
    return None


def _payload(lead: Lead, valuation: Valuation, opening: float, walk_away: float) -> dict:
    """What the rule engine gets for action "pursue_deal" (contract in rules.py)."""
    from ..policy import to_base

    try:
        amount_base = to_base(walk_away, lead.currency)
    except ValueError:
        amount_base = None
    return {
        "action": "pursue_deal", "asset_type": lead.asset_type, "currency": lead.currency, "deal_id": None,
        "lead_id": lead.id, "amount": walk_away, "amount_base": amount_base,
        "discount_pct": discount_pct(lead, valuation), "confidence": valuation.confidence,
        "guard_flags": list((lead.attributes or {}).get("guard_flags") or []),
        "asking_price": lead.asking_price, "fair_value": valuation.fair_value,
        "opening_offer": opening, "walk_away_price": walk_away,
    }


def _rules(payload: dict) -> tuple[str, list[str]]:
    """("allow" | "approval" | "block" | "not_built", reasons). Any surprise counts as a block (fail safe)."""
    from .. import rules

    try:
        verdict = rules.check("pursue_deal", payload)
    except NotImplementedError:
        return "not_built", []
    except Exception as exc:  # a broken rule engine must never let a deal through
        return "block", [f"the rule engine failed ({type(exc).__name__}: {exc})"]
    reasons = [str(r) for r in (getattr(verdict, "reasons", None) or [])]
    if not isinstance(getattr(verdict, "allowed", None), bool):
        return "block", ["the rule engine gave no clear answer"]
    if not verdict.allowed:
        return "block", reasons or ["no reason given"]
    if getattr(verdict, "needs_approval", False):
        return "approval", reasons or ["no reason given"]
    return "allow", reasons


# ---------- the decision ----------

def _pass(lead: Lead, reason: str, **data) -> Plan:
    log(AGENT, f"Pass on {lead.title[:60]}: {reason}", lead_id=lead.id, decision="pass", reason=reason, **data)
    return Plan(None, reason)


def plan(lead: Lead, valuation: Valuation | None) -> Plan:
    """Decide whether to pursue `lead` and at what prices. Logs the decision. Adds nothing to the session."""
    problem = _screen(lead, valuation)
    if problem:
        return _pass(lead, problem)
    opening, walk_away = terms(lead, valuation)
    if opening <= 0 or walk_away <= 0:
        return _pass(lead, "the price is too small to make an offer", opening_offer=opening,
                     walk_away_price=walk_away)
    prices = dict(opening_offer=opening, walk_away_price=walk_away, fair_value=valuation.fair_value,
                  asking_price=lead.asking_price, confidence=valuation.confidence)
    problem = policy_problem(lead, walk_away)
    if problem:
        return _pass(lead, f"over the fund policy: {problem}", policy=True, **prices)
    outcome, reasons = _rules(_payload(lead, valuation, opening, walk_away))
    if outcome == "block":
        return _pass(lead, "blocked by the rule engine: " + "; ".join(reasons), rule_check="block",
                     reasons=reasons, **prices)

    deal = Deal(lead_id=lead.id, contact_id=lead.contact_id, opening_offer=opening, walk_away_price=walk_away)
    cur = lead.currency
    summary = (f"open at {fmt(opening, cur)}, walk away above {fmt(walk_away, cur)} "
               f"(asking {fmt(lead.asking_price, cur)}, fair value {fmt(valuation.fair_value, cur)}, "
               f"confidence {valuation.confidence:.2f})")
    needs = outcome == "approval"
    note = {"not_built": " Rule engine not built yet: fund policy checked here.",
            "approval": " A rule asks a person to approve: " + "; ".join(reasons) + ".", "allow": ""}[outcome]
    log(AGENT, f"Pursue {lead.title[:60]}: {summary}.{note}", lead_id=lead.id, decision="pursue",
        rule_check=outcome, reasons=reasons, needs_approval=needs, **prices)
    deal.pm_needs_approval = needs  # read by pipeline.start_deal through needs_approval(deal); not a column
    return Plan(deal, summary, needs_approval=needs, reasons=reasons)


def plan_deal(lead: Lead, valuation: Valuation) -> Deal | None:
    """Returns a Deal with opening_offer and walk_away_price, or None to pass."""
    return plan(lead, valuation).deal


def needs_approval(deal: Deal) -> bool:
    """True if a rule asked a person to approve pursuing this deal (works after a reload too, via the log)."""
    if getattr(deal, "pm_needs_approval", False):
        return True
    if deal.id is None:
        return False
    return any((e.data or {}).get("needs_approval") for e in
               Event.query.filter_by(agent=AGENT, deal_id=deal.id).all())


# ---------- picking leads ----------

def pick_leads(limit: int = 5, with_contact: bool = False) -> list[Pick]:
    """Pursue-worthy leads, best first: status "new", no open deal, a known fair value with confidence
    >= MIN_CONFIDENCE, at least MIN_PICK_DISCOUNT_PCT below fair value but not "too good to be true",
    not guard-flagged, and within the fund policy. Score = discount % x confidence (x URGENT_BOOST if urgent).
    `with_contact` keeps only leads that already have a seller (lead.contact_id; most don't, R6).
    Read-only: logs nothing and doesn't call the rule engine (plan() does, when a pick is pursued)."""
    from .appraiser import latest_valuation

    open_leads = {lead_id for (lead_id,) in db.session.query(Deal.lead_id)
                  .filter(Deal.stage.notin_(CLOSED_STAGES)).all()}
    picks = []
    for lead in Lead.query.filter(Lead.status.in_(["new"]) | Lead.status.is_(None)).all():
        if lead.id in open_leads or (with_contact and lead.contact_id is None):
            continue
        valuation = latest_valuation(lead.id)
        if _screen(lead, valuation):
            continue
        discount = discount_pct(lead, valuation)
        if discount < MIN_PICK_DISCOUNT_PCT or discount > TOO_GOOD_TO_BE_TRUE_PCT:
            continue
        opening, walk_away = terms(lead, valuation)
        if opening <= 0 or policy_problem(lead, walk_away):
            continue
        score = discount * valuation.confidence * (URGENT_BOOST if lead.urgent else 1.0)
        picks.append(Pick(lead, valuation, round(score, 2), discount, opening, walk_away))
    picks.sort(key=lambda p: (-p.score, p.lead.id))
    return picks[:limit]
