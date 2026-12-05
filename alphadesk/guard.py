"""Guard (WP 5A). Runs on ALL incoming text (seller messages, listings, news) before any agent sees it:
removes instructions aimed at the AI, flags scam patterns, masks PII."""
from dataclasses import dataclass, field


@dataclass
class GuardResult:
    allowed: bool
    cleaned_text: str
    flags: list[str] = field(default_factory=list)  # injection | scam | pii
    reasons: list[str] = field(default_factory=list)


def check(text: str) -> GuardResult:
    raise NotImplementedError("WP 5A")
