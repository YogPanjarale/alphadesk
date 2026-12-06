"""Scout (WP 3A). Runs every enabled asset-type plug-in, merges duplicates, ranks, flags urgent leads.
Can't: contact anyone or buy anything.

One scan:
  1. fetch   - each plug-in in `asset_types` returns fresh Leads (plugins/, WP 2A/2B/5E)
  2. guard   - every listing title goes through guard.check() (AGENTS.md rule 7). Blocked listings are
               dropped and logged; allowed ones keep the cleaned title. Until WP 5A exists, this step is
               skipped and logged once per scan.
  3. dedupe  - against this scan and against leads already in the database. A duplicate is not saved
               again; its new source is merged into `Lead.sources` instead.
  4. rank    - a quick, comparables-free score so the brief has an order before the Appraiser runs:
               the asking price vs the median of similar listings in the same scan, plus freshness.
               This is NOT the valuation (WP 3B does that). Stored in `attributes["scout"]`.
  5. urgent  - 🔥 when the quick discount is big and the listing is fresh or says it must go fast,
               and the guard didn't flag it as a scam or an injection (WP 10A).
  6. save    - new leads are committed; every step is logged as agent "scout".

All arithmetic is plain Python (AGENTS.md rule 5). No LLM is used.
"""
import re
import statistics

from .. import guard
from ..config import DEFAULT_SETTINGS
from ..models import Lead, Setting, db, log
from ..plugins import REGISTRY

AGENT = "scout"

# What makes two listings "similar" for the quick discount. Falls back to the asset type alone.
GROUP_KEYS = {
    "electronics": ("model", "specs"),
    "car": ("make", "model", "year"),
    "bike": ("make", "model", "year"),
    "property": ("area", "bedrooms"),
    "business": ("category",),  # WP 5E
    "other": ("brand", "model"),  # WP 5E
}
MIN_GROUP = 3  # the lead plus at least 2 others, or no quick discount

URGENT_MIN_DISCOUNT_PCT = 25.0
URGENT_MAX_HOURS = 24
SUSPECT_FLAGS = {"scam", "injection", "upfront_payment"}  # WP 10A: guard flags that rule out 🔥 urgent
URGENT_WORDS = ("urgent", "quick sale", "must go", "need gone", "need it gone", "relocating", "leaving uae",
                "leaving the uae", "moving abroad", "price drop", "today only")

FUZZY_PRICE_TOLERANCE = 0.01  # 1 %
FUZZY_TITLE_SIMILARITY = 0.8  # token-set Jaccard


def run_scan(asset_types: list[str]) -> list[Lead]:
    """Called by the 07:00 schedule and by the "Scan now" button. Saves and returns new leads."""
    location = _setting("location", "Dubai")
    wanted = [t for t in asset_types if t in REGISTRY]
    skipped = [t for t in asset_types if t not in REGISTRY]
    log(AGENT, f"Scan started: {', '.join(wanted) or 'nothing to scan'}", location=location,
        asset_types=wanted, no_plugin_yet=skipped)

    fetched = []
    for asset_type in wanted:
        try:
            leads = REGISTRY[asset_type].fetch(location)
        except Exception as exc:  # one broken plug-in must not stop the scan
            log(AGENT, f"Plug-in {asset_type} failed", asset_type=asset_type, error=f"{type(exc).__name__}: {exc}"[:300])
            continue
        fetched.extend(leads)

    checked = _guard_all(fetched)
    new, merged = _dedupe(checked)
    _rank_and_flag(new, pool=checked)  # compare against everything fetched this scan, not only new leads
    new.sort(key=lambda lead: lead.attributes["scout"]["score"], reverse=True)

    for lead in new:
        db.session.add(lead)
    db.session.flush()  # ids for the log
    urgent = [lead for lead in new if lead.urgent]
    for lead in urgent:
        log(AGENT, f"🔥 Urgent lead: {lead.title[:80]}", lead_id=lead.id,
            quick_discount_pct=lead.attributes["scout"]["quick_discount_pct"])
    log(AGENT, f"Scan finished: {len(new)} new leads ({len(urgent)} urgent), {merged} duplicates merged, "
        f"{len(fetched) - len(checked)} blocked", fetched=len(fetched), new=len(new), urgent=len(urgent),
        duplicates=merged, blocked=len(fetched) - len(checked))
    db.session.commit()
    return new


def enabled_asset_types() -> list[str]:
    """The asset types ticked in Settings (all of them by default)."""
    return list(_setting("asset_types", DEFAULT_SETTINGS["asset_types"]))


# ---------- guard ----------

def _guard_all(leads: list[Lead]) -> list[Lead]:
    kept = []
    for lead in leads:
        try:
            result = guard.check(lead.title)
        except NotImplementedError:
            log(AGENT, "Guard not built yet (WP 5A): listing text NOT checked", unguarded=len(leads))
            return leads
        if not result.allowed:
            log(AGENT, f"⚠ Listing blocked by the guard: {', '.join(result.flags) or 'blocked'}",
                asset_type=lead.asset_type, flags=result.flags, reasons=result.reasons,
                source=(lead.sources or [{}])[0].get("name"))
            continue
        if result.flags:
            lead.attributes = {**(lead.attributes or {}), "guard_flags": result.flags}
        lead.title = (result.cleaned_text or lead.title)[:200]
        kept.append(lead)
    return kept


# ---------- dedupe ----------

def _tokens(title: str) -> frozenset:
    return frozenset(re.findall(r"[a-z0-9]+", (title or "").lower()))


def _source_urls(lead: Lead) -> set:
    return {s.get("url") for s in (lead.sources or []) if s.get("url")}


def _same(a: Lead, b: Lead) -> bool:
    if a.asset_type != b.asset_type or (a.currency or "USD") != (b.currency or "USD"):
        return False
    if _source_urls(a) & _source_urls(b):
        return True
    if not b.asking_price or abs(a.asking_price - b.asking_price) > FUZZY_PRICE_TOLERANCE * b.asking_price:
        return False
    ta, tb = _tokens(a.title), _tokens(b.title)
    if not ta or not tb:
        return False
    return len(ta & tb) / len(ta | tb) >= FUZZY_TITLE_SIMILARITY


def _merge_sources(into: Lead, other: Lead) -> bool:
    """Add `other`'s sources to `into`. True if anything new was added."""
    have = list(into.sources or [])
    added = [s for s in (other.sources or []) if s not in have]
    if added:
        into.sources = have + added  # reassign so SQLAlchemy sees the JSON change
    return bool(added)


def _dedupe(leads: list[Lead]) -> tuple[list[Lead], int]:
    existing = Lead.query.filter(Lead.asset_type.in_({lead.asset_type for lead in leads})).all() if leads else []
    new, merged = [], 0
    for lead in leads:
        match = next((old for old in existing if _same(lead, old)), None)
        if match is None:
            match = next((n for n in new if _same(lead, n)), None)
        if match is None:
            new.append(lead)
            continue
        merged += 1
        _merge_sources(match, lead)
    return new, merged


# ---------- rank and urgent ----------

def _group_key(lead: Lead) -> tuple:
    attrs = lead.attributes or {}
    keys = GROUP_KEYS.get(lead.asset_type, ())
    values = tuple(attrs.get(k) for k in keys)
    if not keys or any(v is None for v in values):
        return (lead.asset_type, lead.currency, None)
    return (lead.asset_type, lead.currency, values)


def _rank_and_flag(leads: list[Lead], pool: list[Lead]) -> None:
    groups: dict[tuple, list[Lead]] = {}
    for lead in pool:
        groups.setdefault(_group_key(lead), []).append(lead)

    for lead in leads:
        attrs = dict(lead.attributes or {})
        group = groups.get(_group_key(lead), [lead])
        others = [o.asking_price for o in group if o is not lead and o.asking_price > 0]
        quick_discount = None
        if _group_key(lead)[2] is not None and len(others) + 1 >= MIN_GROUP:
            median = statistics.median(others)
            quick_discount = round((median - lead.asking_price) / median * 100, 1)

        hours = attrs.get("hours_since_listed")
        fresh = isinstance(hours, (int, float)) and hours <= URGENT_MAX_HOURS
        title = (lead.title or "").lower()
        rushed = any(word in title for word in URGENT_WORDS)

        score = max(quick_discount or 0.0, 0.0)
        if fresh:
            score += 10.0 * (1 - hours / URGENT_MAX_HOURS)  # up to +10 for a brand-new listing
        if rushed:
            score += 5.0

        # WP 10A: a listing the guard flagged (scam bait, injection) is never 🔥 urgent: its low price is the bait.
        # Before this, 3 of the 9 urgent leads in the demo scan were planted scams (docs/results.md, 10A).
        suspect = sorted(set(attrs.get("guard_flags") or []) & SUSPECT_FLAGS)
        lead.urgent = bool(quick_discount is not None and quick_discount >= URGENT_MIN_DISCOUNT_PCT and (fresh or rushed)
                           and not suspect)
        attrs["scout"] = {
            "score": round(score, 1),
            "quick_discount_pct": quick_discount,
            "group_size": len(group),
            "fresh": fresh,
            "rushed": rushed,
            **({"not_urgent_because": suspect} if suspect else {}),
        }
        lead.attributes = attrs


def _setting(key: str, default=None):
    row = db.session.get(Setting, key)
    return row.value if row is not None and row.value is not None else default
