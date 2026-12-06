"""Display helpers for the templates (WP 11A). Registered as Jinja filters in fund/__init__.py, so the fund
pages and the Seller Sim share them. Display only: nothing here changes data or touches agent logic.

    {{ e.ts|localtime }}                 stored UTC -> the server's local time, "07 Dec 14:05" (R54)
    {{ e.ts|localtime("%H:%M") }}        any strftime format
    {{ 1250|money("USD") }}              "$1,250"; {{ 540000|money("AED") }} -> "AED 540,000"; None -> "—"
    {{ "upfront_payment"|words }}        "upfront payment" (snake_case flags and keys in plain words)
    {{ "natural gas"|asset_name }}       "Natural gas"
"""
from datetime import date, datetime, timezone

from .. import money as money_mod

DEFAULT_TIME_FORMAT = "%d %b %H:%M"


def to_local(ts):
    """A stored time in the server's local time zone. The database keeps naive UTC (models.utcnow, SQLite
    drops the zone), so a naive datetime is read as UTC; an aware one is converted. Dates and None pass
    through unchanged. The dashboard and the Deals pages already use the same rule (dashboard.local_time)."""
    if ts is None or not isinstance(ts, datetime):
        return ts
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone()


def localtime(ts, fmt: str = DEFAULT_TIME_FORMAT) -> str:
    """Format a stored time in local time; "" for None. Strings (ISO times from JSON) are parsed first."""
    if ts is None or ts == "":
        return ""
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return ts
    if isinstance(ts, datetime):
        return to_local(ts).strftime(fmt)
    if isinstance(ts, date):
        return ts.strftime(fmt)
    return str(ts)


def tz_label(now: datetime | None = None) -> str:
    """The local zone as an offset, e.g. "UTC+04:00", for the "times are local" note in the layouts."""
    offset = (now or datetime.now()).astimezone().strftime("%z") or "+0000"
    return f"UTC{offset[:3]}:{offset[3:]}"


def money(value, currency: str | None = "USD", decimals: int = 0) -> str:
    """An amount with its currency and thousands separators: "$1,250", "AED 540,000". None -> "—"."""
    if value is None or value == "":
        return "—"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    currency = (currency or "USD").upper()
    if decimals:
        sign = "-" if value < 0 else ""
        number = f"{abs(value):,.{decimals}f}"
        return f"{sign}${number}" if currency == "USD" else f"{currency} {sign}{number}"
    if value < 0:
        return "-" + money_mod.fmt(-value, currency)
    return money_mod.fmt(value, currency)


def words(value) -> str:
    """snake_case in plain words: "upfront_payment" -> "upfront payment". Lists are joined with ", "."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return ", ".join(words(v) for v in value)
    return str(value).replace("_", " ")


def asset_name(value) -> str:
    """A market asset as a name: "natural gas" -> "Natural gas", "crude oil" -> "Crude oil"."""
    text = words(value).strip()
    return text[:1].upper() + text[1:] if text else ""


def startingwith(value, prefix) -> bool:
    """Jinja test: the text starts with `prefix` ({{ messages|select("startingwith", "Risk review") }})."""
    return isinstance(value, str) and value.startswith(prefix)


TESTS = {"startingwith": startingwith}
FILTERS = {"localtime": localtime, "money": money, "words": words, "asset_name": asset_name}
