"""Deal stages (shared base for session 6). One place that changes a deal's stage and logs it, so the
Deals page (6B) can show every deal's history and the Closer (6A) and others move deals the same way.

    found -> contacted -> negotiating -> agreed
                                      -> walked_away
    any open stage -> blocked (a rule or the fund policy stopped it)
"""
from .models import Deal, db, log

STAGES = ("found", "contacted", "negotiating", "agreed", "walked_away", "blocked")
OPEN_STAGES = ("found", "contacted", "negotiating")
FINAL_STAGES = ("agreed", "walked_away", "blocked")
LABELS = {"found": "🔎 Found", "contacted": "✉ Contacted", "negotiating": "💬 Negotiating", "agreed": "🤝 Agreed",
          "walked_away": "🚶 Walked away", "blocked": "⛔ Blocked"}


def set_stage(deal: Deal, stage: str, agent: str, reason: str = "", **data) -> bool:
    """Move a deal to `stage` and log it under `agent` (data: stage, old_stage, plus anything given).
    Returns False (and changes nothing) if the deal is already there or already final. Doesn't commit."""
    if stage not in STAGES:
        raise ValueError(f"Unknown deal stage: {stage}")
    old = deal.stage or "found"
    if old == stage or old in FINAL_STAGES:
        return False
    deal.stage = stage
    log(agent, f"Deal {deal.id}: {LABELS[old]} → {LABELS[stage]}" + (f". {reason}" if reason else ""),
        deal_id=deal.id, stage=stage, old_stage=old, **data)
    return True
