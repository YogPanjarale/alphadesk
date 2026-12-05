"""Reader (WP 3C), quarantined. Turns one raw seller message (already through the guard) into a SellerReply.
No tools, fixed output: an injected instruction has nowhere to go."""
from dataclasses import dataclass, field


@dataclass
class SellerReply:
    accepts: bool = False
    counter_price: float | None = None
    questions: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)  # copied from the guard


def read(cleaned_text: str, flags: list[str]) -> SellerReply:
    raise NotImplementedError("WP 3C")
