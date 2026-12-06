"""Money helpers shared by both sides (WP 3C). Plain code, no secrets: the buyer agents (Closer, Reader)
and the Seller Sim personas both use it, so it must never import either of them.

    fmt(900, "USD") -> "$900"        fmt(620000, "AED") -> "AED 620,000"
    amounts("Would you take $1,200 or 950k AED?") -> [1200.0, 950000.0]
    step_for(price) -> a natural rounding step; round_up / round_down use it
"""
import math
import re

_MONEY = re.compile(
    r"(?:(?P<cur1>AED|USD|US\$|\$|Dhs?\.?)\s?(?P<num1>\d[\d,]*(?:\.\d+)?)\s*(?P<k1>[kK]\b)?)"
    r"|(?:(?P<num2>\d[\d,]*(?:\.\d+)?)\s*(?P<k2>[kK]\b)?\s?(?P<cur2>AED|USD|dirhams?|dollars?)\b)",
    re.IGNORECASE,
)


def amounts(text: str) -> list[float]:
    """Money amounts in a text, in order. A number needs a currency to count ('$900', 'AED 900',
    '900 dollars'): '1,200 km' and '2022' are not prices."""
    return [value for value, _start, _end in amount_spans(text)]


def amount_spans(text: str) -> list[tuple[float, int, int]]:
    """Like amounts(), with where each amount is in the text: [(value, start, end)]."""
    found = []
    for m in _MONEY.finditer(text or ""):
        value = float((m.group("num1") or m.group("num2")).replace(",", ""))
        if m.group("k1") or m.group("k2"):
            value *= 1000
        found.append((value, m.start(), m.end()))
    return found


# The UAE dirham is pegged to the US dollar, so the rate is a constant (decision D1). No live FX feed.
AED_PER_USD = 3.6725
_PER_USD = {"USD": 1.0, "AED": AED_PER_USD}


def convert(amount: float | None, from_currency: str | None, to_currency: str | None) -> float | None:
    """Convert between USD and AED at the peg. None stays None; a missing currency means "already in
    to_currency". Raises ValueError for any other currency."""
    if amount is None:
        return None
    src, dst = (from_currency or to_currency or "USD").upper(), (to_currency or from_currency or "USD").upper()
    if src == dst:
        return float(amount)
    if src not in _PER_USD or dst not in _PER_USD:
        raise ValueError(f"Unsupported currency: {src if src not in _PER_USD else dst}")
    return float(amount) / _PER_USD[src] * _PER_USD[dst]


def fmt(price: float, currency: str) -> str:
    return f"${price:,.0f}" if currency == "USD" else f"{currency} {price:,.0f}"


def step_for(value: float) -> float:
    """$5 steps under 1,000; 10 under 10,000; 500 under 100,000; 1,000 above (cars, flats)."""
    return 5 if value < 1_000 else 10 if value < 10_000 else 500 if value < 100_000 else 1_000


def round_up(value: float) -> float:
    step = step_for(value)
    return float(math.ceil(value / step) * step)


def round_down(value: float) -> float:
    step = step_for(value)
    return float(math.floor(value / step) * step)
