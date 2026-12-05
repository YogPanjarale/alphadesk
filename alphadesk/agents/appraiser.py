"""Appraiser (WP 3B). Fair value, discount % and confidence from comparables (knowledge graph + vector DB).
All arithmetic in Python; the LLM may only explain. Can't: act."""
from ..models import Lead, Valuation


def appraise(lead: Lead) -> Valuation:
    raise NotImplementedError("WP 3B")
