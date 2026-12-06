"""Simulator (WP 4E). Records each suggestion at the live price and tracks it until target, stop or expiry.
Respects the daily loss stop from the fund policy. Nothing is ever really bought.

    record(suggestion)        open a simulated position (called by the Market watcher for every new suggestion)
    update_open_positions()   check every open position against target / stop / expiry, close and log; commits
    update_positions(now)     the same, returns the positions it closed (for pages, tests and the CLI)
    summary(now)              cash, realised / unrealised P&L, win rate, open and closed trades (for pages)
    loss_stop_hit()           True when today's loss reached the fund policy's daily loss stop

Rules (all arithmetic in Python, all money in USD: every watched asset is priced in USD):
  * Entry = the live price, i.e. the latest stored price (market_data.latest_price). If it differs from the
    suggestion's entry, target and stop are moved by the same percentage.
  * Size: every position gets a fixed stake of STAKE_PCT (10%) of the simulator's starting cash ($10,000 of
    $100,000), or whatever cash is left if less. Quantity = stake / entry. Cash = starting cash + realised P&L
    - the stakes of open positions (a sell reserves its stake like a buy). Under MIN_STAKE left: not opened.
  * P&L: buy (price - entry) x quantity; sell (entry - price) x quantity. Suggestion.pnl holds the realised
    P&L of a closed position and the latest mark (unrealised) of an open one, in USD (TEAM_NOTES R23).
  * Daily loss stop (fund policy, 3%): when realised + unrealised P&L of the day (positions opened in the last
    24 h, plus every position still open) is at or below -3% of the starting cash, record() refuses new positions:
    sim_status becomes "blocked", and the reason is logged.
  * Rule engine (WP 5B): each new position is checked with rules.check("sim_trade", ...) (stake in USD). A block,
    or an engine error, refuses it the same way ("blocked", logged with reason "rules"). "Needs approval" opens
    it: a simulated trade moves no money, and the engine logs why it asked.
  * Closing: target hit -> "target_hit", stop hit -> "stopped", expiry reached -> "expired", each at the price
    observed (a price that jumps past the stop closes at that price, not at the stop). Prices are checked in
    date order, so the first level crossed wins. Each close is logged and added to the criterion's results_so_far.
  * Demo clock (SPEC §2, Setting "demo_clock_seconds_per_day", 30 s): a position's age is counted in simulated
    days, so a 5-day suggestion expires 5 x 30 s = 150 s after it opened. Suggestion.expiry keeps the real
    date the watcher gave it; whichever comes first closes the position. A value of 86400 (or 0) = real days.
  * Prices while the demo clock runs: snapshot prices don't move, so until a newer real price is stored the
    simulator REPLAYS the asset's own last N daily moves (N = the expiry in days) from the entry price, one
    move per simulated day: price on day d = entry x P[d] / P[0], where P is the N+1 stored daily prices up to the
    entry date. As soon as a price dated after the entry is stored, the real prices are used instead. Monthly
    prices (copper) are not replayed. Every price shown says which kind it is ("replay" or "live").
  * Positions are stored as simulator Events (data.kind = "open" / "close"): Suggestion has no field for the
    quantity, and models.py is frozen. Recording twice does nothing (the "open" event is the marker).
"""
import math
from datetime import datetime, timedelta, timezone

from .config import DEFAULT_SETTINGS
from .models import Criterion, Event, Setting, Suggestion, db, log, utcnow

AGENT = "simulator"
STAKE_PCT = 10  # % of the starting cash put into each position
MIN_STAKE = 100.0  # USD; less cash than this left -> the position is not opened
REAL_DAY_S = 86_400
CLOSED = ("target_hit", "stopped", "expired")
STATUS_LABELS = {  # words and icons, never colour alone
    "open": "⏳ Open",
    "target_hit": "🎯 Target hit",
    "stopped": "🛑 Stopped out",
    "expired": "⌛ Expired",
    "blocked": "⛔ Not opened",
}


def _now() -> datetime:
    return utcnow()


def _aware(dt: datetime | None) -> datetime | None:
    """SQLite gives naive datetimes back; everything here is UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _setting(key: str, default=None):
    row = db.session.get(Setting, key)
    return row.value if row is not None and row.value is not None else default


def _policy() -> dict:
    return _setting("fund_policy", DEFAULT_SETTINGS["fund_policy"]) or {}


def starting_cash() -> float:
    return float(_policy().get("sim_starting_cash", 100_000))


def seconds_per_day() -> float:
    """Length of one simulated day in seconds (demo clock). 86400 = real time."""
    value = _setting("demo_clock_seconds_per_day", DEFAULT_SETTINGS["demo_clock_seconds_per_day"])
    try:
        value = float(value)
    except (TypeError, ValueError):
        return REAL_DAY_S
    return value if 0 < value < REAL_DAY_S else REAL_DAY_S


def _round_price(value: float, like: float) -> float:
    return round(value, 2 if like >= 10 else 3)


def _side_pnl(side: str, entry: float, price: float, quantity: float) -> float:
    move = price - entry if side == "buy" else entry - price
    return round(move * quantity, 2)


# ---------- positions are kept in the event log ----------

def _sim_events() -> tuple[dict, dict]:
    """suggestion id -> data of its "open" event, and of its "close" event."""
    opens, closes = {}, {}
    for e in Event.query.filter_by(agent=AGENT).order_by(Event.id).all():
        data = e.data or {}
        sid = data.get("suggestion_id")
        if sid is None:
            continue
        if data.get("kind") == "open":
            opens.setdefault(sid, data)
        elif data.get("kind") == "close":
            closes.setdefault(sid, data)
    return opens, closes


def _open_stakes(opens: dict, open_ids: set) -> float:
    return sum(opens[sid]["stake"] for sid in open_ids if sid in opens)


def _realised() -> float:
    total = db.session.query(db.func.coalesce(db.func.sum(Suggestion.pnl), 0.0)).filter(
        Suggestion.sim_status.in_(CLOSED)).scalar()
    return float(total or 0.0)


def day_pnl(now: datetime | None = None) -> float:
    """Realised + unrealised P&L of the day: positions opened in the last 24 h plus every open one (USD).
    Open positions count with their latest mark (Suggestion.pnl, refreshed by update_open_positions)."""
    since = (now or _now()) - timedelta(days=1)
    total = db.session.query(db.func.coalesce(db.func.sum(Suggestion.pnl), 0.0)).filter(
        Suggestion.sim_status != "blocked",
        db.or_(Suggestion.created_at >= since, Suggestion.sim_status == "open")).scalar()
    return round(float(total or 0.0), 2)


def loss_limit() -> float:
    """The daily loss stop in USD, as a negative number (-3% of $100,000 = -3,000)."""
    return -starting_cash() * float(_policy().get("sim_daily_loss_stop_pct", 3)) / 100


def loss_stop_hit(now: datetime | None = None) -> bool:
    return day_pnl(now) <= loss_limit()


# ---------- record ----------

def record(suggestion: Suggestion) -> None:
    """Open a simulated position for a new suggestion at the live price. Doesn't commit. Recording twice does
    nothing. Refused (sim_status "blocked", logged) when the daily loss stop is hit or no cash is left."""
    from .market_data import latest_price

    if suggestion.id is None:
        db.session.add(suggestion)
        db.session.flush()
    opens, _closes = _sim_events()
    if suggestion.id in opens or suggestion.sim_status not in (None, "open"):
        return  # already recorded (or already closed / refused)
    now = _now()
    name = f"{suggestion.side.upper()} {suggestion.asset}"

    if loss_stop_hit(now):
        suggestion.sim_status, suggestion.pnl = "blocked", 0.0
        log(AGENT, f"⛔ Not opened: {name}. Daily loss stop hit (today {day_pnl(now):+,.2f} USD, "
                   f"limit {loss_limit():,.2f})", suggestion_id=suggestion.id, kind="blocked", reason="loss_stop")
        return

    open_ids = {s.id for s in Suggestion.query.filter_by(sim_status="open").all()} - {suggestion.id}
    cash = starting_cash() + _realised() - _open_stakes(opens, open_ids)
    stake = round(min(starting_cash() * STAKE_PCT / 100, cash), 2)
    if stake < MIN_STAKE:
        suggestion.sim_status, suggestion.pnl = "blocked", 0.0
        log(AGENT, f"⛔ Not opened: {name}. Only {cash:,.2f} USD of simulator cash left",
            suggestion_id=suggestion.id, kind="blocked", reason="no_cash", cash=round(cash, 2))
        return

    refused = _rule_refusal(suggestion, stake)  # WP 5B: the rule engine checks every simulated trade
    if refused:
        suggestion.sim_status, suggestion.pnl = "blocked", 0.0
        log(AGENT, f"⛔ Not opened: {name}. {refused}", suggestion_id=suggestion.id, kind="blocked",
            reason="rules", stake=stake)
        return

    live = latest_price(suggestion.asset)
    entry = live.price if live is not None else suggestion.entry
    if live is not None and suggestion.entry and not math.isclose(entry, suggestion.entry):
        ratio = entry / suggestion.entry
        if suggestion.target is not None:
            suggestion.target = _round_price(suggestion.target * ratio, entry)
        if suggestion.stop is not None:
            suggestion.stop = _round_price(suggestion.stop * ratio, entry)
        log(AGENT, f"{suggestion.asset}: live price {entry:,} instead of {suggestion.entry:,}; target and stop moved "
                   "by the same %", suggestion_id=suggestion.id, old_entry=suggestion.entry, entry=entry)
    suggestion.entry = entry
    quantity = round(stake / entry, 6)
    suggestion.sim_status, suggestion.pnl = "open", 0.0
    log(AGENT, f"Opened {name}: {quantity:,.4f} units at {entry:,} ({stake:,.2f} USD). Target {suggestion.target}, "
               f"stop {suggestion.stop}, {_expiry_days(suggestion):g} days",
        suggestion_id=suggestion.id, kind="open", entry=entry, quantity=quantity, stake=stake,
        price_date=live.date.isoformat() if live is not None else None, opened_at=now.isoformat(),
        expiry_days=_expiry_days(suggestion), seconds_per_day=seconds_per_day())


def _rule_refusal(suggestion: Suggestion, stake: float) -> str | None:
    """Why the rule engine refuses this trade, or None. A blocked trade, or an engine error, is refused
    (never trade on an error). "Needs approval" lets it through: a simulated trade moves no real money, and
    the reason is logged by the engine."""
    from . import rules

    payload = {"asset": suggestion.asset, "side": suggestion.side, "stake": stake, "amount": stake, "currency": "USD",
               "asset_type": "markets", "confidence": suggestion.confidence, "suggestion_id": suggestion.id}
    try:
        verdict = rules.check("sim_trade", payload)
    except Exception as exc:  # noqa: BLE001 - a broken engine must not let a trade through
        return f"The rule engine failed ({type(exc).__name__}), so the trade is refused"
    if not getattr(verdict, "allowed", False):
        return "Blocked by the rule engine: " + ("; ".join(verdict.reasons) if verdict and verdict.reasons else "no reason")
    return None


def _expiry_days(s: Suggestion) -> float:
    """The suggestion's life in days (the criterion's expiry_days), from created_at to expiry."""
    if not s.expiry:
        return 5.0
    created = _aware(s.created_at) or _now()
    return max(round((_aware(s.expiry) - created).total_seconds() / REAL_DAY_S, 2), 0.0)


# ---------- prices ----------

def _price_path(s: Suggestion, position: dict, sim_days: float) -> tuple[list[tuple[str, float]], str]:
    """The prices seen since the position opened, oldest first, as (label, price), and their kind.
    Real prices dated after the entry win; otherwise the demo replay; otherwise nothing (price = entry)."""
    from datetime import date

    from .market_data import price_history

    entry_date = date.fromisoformat(position["price_date"]) if position.get("price_date") else None
    history = price_history(s.asset, days=400)
    if entry_date is not None:
        newer = [p for p in history if p.date > entry_date]
        if newer:
            return [(p.date.strftime("%d %b"), p.price) for p in newer], "live"
    if seconds_per_day() >= REAL_DAY_S or entry_date is None:
        return [], "entry"
    window = [p for p in history if p.date <= entry_date]
    if not window or (window[-1].interval or "daily") != "daily":
        return [], "entry"
    n = max(int(math.ceil(position.get("expiry_days") or _expiry_days(s))), 1)
    window = window[-(n + 1):]
    base = window[0].price
    days = min(int(sim_days), len(window) - 1)
    entry = position["entry"]
    return [(f"sim day {d}", _round_price(entry * window[d].price / base, entry)) for d in range(1, days + 1)], "replay"


def _sim_days(position: dict, s: Suggestion, now: datetime) -> float:
    opened = _aware(datetime.fromisoformat(position["opened_at"])) if position.get("opened_at") else _aware(s.created_at)
    return max((now - opened).total_seconds(), 0.0) / seconds_per_day()


def _evaluate(s: Suggestion, position: dict, now: datetime) -> dict:
    """Where an open position stands now: mark, P&L, time left, and the close it should get (if any)."""
    sim_days = _sim_days(position, s, now)
    path, kind = _price_path(s, position, sim_days)
    entry, quantity = position["entry"], position["quantity"]
    close = None
    for label, price in path:
        hit_target = s.target is not None and (price >= s.target if s.side == "buy" else price <= s.target)
        hit_stop = s.stop is not None and (price <= s.stop if s.side == "buy" else price >= s.stop)
        if hit_stop or hit_target:  # both on one price can't happen with stop < entry < target
            close = ("stopped" if hit_stop else "target_hit", price, label)
            break
    mark = path[-1][1] if path else entry
    days_total = position.get("expiry_days") or _expiry_days(s)
    real_expiry = _aware(s.expiry)
    if close is None and (sim_days >= days_total or (real_expiry is not None and now >= real_expiry)):
        close = ("expired", mark, path[-1][0] if path else "entry")
    days_left = max(days_total - sim_days, 0.0)
    return {"mark": mark, "kind": kind, "pnl": _side_pnl(s.side, entry, mark, quantity), "sim_days": sim_days,
            "days_total": days_total, "days_left": days_left, "seconds_left": days_left * seconds_per_day(),
            "close": close}


# ---------- update ----------

def _close(s: Suggestion, position: dict, status: str, price: float, label: str, now: datetime) -> None:
    pnl = _side_pnl(s.side, position["entry"], price, position["quantity"])
    s.sim_status, s.pnl = status, pnl
    log(AGENT, f"{STATUS_LABELS[status]}: {s.side.upper()} {s.asset} closed at {price:,} ({label}), "
               f"P&L {pnl:+,.2f} USD", suggestion_id=s.id, kind="close", status=status, exit=price, pnl=pnl,
        at=label, closed_at=now.isoformat(), user_pick=s.user_pick)
    if s.criterion_id:
        c = db.session.get(Criterion, s.criterion_id)
        if c is not None:  # feeds the Market analyst (6C)
            r = dict(c.results_so_far or {})
            r["wins"] = r.get("wins", 0) + (pnl > 0)
            r["losses"] = r.get("losses", 0) + (pnl < 0)
            r["pnl"] = round(r.get("pnl", 0.0) + pnl, 2)
            r["trades"] = r.get("trades", 0) + 1
            c.results_so_far = r


def update_positions(now: datetime | None = None) -> list[Suggestion]:
    """Check every open position, close the ones that hit target, stop or expiry, and refresh the marks of the
    rest. Open suggestions that were never recorded (made before the simulator existed) are recorded first.
    Returns the closed positions. Doesn't commit."""
    now = now or _now()
    closed = []
    for s in Suggestion.query.filter_by(sim_status="open").order_by(Suggestion.id).all():
        opens, _ = _sim_events()
        if s.id not in opens:
            record(s)
            if s.sim_status != "open":
                continue
            opens, _ = _sim_events()
        position = opens[s.id]
        state = _evaluate(s, position, now)
        if state["close"]:
            status, price, label = state["close"]
            _close(s, position, status, price, label, now)
            closed.append(s)
        else:
            s.pnl = state["pnl"]
    return closed


def update_open_positions() -> None:
    update_positions()
    db.session.commit()


# ---------- for pages ----------

def summary(now: datetime | None = None) -> dict:
    """Everything the Markets page shows about the simulator. Read-only (marks are computed, not saved)."""
    now = now or _now()
    opens, closes = _sim_events()
    suggestions = Suggestion.query.order_by(Suggestion.created_at.desc(), Suggestion.id.desc()).all()
    open_rows, closed_rows, blocked = [], [], []
    by_pick = {key: {"label": label, "count": 0, "pnl": 0.0}
               for key, label in (("take", "✓ Taken"), ("skip", "✗ Skipped"), ("none", "No pick yet"))}
    for s in suggestions:
        position = opens.get(s.id)
        if s.sim_status == "blocked":
            blocked.append(s)
            continue
        if position is None:
            continue
        row = {"s": s, "label": STATUS_LABELS.get(s.sim_status, s.sim_status), "entry": position["entry"],
               "quantity": position["quantity"], "stake": position["stake"]}
        if s.sim_status == "open":
            row.update(_evaluate(s, position, now))
            open_rows.append(row)
        else:
            end = closes.get(s.id, {})
            row.update({"exit": end.get("exit"), "pnl": s.pnl or 0.0, "at": end.get("at"),
                        "closed_at": end.get("closed_at")})
            closed_rows.append(row)
        row["pnl_pct"] = round(row["pnl"] / row["stake"] * 100, 2) if row["stake"] else 0.0
        pick = by_pick[s.user_pick if s.user_pick in ("take", "skip") else "none"]
        pick["count"] += 1
        pick["pnl"] = round(pick["pnl"] + row["pnl"], 2)
    realised = round(sum(r["pnl"] for r in closed_rows), 2)
    unrealised = round(sum(r["pnl"] for r in open_rows), 2)
    wins = sum(1 for r in closed_rows if r["pnl"] > 0)
    losses = sum(1 for r in closed_rows if r["pnl"] < 0)
    start = starting_cash()
    return {
        "starting_cash": start,
        "cash": round(start + realised - sum(r["stake"] for r in open_rows), 2),
        "equity": round(start + realised + unrealised, 2),
        "realised": realised, "unrealised": unrealised, "total_pnl": round(realised + unrealised, 2),
        "wins": wins, "losses": losses, "flat": len(closed_rows) - wins - losses,
        "win_rate": round(wins / len(closed_rows) * 100, 1) if closed_rows else None,
        "open": open_rows, "closed": closed_rows, "blocked": blocked, "by_pick": list(by_pick.values()),
        "day_pnl": day_pnl(now), "loss_limit": round(loss_limit(), 2), "loss_stop_hit": loss_stop_hit(now),
        "seconds_per_day": seconds_per_day(), "demo_clock": seconds_per_day() < REAL_DAY_S,
        "stake_pct": STAKE_PCT, "status_labels": STATUS_LABELS,
    }
