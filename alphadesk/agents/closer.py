"""Closer (WP 3C, 6A). Negotiates through the message channel: opening message, counters, follow-ups, walk away.
Sees only SellerReply summaries, never raw seller text. Offers are clamped in code to deal.walk_away_price.
Messages are created as drafts; the trust level decides whether they wait for approval."""
from ..models import Deal, Message
from .reader import SellerReply


def opening_message(deal: Deal) -> Message:
    raise NotImplementedError("WP 3C")


def next_message(deal: Deal, reply: SellerReply) -> Message | None:
    """Counter, accept, follow up, or None to walk away."""
    raise NotImplementedError("WP 6A")
