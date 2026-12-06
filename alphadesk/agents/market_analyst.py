"""Market analyst (WP 6C). Writes and updates the playbook (what counts as an opportunity)
from simulator results. Reviews daily; changes only when results justify it, and logs why.

    review_playbook() -> list[Criterion]   the new Criterion versions it saved (empty: no change); commits
    criterion_stats() -> list[dict]        the evidence: closed simulated trades per current criterion
    proposals_from_stats(stats) -> list    the changes code derives from the evidence (the mock answer, a hint)
    playbook_history() -> list[dict]       every rule with all its versions and their results (pages, 10D)
    change_log(limit) -> list[Event]       the logged playbook changes, newest first (pages)

How one review works:
  1. Evidence (all numbers in Python): every CLOSED simulated trade (Suggestion.sim_status target_hit / stopped /
     expired) of each current criterion version, with wins, losses, P&L in USD, by asset and side, plus the
     criterion's results_so_far (filled by the simulator, WP 4E). P&L is a synthetic replay in a demo (R28),
     so every reason says "simulated". No closed trades at all -> no LLM call, nothing changes.
  2. The LLM (llm.chat_json) gets that summary and proposes at most MAX_CHANGES changes. It only PICKS: which
     criterion, which action, which threshold key, and writes the reason. It never writes a number: Python
     sets the new value (AGENTS.md rule 5; sized from the evidence since 10E, below). Mock mode answers with
     proposals_from_stats().
  3. Code validates every proposal and drops (and logs) the bad ones:
       - action is one of: tighten | loosen | deactivate | reactivate
       - tighten / loosen: the key must be one of FILTER_KEYS[trigger] (the keys that decide whether the rule
         fires, documented in data/playbook.json); the new value must stay inside its range (RANGES)
       - a written reason of at least MIN_REASON_CHARS characters
       - evidence (closed trades of the CURRENT version, so each version is judged on its own thresholds):
           tighten     >= MIN_TRADES_TIGHTEN (1) closed trade and net P&L < 0. Tightening only means FEWER
                       simulated trades, the cautious direction, so one losing trade is enough.
           loosen      >= MIN_TRADES_CHANGE (3) closed trades, net P&L > 0 and more wins than losses
           deactivate  >= MIN_TRADES_CHANGE (3) closed trades, net P&L < 0 and more losses than wins;
                       or (WP 10E) >= 1 closed trade, net P&L < 0, and NO filter key could have filtered the
                       losing trades within its range (tightening can't help, so switching off is the
                       cautious change). Reactivating still needs MIN_TRADES_CHANGE trades and a profit.
           reactivate  the rule's latest version is inactive, and all its versions together have
                       >= MIN_TRADES_CHANGE closed trades with net P&L > 0
       - one change per rule per review (a "rule" = asset + trigger; the playbook has one of each)
  4. A change is never an edit in place: a new Criterion with version + 1 (new threshold, or active flipped,
     results_so_far starting at zero) and the old version set active=False. Logged as a "change" event with
     criterion_id (old), new_criterion_id, old, new, reason and source (llm or mock): that is the change log.
  LLM failure -> no change, logged. The Market watcher only applies active criteria, so it picks up the new
  version on its next run.

How big a tightening is (WP 10E, R73): Python sizes it from the losing trades' own signals. Each closed trade's
signal is recomputed from the stored prices and the headlines it cited, with the Market watcher's formulas
(trade_signal). The new value is the smallest one, on the key's STEP grid and at least one STEP stricter, that
would have filtered every losing trade of the version, and it must stay inside RANGES. If that would also filter
winning trades worth at least as much as the losses, or no signal is known (e.g. a hand-made trade), it is one
STEP, as before. A key that can't reach the losing signal within its range is rejected for that change.
Before 10E the step was always one STEP, so a 5.0x losing signal against a key capped at 3.0 gave a "learned"
rule that changed nothing (10D).

Mock mode on the snapshot data (R20, R28): crude oil BUY (news_event) is stopped out at sim day 2 and natural
gas SELL expires in profit. The crude oil signal was +4.60%, 5.0x its typical daily move of 0.92%:
confirm_x_vol can't go above 3.0, so the review tightens min_move_pct 0.5 -> 4.75 (the price must already have
moved more than 4.6%, the move that lost). The LLM still only picks the key and writes the reason.
"""
import json
import statistics
from collections import defaultdict

from .. import llm
from ..models import Criterion, Event, Suggestion, db, log

AGENT = "market_analyst"
MAX_CHANGES = 3
MIN_TRADES_TIGHTEN = 1
MIN_TRADES_CHANGE = 3
MIN_REASON_CHARS = 15
MAX_REASON_CHARS = 400
CLOSED = ("target_hit", "stopped", "expired")
ACTIONS = ("tighten", "loosen", "deactivate", "reactivate")

# The threshold keys the analyst may move, per trigger: the ones that decide WHETHER a rule fires.
# Stop, target and expiry shape the trade, not the signal, and the keyword lists are left to people.
# STRICTER: +1 = a higher value makes the rule fire less often, -1 = a lower value does.
FILTER_KEYS = {
    "news_event": ("confirm_x_vol", "min_move_pct", "max_news_age_days"),
    "price_move": ("move_x_vol", "min_move_pct"),
    "gap": ("gap_pct",),
}
STRICTER = {"confirm_x_vol": 1, "min_move_pct": 1, "max_news_age_days": -1, "move_x_vol": 1, "gap_pct": 1}
STEP = {"confirm_x_vol": 0.25, "min_move_pct": 0.25, "max_news_age_days": 1, "move_x_vol": 0.5, "gap_pct": 1.0}
RANGES = {  # (trigger, key) -> (lowest, highest) sane value
    ("news_event", "confirm_x_vol"): (0.5, 3.0),
    ("news_event", "min_move_pct"): (0.25, 5.0),
    ("news_event", "max_news_age_days"): (1, 14),
    ("price_move", "move_x_vol"): (1.5, 6.0),
    ("price_move", "min_move_pct"): (0.5, 10.0),
    ("gap", "gap_pct"): (3.0, 20.0),
}
DEFAULTS = {  # the values the Market watcher assumes when a key is missing
    ("news_event", "confirm_x_vol"): 1.0, ("news_event", "min_move_pct"): 0.5,
    ("news_event", "max_news_age_days"): 2, ("price_move", "move_x_vol"): 3.0,
    ("price_move", "min_move_pct"): 2.0, ("gap", "gap_pct"): 6.0,
}
OUTCOME = {"stopped": "was stopped out", "target_hit": "hit its target", "expired": "expired"}
PRIMARY_KEY = {"news_event": "confirm_x_vol", "price_move": "move_x_vol", "gap": "gap_pct"}


# ---------- evidence ----------

def _empty() -> dict:
    return {"trades": 0, "wins": 0, "losses": 0, "flat": 0, "pnl": 0.0}


def _add(r: dict, pnl: float) -> None:
    r["trades"] += 1
    r["wins"] += pnl > 0
    r["losses"] += pnl < 0
    r["flat"] += pnl == 0
    r["pnl"] = round(r["pnl"] + pnl, 2)


def _lineages() -> dict:
    """(asset, trigger) -> its versions, oldest first. The playbook holds one rule per asset and trigger."""
    rules = defaultdict(list)
    for c in Criterion.query.order_by(Criterion.version, Criterion.id).all():
        rules[(c.asset, c.trigger)].append(c)
    return rules


def _closes() -> dict:
    """suggestion id -> data of the simulator's "close" event (where and how it closed)."""
    found = {}
    for e in Event.query.filter_by(agent="simulator").order_by(Event.id).all():
        data = e.data or {}
        if data.get("kind") == "close" and data.get("suggestion_id") is not None:
            found.setdefault(data["suggestion_id"], data)
    return found


def trade_signal(s: Suggestion, trigger: str | None = None) -> dict:
    """WP 10E: how strong the suggestion's signal was, in the units of each filter key of its rule, recomputed
    in Python from the stored prices up to the price point it cited and from the headlines it cited (not the
    ones vector search added). The Market watcher's formulas: vol = median absolute move over VOL_WINDOW
    periods; a news_event fires when the move in the headline's direction >= max(confirm_x_vol x vol,
    min_move_pct) and a headline is at most max_news_age_days old. {} when the price point is unknown.
    Values are rounded to 4 decimals (the watcher's own inputs are rounded to 2)."""
    from ..market_data import NewsItem, PricePoint, price_history
    from .market_watcher import VOL_WINDOW

    if trigger is None:
        c = db.session.get(Criterion, s.criterion_id) if s.criterion_id else None
        trigger = c.trigger if c is not None else None
    refs = [str(c.get("citation") or "") for c in (s.citations or []) if isinstance(c, dict)]
    price_ref = next((r for r in refs if r.startswith("price:")), None)
    try:
        point = db.session.get(PricePoint, int(price_ref.split(":", 1)[1])) if price_ref else None
    except ValueError:
        point = None
    if point is None or trigger not in FILTER_KEYS:
        return {}
    history = [p for p in price_history(s.asset, days=100_000) if p.date <= point.date][-(VOL_WINDOW + 1):]
    if len(history) < 3:
        return {}
    prices = [p.price for p in history]
    moves = [(prices[i] / prices[i - 1] - 1) * 100 if prices[i - 1] else 0.0 for i in range(1, len(prices))]
    move = round(moves[-1], 2)
    vol = round(statistics.median(abs(m) for m in moves) or 0.1, 2)
    average = statistics.mean(prices[:-1])
    gap = round((prices[-1] / average - 1) * 100 if average else 0.0, 2)
    out = {"date": point.date.isoformat(), "move_pct": move, "vol_pct": vol, "gap_pct": gap, "values": {}}
    if trigger == "news_event":
        directed = move if s.side == "buy" else -move  # the move in the headlines' direction
        out["values"] = {"confirm_x_vol": directed / vol, "min_move_pct": directed}
        ages = []
        for c in s.citations or []:
            ref = str((c or {}).get("citation") or "") if isinstance(c, dict) else ""
            if ref.startswith("news:") and not c.get("via"):
                item = db.session.get(NewsItem, int(ref.split(":", 1)[1])) if ref[5:].isdigit() else None
                if item is not None and item.published_at is not None:
                    ages.append((point.date - item.published_at.date()).days)
        if ages:
            out["values"]["max_news_age_days"] = min(ages)  # the rule fires while the youngest headline counts
    elif trigger == "price_move":
        out["values"] = {"move_x_vol": abs(move) / vol, "min_move_pct": abs(move)}
    elif trigger == "gap":
        out["values"] = {"gap_pct": abs(gap)}
    out["values"] = {k: round(v, 4) for k, v in out["values"].items()}
    return out


def _results_by_criterion() -> dict:
    """criterion id -> totals and per-(asset, side) totals of its closed simulated trades, and the trades
    (with their signal, WP 10E)."""
    closes = _closes()
    triggers = {c.id: c.trigger for c in Criterion.query.all()}
    out = defaultdict(lambda: {"total": _empty(), "by": defaultdict(_empty), "closed": []})
    rows = Suggestion.query.filter(Suggestion.sim_status.in_(CLOSED), Suggestion.criterion_id.isnot(None)) \
        .order_by(Suggestion.id).all()
    for s in rows:
        pnl = float(s.pnl or 0.0)
        r = out[s.criterion_id]
        _add(r["total"], pnl)
        _add(r["by"][(s.asset, s.side)], pnl)
        end = closes.get(s.id, {})
        r["closed"].append({"suggestion_id": s.id, "asset": s.asset, "side": s.side, "status": s.sim_status,
                            "pnl": round(pnl, 2), "at": end.get("at"),
                            "signal": trade_signal(s, triggers.get(s.criterion_id)).get("values") or {}})
    return out


def _filtered(key: str, value, signal) -> bool:
    """Would the rule with `key` set to `value` NOT have fired on this signal?"""
    return value > signal if STRICTER[key] > 0 else value < signal


def tighten_value(trigger: str, key: str, old, trades: list[dict]) -> dict:
    """WP 10E: Python sizes a tightening from the evidence. `trades` are the version's closed trades with their
    `signal` values. Returns {"new": value or None, "needed": value or None, "sized": bool, "why": str}:
      * losing trades with a known signal for `key`: the smallest value on old's STEP grid, at least one STEP
        stricter, that filters all of them ("needed"). If it is outside RANGES, new = None (this key can't
        filter the loss). If it would also filter winning trades worth as much as the losses, one STEP instead;
      * no known signal: one STEP (the pre-10E rule), None if outside RANGES."""
    low, high = RANGES[(trigger, key)]
    direction = STRICTER[key]
    step = STEP[key]

    def at(k):
        value = old + direction * step * k
        return int(value) if isinstance(step, int) else round(float(value), 2)

    one = at(1)
    one = one if low <= one <= high else None
    known = [t for t in trades if isinstance((t.get("signal") or {}).get(key), (int, float))]
    losing = [t for t in known if t["pnl"] < 0]
    if not losing:
        return {"new": one, "needed": None, "sized": False, "why": "no losing trade with a known signal: one step"}
    k = 1
    while True:
        value = at(k)
        if not low <= value <= high:
            return {"new": None, "needed": None, "sized": False,
                    "why": f"no value of {key} within {low}–{high} would have filtered the losing trade"
                           f"{'s' if len(losing) > 1 else ''}"}
        if all(_filtered(key, value, t["signal"][key]) for t in losing):
            break
        k += 1
    cost = sum(t["pnl"] for t in known if _filtered(key, value, t["signal"][key]))
    if cost >= 0:  # it would give up at least as much won as it saves: too blunt, take one step only
        return {"new": one, "needed": value, "sized": False,
                "why": f"{key} {value} would also filter winning trades: one step"}
    return {"new": value, "needed": value, "sized": True,
            "why": f"the smallest value that would have filtered the losing trade{'s' if len(losing) > 1 else ''}"}


def _tighten_options(st: dict) -> dict:
    """key -> what tighten_value gives, for every filter key of the rule (shown to the LLM, used by the mock)."""
    trades = st.get("version_trades") or []
    return {k: tighten_value(st["trigger"], k, st["filters"][k], trades) for k in FILTER_KEYS.get(st["trigger"], ())
            if isinstance(st["filters"].get(k), (int, float)) and not isinstance(st["filters"].get(k), bool)}


def _cannot_filter(st: dict) -> bool:
    """WP 10E: the version lost money and no filter key could have filtered its losing trades within its range."""
    losing = [t for t in st.get("version_trades") or [] if t["pnl"] < 0]
    if not losing or not all(t.get("signal") for t in losing):
        return False
    options = _tighten_options(st)
    return bool(options) and all(o["new"] is None or not o["sized"] for o in options.values())


def _stat(c: Criterion, results: dict, versions: list[Criterion]) -> dict:
    r = results.get(c.id) or {"total": _empty(), "by": {}, "closed": []}
    rule_total = _empty()
    for v in versions:
        for trade in (results.get(v.id) or {}).get("closed", []):
            _add(rule_total, trade["pnl"])
    t = c.threshold or {}
    st = {
        "criterion_id": c.id, "asset": c.asset, "trigger": c.trigger, "version": c.version, "active": bool(c.active),
        "filters": {k: t.get(k, DEFAULTS[(c.trigger, k)]) for k in FILTER_KEYS.get(c.trigger, ())},
        **r["total"],
        "by_asset_side": [{"asset": a, "side": s, **v} for (a, s), v in sorted(r["by"].items())],
        "closed_trades": r["closed"][-10:],
        "results_so_far": dict(c.results_so_far or {}),
        "all_versions": {"versions": len(versions), **rule_total},
        "version_trades": r["closed"],  # internal (every closed trade of this version); not sent to the LLM
    }
    # WP 10E: what a tightening of each key would be, sized by Python from the losing trades' signals
    st["tighten_options"] = _tighten_options(st)
    st["tightening_cannot_filter"] = _cannot_filter(st)
    return st


def criterion_stats() -> list[dict]:
    """The evidence for the latest version of every rule (active or not), by criterion id."""
    results = _results_by_criterion()
    return [_stat(versions[-1], results, versions) for versions in _lineages().values()]


# ---------- proposals ----------

def _evidence_text(st: dict) -> str:
    return (f"{st['trades']} closed simulated trade{'s' if st['trades'] != 1 else ''} under v{st['version']}: "
            f"{st['wins']} won, {st['losses']} lost, P&L {st['pnl']:+,.2f} USD")


def proposals_from_stats(stats: list[dict]) -> list[dict]:
    """The changes code derives from the evidence: the mock answer, and a hint for the LLM. Conservative: it
    deactivates a clearly losing rule, tightens a rule that lost, and never loosens."""
    out = []
    for st in sorted(stats, key=lambda x: x["pnl"]):
        if not st["active"] or st["pnl"] >= 0:
            continue
        losing = [t for t in st["closed_trades"] if t["pnl"] < 0]
        example = losing[-1] if losing else None
        what = (f"{example['side'].upper()} {example['asset']} {OUTCOME.get(example['status'], example['status'])}"
                f"{' at ' + example['at'] if example and example.get('at') else ''} ({example['pnl']:+,.2f} USD). "
                if example else "")
        primary = PRIMARY_KEY.get(st["trigger"])
        options = st.get("tighten_options") or {}
        signal = (example or {}).get("signal") or {}
        sized = [k for k in ([primary] if primary else []) + list(FILTER_KEYS.get(st["trigger"], ()))
                 if (options.get(k) or {}).get("sized")]
        if st["trades"] >= MIN_TRADES_CHANGE and st["losses"] > st["wins"]:
            out.append({"criterion_id": st["criterion_id"], "action": "deactivate", "key": None,
                        "reason": f"{what}This rule loses more often than it wins in the simulator; switch it off."})
        elif st["trades"] >= MIN_TRADES_TIGHTEN and sized:  # WP 10E: a tightening that would have filtered it
            key = sized[0]
            if key == primary:
                why = (f"The losing signal was {key} {_num(signal.get(key))}: ask for more than that before "
                       "suggesting this trade again.")
            else:
                why = (f"The losing signal was {primary} {_num(signal.get(primary))}, above the most this rule may "
                       f"ask ({_num(RANGES[(st['trigger'], primary)][1])}), so ask for {key} "
                       f"{'above' if STRICTER[key] > 0 else 'below'} {_num(signal.get(key))} instead.")
            out.append({"criterion_id": st["criterion_id"], "action": "tighten", "key": key, "reason": what + why})
        elif st["trades"] >= MIN_TRADES_TIGHTEN and st.get("tightening_cannot_filter"):
            out.append({"criterion_id": st["criterion_id"], "action": "deactivate", "key": None,
                        "reason": f"{what}No allowed value of any filter would have stopped this losing signal; "
                                  "switch the rule off until a person reviews it."})
        elif st["trades"] >= MIN_TRADES_TIGHTEN:
            if primary is None:
                continue
            out.append({"criterion_id": st["criterion_id"], "action": "tighten", "key": primary,
                        "reason": f"{what}Ask for a stronger signal before suggesting this trade again."})
        if len(out) >= MAX_CHANGES:
            break
    return out


def _num(v) -> str:
    """A signal or threshold for a reason: 5.0 -> "5", 4.6 -> "4.6", 1.2345 -> "1.23"."""
    return "?" if not isinstance(v, (int, float)) else f"{round(float(v), 2):g}"


def _new_value(key: str, old, action: str):
    """Python sets the number: one STEP in the stricter (tighten) or looser (loosen) direction."""
    direction = STRICTER[key] * (1 if action == "tighten" else -1)
    value = old + direction * STEP[key]
    return int(value) if isinstance(STEP[key], int) else round(float(value), 2)


def _check(p, by_id: dict, seen: set) -> tuple[dict | None, str | None]:
    """A validated change, or why the proposal is rejected."""
    if not isinstance(p, dict):
        return None, "not an object"
    try:
        cid = int(p.get("criterion_id"))
    except (TypeError, ValueError):
        return None, "criterion_id must be a number"
    st = by_id.get(cid)
    if st is None:
        return None, f"#{cid} is not the current version of a playbook rule"
    rule = (st["asset"], st["trigger"])
    if rule in seen:
        return None, f"#{cid}: only one change per rule per review"
    action = p.get("action")
    if action not in ACTIONS:
        return None, f"#{cid}: unknown action {action!r}"
    reason = " ".join(str(p.get("reason") or "").split())[:MAX_REASON_CHARS]
    if len(reason) < MIN_REASON_CHARS:
        return None, f"#{cid}: a written reason is required"
    trades, pnl = st["trades"], st["pnl"]

    if action == "reactivate":
        total = st["all_versions"]
        if st["active"]:
            return None, f"#{cid} is already active"
        if total["trades"] < MIN_TRADES_CHANGE or total["pnl"] <= 0:
            return None, (f"#{cid}: reactivating needs >= {MIN_TRADES_CHANGE} closed trades over all versions "
                          f"with a profit (has {total['trades']}, {total['pnl']:+,.2f} USD)")
        return {"st": st, "action": action, "reason": reason, "active": True, "threshold": None}, None
    if not st["active"]:
        return None, f"#{cid} is not active"
    if action == "deactivate":
        clear_loser = trades >= MIN_TRADES_CHANGE and pnl < 0 and st["losses"] > st["wins"]
        # WP 10E (R73): one losing trade is enough to switch off when no allowed tightening could have filtered it
        unfilterable = trades >= MIN_TRADES_TIGHTEN and pnl < 0 and st.get("tightening_cannot_filter")
        if not (clear_loser or unfilterable):
            return None, (f"#{cid}: deactivating needs >= {MIN_TRADES_CHANGE} closed trades, a loss and more "
                          f"losses than wins, or a loss that no allowed tightening could have filtered "
                          f"(has {trades}, {st['wins']}W/{st['losses']}L, {pnl:+,.2f} USD)")
        return {"st": st, "action": action, "reason": reason, "active": False, "threshold": None}, None

    key = p.get("key")
    if key not in FILTER_KEYS.get(st["trigger"], ()):
        return None, f"#{cid}: {key!r} is not a threshold the analyst may change for {st['trigger']}"
    if action == "tighten" and (trades < MIN_TRADES_TIGHTEN or pnl >= 0):
        return None, (f"#{cid}: tightening needs >= {MIN_TRADES_TIGHTEN} closed trade and a loss "
                      f"(has {trades}, {pnl:+,.2f} USD)")
    if action == "loosen" and (trades < MIN_TRADES_CHANGE or pnl <= 0 or st["wins"] <= st["losses"]):
        return None, (f"#{cid}: loosening needs >= {MIN_TRADES_CHANGE} closed trades, a profit and more wins "
                      f"than losses (has {trades}, {st['wins']}W/{st['losses']}L, {pnl:+,.2f} USD)")
    old = st["filters"][key]
    if not isinstance(old, (int, float)) or isinstance(old, bool):
        return None, f"#{cid}: {key} is not a number"
    low, high = RANGES[(st["trigger"], key)]
    if action == "tighten":  # WP 10E: sized from the losing trades' signals (tighten_value)
        option = (st.get("tighten_options") or {}).get(key) or tighten_value(st["trigger"], key, old, [])
        new = option["new"]
        if new is None:
            return None, (f"#{cid}: tightening {key} from {old} is outside the sane range {low}–{high}: "
                          f"{option['why']}")
    else:
        new = _new_value(key, old, action)
        if not low <= new <= high:
            return None, f"#{cid}: {key} {old} -> {new} is outside the sane range {low}–{high}"
    return {"st": st, "action": action, "reason": reason, "active": True, "key": key, "old": old, "new": new}, None


# ---------- applying ----------

def _apply(change: dict, source: str) -> Criterion:
    """Save the change as a new version (version + 1) and retire the old one. Never edits a rule in place."""
    st = change["st"]
    old = db.session.get(Criterion, st["criterion_id"])
    threshold = dict(old.threshold or {})
    if change.get("key"):
        threshold[change["key"]] = change["new"]
    if change["action"] == "tighten" or change["action"] == "loosen":
        what = f"{change['key']} {change['old']} → {change['new']}"
        old_values, new_values = {change["key"]: change["old"]}, {change["key"]: change["new"]}
    else:
        what = "switched off" if change["action"] == "deactivate" else "switched back on"
        old_values, new_values = {"active": bool(old.active)}, {"active": change["active"]}
    reason = f"{change['reason']} Evidence: {_evidence_text(st)} (simulated replay, not real trades)."
    new = Criterion(asset=old.asset, trigger=old.trigger, threshold=threshold, version=(old.version or 1) + 1,
                    reason=reason, results_so_far={"wins": 0, "losses": 0, "pnl": 0.0, "trades": 0},
                    active=change["active"])
    old.active = False
    db.session.add(new)
    db.session.flush()
    log(AGENT, f"Playbook change ({change['action']}): {old.asset} {old.trigger.replace('_', ' ')} "
               f"v{old.version} → v{new.version}, {what}. {reason}",
        kind="change", action=change["action"], criterion_id=old.id, new_criterion_id=new.id,
        asset=old.asset, trigger=old.trigger, old_version=old.version, new_version=new.version,
        old=old_values, new=new_values, reason=reason, source=source,
        evidence={**{k: st[k] for k in ("trades", "wins", "losses", "flat", "pnl")},
                  # WP 10E: the losing trades' signals the change was sized from, and each key's allowed range
                  "losing_signals": [{"asset": t["asset"], "side": t["side"], "pnl": t["pnl"], **(t.get("signal") or {})}
                                     for t in st.get("version_trades") or [] if t["pnl"] < 0],
                  "ranges": {k: list(RANGES[(old.trigger, k)]) for k in FILTER_KEYS.get(old.trigger, ())}},
        by_asset_side=st["by_asset_side"])
    return new


SYSTEM = f"""You are the Market analyst of a fund's trading desk. You review how the playbook's rules did in the
SIMULATOR (simulated trades only, nothing real) and propose at most {MAX_CHANGES} changes, or none.
Actions:
  "tighten"     ask for a stronger signal (the rule fires less often): needs a losing record
  "loosen"      accept a weaker signal (fires more often): needs >= {MIN_TRADES_CHANGE} trades, a profit, more wins
  "deactivate"  switch a rule off: needs >= {MIN_TRADES_CHANGE} trades, a loss, more losses than wins (or see below)
  "reactivate"  switch an inactive rule back on: needs >= {MIN_TRADES_CHANGE} trades over all versions, a profit
For tighten / loosen pick ONE "key" from the rule's "filters". Do not give a number: the code sets it. A loosening
moves one fixed step. A tightening is sized from the losing trades' signals: "tighten_options" shows, per key, the
value the code would set ("new"; null = no value in that key's range would have filtered the loss, so don't pick
it). If "tightening_cannot_filter" is true, no key can, and "deactivate" is allowed after one losing trade.
Thin evidence (one or two trades) only justifies tightening or that deactivation. Prefer no change to a guess.
Write a short "reason" in plain English that names the trades that justify it.
Return JSON: {{"changes": [{{"criterion_id": <int>, "action": "...", "key": "<filter key or null>",
"reason": "..."}}]}}"""


def _shape(data):
    changes = data.get("changes")
    if not isinstance(changes, list):
        return "changes must be a list"
    if len(changes) > MAX_CHANGES:
        return f"at most {MAX_CHANGES} changes"
    return None


def review_playbook() -> list[Criterion]:
    stats = criterion_stats()
    if not any(st["trades"] or st["all_versions"]["trades"] for st in stats):
        log(AGENT, "Playbook review: no closed simulated trades yet, nothing to judge", kind="review", changes=0)
        db.session.commit()
        return []

    hint = proposals_from_stats(stats)
    source = "mock" if llm.is_mock() else "llm"
    shown = [{k: v for k, v in st.items() if k != "version_trades"} for st in stats]
    user = json.dumps({"rules": shown, "code_suggests": hint}, default=str)
    data = llm.chat_json(SYSTEM, user, required=("changes",), mock={"changes": hint},
                         fallback={"changes": []}, agent=AGENT, validate=_shape, temperature=0.2, max_tokens=600)
    if data.get("_fallback"):
        log(AGENT, "Playbook review: the LLM's answer was unusable, so the playbook is unchanged",
            kind="review", changes=0, source=source, failed=True)
        db.session.commit()
        return []

    by_id = {st["criterion_id"]: st for st in stats}
    seen, made = set(), []
    for p in data["changes"][:MAX_CHANGES]:
        change, problem = _check(p, by_id, seen)
        if problem:
            log(AGENT, f"Proposal rejected: {problem}", kind="rejected", proposal=p, source=source,
                criterion_id=p.get("criterion_id") if isinstance(p, dict) else None)
            continue
        seen.add((change["st"]["asset"], change["st"]["trigger"]))
        made.append(_apply(change, source))
    closed = sum(st["trades"] for st in stats)
    log(AGENT, f"Playbook review done: {len(made)} change{'' if len(made) == 1 else 's'} from {closed} closed "
               f"simulated trade{'' if closed == 1 else 's'} ({source})",
        kind="review", changes=len(made), new_criteria=[c.id for c in made], source=source)
    db.session.commit()
    return made


# ---------- for pages and 10D ----------

def change_log(limit: int = 20) -> list[Event]:
    events = Event.query.filter_by(agent=AGENT).order_by(Event.id.desc()).all()
    return [e for e in events if (e.data or {}).get("kind") == "change"][:limit]


def playbook_history() -> list[dict]:
    """Every rule with all its versions, newest version first, and each version's simulated results."""
    results = _results_by_criterion()
    rules = []
    for (asset, trigger), versions in _lineages().items():
        rows = []
        for v in reversed(versions):
            total = (results.get(v.id) or {}).get("total") or _empty()
            rows.append({"c": v, **total,
                         "filters": {k: (v.threshold or {}).get(k, DEFAULTS[(trigger, k)])
                                     for k in FILTER_KEYS.get(trigger, ())}})
        rules.append({"asset": asset, "trigger": trigger, "current": rows[0], "versions": rows,
                      "active": any(r["c"].active for r in rows)})
    rules.sort(key=lambda r: r["versions"][-1]["c"].id)
    return rules
