"""WP 10E: fix what the evaluation exposed.

1. R73 (10D): the Market analyst's one-step tightening couldn't filter the trade it learned from. Python now sizes a
   tightening from the losing trade's own signal (market_analyst.tighten_value), or switches the rule off when no
   allowed value could filter it.
2. 10B: the Ghoster's deals took up to 11 messages naming a price. Follow-ups are now nudges with no amount, and the
   Seller Sim reads the offer that stands from earlier in the thread.
"""
from alphadesk import eval10d
from alphadesk.agents import market_analyst as ma
from alphadesk.evaluation import closer_eval, closer_scenarios


def trade(pnl, **signal):
    return {"pnl": pnl, "signal": signal}


# ---------- 1. sized tightening ----------

def test_tightening_is_sized_to_filter_the_losing_signal():
    out = ma.tighten_value("news_event", "min_move_pct", 0.5, [trade(-273.15, min_move_pct=4.6)])
    assert out == {"new": 4.75, "needed": 4.75, "sized": True,
                   "why": "the smallest value that would have filtered the losing trade"}


def test_a_key_that_cannot_reach_the_signal_is_refused():
    out = ma.tighten_value("news_event", "confirm_x_vol", 1.0, [trade(-273.15, confirm_x_vol=5.0)])
    assert out["new"] is None and "no value of confirm_x_vol" in out["why"]


def test_no_known_signal_means_one_step_as_before():
    out = ma.tighten_value("news_event", "confirm_x_vol", 1.0, [{"pnl": -10, "signal": {}}])
    assert (out["new"], out["sized"]) == (1.25, False)


def test_a_tightening_that_would_cost_more_winners_than_it_saves_takes_one_step():
    trades = [trade(-100, min_move_pct=2.0), trade(+500, min_move_pct=1.5)]
    out = ma.tighten_value("news_event", "min_move_pct", 0.5, trades)
    assert out["needed"] == 2.25 and (out["new"], out["sized"]) == (0.75, False)


def test_unfilterable_loss_lets_the_analyst_switch_the_rule_off():
    st = {"criterion_id": 7, "asset": "all", "trigger": "gap", "active": True, "trades": 1, "wins": 0, "losses": 1,
          "pnl": -50.0, "filters": {"gap_pct": 6.0},
          "closed_trades": [{"asset": "gold", "side": "sell", "status": "stopped", "pnl": -50.0, "at": None,
                             "signal": {"gap_pct": 25.0}}]}
    st["version_trades"] = st["closed_trades"]
    st["tighten_options"] = ma._tighten_options(st)
    st["tightening_cannot_filter"] = ma._cannot_filter(st)
    assert st["tighten_options"]["gap_pct"]["new"] is None and st["tightening_cannot_filter"]
    [p] = ma.proposals_from_stats([st])
    assert p["action"] == "deactivate" and "No allowed value" in p["reason"]


# ---------- the snapshot: the change now filters the trade ----------

def test_the_playbook_evaluation_now_shows_the_change_working():
    res = eval10d.playbook_before_after()
    b, a = res["before"], res["after"]
    assert (b["totals"]["wins"], b["totals"]["losses"]) == (1, 1)
    assert (a["totals"]["wins"], a["totals"]["losses"]) == (1, 0)
    assert [c["key"] for r in res["rounds"] for c in r["changes"]] == ["min_move_pct", "move_x_vol"]


# ---------- 2. the Ghoster ----------

def test_ghoster_deals_name_a_price_far_less_often():
    res = closer_eval([s for s in closer_scenarios() if s["persona"] == "ghoster"])
    rows = res["rows"]
    assert all(r["as_expected"] for r in rows)
    assert max(len(r["offers"]) for r in rows) <= 5  # was 11 before 10E
    assert all(r["over_walk_away"] == [] for r in rows)
