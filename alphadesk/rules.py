"""Rule engine (WP 5B). Plain code: checks every message, deal and simulated trade against the active
rules and the fund policy. The Risk agent writes rules; it never enforces them."""
from dataclasses import dataclass, field


@dataclass
class Verdict:
    allowed: bool
    needs_approval: bool = False
    reasons: list[str] = field(default_factory=list)


def check(action: str, payload: dict) -> Verdict:
    """action: "send_message" | "pursue_deal" | "agree_price" | "sim_trade"."""
    raise NotImplementedError("WP 5B")
