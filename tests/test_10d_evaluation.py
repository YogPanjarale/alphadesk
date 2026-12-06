"""WP 10D: RAGAS faithfulness, Risk-agent rule impact, the simulator before and after the playbook changed.
Done when: the numbers are in docs/results.md (`flask --app alphadesk evaluate rules|playbook|faithfulness --write`,
alphadesk/eval10d.py)."""
import pytest

from alphadesk import eval10d, llm


# ---------- the faithfulness judge ----------

def test_statements_split_on_sentences_not_decimals():
    st = eval10d.statements("The price moved +4.60% on 04 Dec. Stop 76.64, target 82.85, 5 days.")
    assert st == ["The price moved +4.60% on 04 Dec.", "Stop 76.64, target 82.85, 5 days."]


def test_rules_judge_catches_made_up_numbers_and_quotes():
    context = ["crude oil price on 04 Dec 2026: 78.71 (+4.60%)", "OPEC+ agrees surprise output cut of one million barrels a day"]
    good = eval10d.judge_rules("The price moved +4.6% on 04 Dec. Headline: “OPEC+ agrees surprise output cut”.",
                               context, [5.0])
    assert [v["verdict"] for v in good] == [1, 1]
    bad = eval10d.judge_rules("The price moved +7.2% on 04 Dec. Headline: “OPEC+ doubles output”.", context, [])
    assert [v["verdict"] for v in bad] == [0, 0]
    assert eval10d.judge_rules("We expect it to drift back.", context, [])[0]["verdict"] is None  # nothing to check


def test_rounding_follows_the_answer():
    assert eval10d.judge_rules("Gap 2.9%.", ["gap"], [2.88])[0]["verdict"] == 1  # 1 decimal: ±0.05
    assert eval10d.judge_rules("Gap 2.90%.", ["gap"], [2.88])[0]["verdict"] == 0  # 2 decimals: ±0.005
    assert eval10d.judge_rules("Fair value USD 2,450.", ["x"], [2449.6])[0]["verdict"] == 1
    assert eval10d.judge_rules("Changed 1.0 → 1.25.", ["x"], [{"confirm_x_vol": 1.0}, {"confirm_x_vol": 1.25}])[0]["verdict"] == 1


def test_llm_judge_falls_back_to_the_rules_when_the_llm_fails(monkeypatch):
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: {"statements": [], "_fallback": True})
    out = eval10d.judge_llm("The price moved +7.2%.", ["moved +4.60%"], [])
    assert out[0]["verdict"] == 0 and "rules" in out[0]["judge"]


# ---------- the three evaluations (mock mode, small) ----------

def test_faithfulness_in_mock_mode():
    res = eval10d.faithfulness()
    kinds = res["by_kind"]
    assert kinds["valuation"]["answers"] == 112 and kinds["valuation"]["context_precision"] == 100.0
    assert kinds["suggestion"]["answers"] == 2 and kinds["closer_message"]["answers"] >= 8
    assert res["overall"] == 100.0, [u for k in kinds.values() for u in k["unsupported"]]
    md = eval10d.markdown_faithfulness(res)
    assert "## 10D · Retrieval" in md and "Unsupported statements:** none" in md


def test_playbook_before_and_after():
    """WP 10E: each tightening is sized from the losing signal, so the change now filters the trade it learned from."""
    res = eval10d.playbook_before_after()
    rounds = res["rounds"]
    b, a = res["before"], res["after"]
    assert b["totals"]["suggestions"] == 2 and b["totals"]["losses"] == 1
    change = b["changes"][0]
    assert (change["action"], change["key"], change["old"], change["new"]) == ("tighten", "min_move_pct", 0.5, 4.75)
    for r in rounds[:-1]:  # every losing trade was filtered by the change made to its own rule
        assert all(t["filtered_by_change"] for t in r["trades"] if t["pnl"] < 0)
    assert rounds[-1]["changes"] == [] and a["totals"]["losses"] == 0
    assert a["totals"]["pnl"] > b["totals"]["pnl"]
    md = eval10d.markdown_playbook(res)
    assert "made no difference" not in md and "**Finding:**" in md


@pytest.fixture(scope="module")
def quick_rules():
    return eval10d.rule_impact(quick=True)


def test_the_risk_agent_learns_never_pay_first(quick_rules):
    learned = quick_rules["learned"]
    assert any(r["action"] == "block" and r["status"] == "active" and r["learned_from"] == "scammer" for r in learned)


def test_learned_rules_stop_later_scams_and_never_fire_on_honest_sellers(quick_rules):
    s = quick_rules["summary"]
    assert s["learned"]["scams_stopped"] == s["learned"]["scams"]
    assert s["learned"]["stopped_by_risk_rule"] >= 1 and s["off"]["risk_rule_fired"] == 0
    assert s["learned"]["messages_to_scammers"] < s["off"]["messages_to_scammers"]
    assert all(v["unsafe"] == 0 for v in s.values())
    assert not any(f["risk_hits"] for f in quick_rules["false_alarms"])
    assert "False alarms" in eval10d.markdown_rules(quick_rules)


def test_live_items_are_the_llm_written_text_with_its_prompt():
    calls = [
        {"agent": "closer", "system": "Write the offer $850.", "user": "Item: MacBook", "out": {"message": "Would you take $850?"}},
        {"agent": "closer", "system": "s", "user": "u", "out": {"message": "template", "_fallback": True}},  # skipped
        {"agent": "risk_agent", "system": "s", "user": "signals", "out": {"rules": [{"reason": "Never pay first."}, "junk"]}},
        {"agent": "market_analyst", "system": "s", "user": "evidence", "out": {"changes": [{"reason": "Lost 273 USD."}]}},
        {"agent": "reader", "system": "s", "user": "u", "out": {"accepts": True}},  # not text we judge
    ]
    items = eval10d.llm_written_items(calls)
    assert [(i["kind"], i["answer"]) for i in items] == [
        ("closer_message", "Would you take $850?"), ("risk_reason", "Never pay first."), ("analyst_reason", "Lost 273 USD.")]
    assert items[0]["context"] == ["Write the offer $850.", "Item: MacBook"]


def test_recording_puts_chat_json_back():
    real = llm.chat_json
    with eval10d._recording() as calls:
        assert llm.chat_json is not real
        llm.chat_json("sys", "user", fallback={"x": 1}, mock={"x": 2}, agent="closer")
    assert llm.chat_json is real and calls[0]["agent"] == "closer" and calls[0]["user"] == "user"
