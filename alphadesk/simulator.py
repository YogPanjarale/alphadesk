"""Simulator (WP 4E). Records each suggestion at the live price and tracks it until target, stop or expiry.
Respects the daily loss stop from the fund policy. Nothing is ever really bought."""
from .models import Suggestion


def record(suggestion: Suggestion) -> None:
    raise NotImplementedError("WP 4E")


def update_open_positions() -> None:
    raise NotImplementedError("WP 4E")
