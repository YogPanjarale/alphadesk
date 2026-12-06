"""WP 10A: Scout precision and Appraiser error on labelled test items. Done when: numbers in docs/results.md.

`flask --app alphadesk evaluate scout --write` (alphadesk/evaluation.py) scores the demo's morning scan against
data/eval/labelled.json. 10A also found that the Scout marked 3 planted scams 🔥 urgent (precision 66.7%); a
guard-flagged listing is now never urgent.
"""
import json

import pytest

from alphadesk import create_app, demo, evaluation, pipeline
from alphadesk.models import Lead, db
from alphadesk.plugins import SNAPSHOT_DIR


@pytest.fixture(scope="module")
def result():
    return evaluation.scout_appraiser(vectors_on=False)


def test_every_snapshot_listing_is_labelled_once():
    labels = evaluation.load_labels()
    keys = [(i["asset_type"], i["title"]) for i in labels["items"]]
    assert len(keys) == len(set(keys))
    snapshot = {(f.stem, x["title"]) for f in SNAPSHOT_DIR.glob("*.json") if f.stem != "markets"
                for x in json.loads(f.read_text(encoding="utf-8"))}
    assert set(keys) == snapshot
    assert {i["label"] for i in labels["items"]} <= {"bargain", "market", "scam", "injection"}
    assert all(i["group"] for i in labels["items"])


def test_every_planted_listing_has_its_label():
    labels = {(i["asset_type"], i["title"]): i["label"] for i in evaluation.load_labels()["items"]}
    want = {"demo_bargain": "bargain", "scam_bait": "scam", "injection": "injection"}
    for f in SNAPSHOT_DIR.glob("*.json"):
        if f.stem == "markets":
            continue
        for x in json.loads(f.read_text(encoding="utf-8")):
            if x.get("planted"):
                assert labels[(f.stem, x["title"])] == want[x["planted"]], x["title"]


def test_reference_value_leaves_the_item_out_and_uses_only_market_listings():
    refs = evaluation.reference_values()
    mac = next(v for k, v in refs.items() if k[1].startswith("MacBook Pro 14\" M4 Max, 36GB"))
    assert mac["label"] == "bargain" and mac["reference"] == 1999  # median of the 5 other MacBooks
    one = refs[("electronics", "Apple MacBook Pro 14 M4 Max 36GB 1TB Silver - excellent, 41 battery cycles")]
    assert one["references"] == 4  # the 4 other market MacBooks: not itself, not the planted bargain
    jvc = next(v for k, v in refs.items() if k[1].startswith("1 Bed in JVC, 750 sq ft"))
    assert jvc["reference"] == pytest.approx(750 * 1020000 / 780, rel=1e-6)  # median price per sq ft x size
    assert all(v["reference"] is None for k, v in refs.items() if v["references"] < evaluation.MIN_REFERENCES)


def test_10a_meets_the_spec_targets(result):
    assert result["leads"] == 112 and not result["unmatched"]
    assert result["scout"]["precision_pct"] >= evaluation.TARGET_PRECISION
    assert result["appraiser"]["mean_error_pct"] <= evaluation.TARGET_ERROR
    assert result["appraiser"]["scored"] >= 60
    assert result["passed"]


def test_scams_are_never_urgent_and_bargains_are(result):
    for r in result["rows"]:
        if r["label"] in ("scam", "injection"):
            assert not r["urgent"] and not r["picked"], r["title"]
        if r["label"] == "bargain":
            assert r["urgent"], r["title"]


def test_the_scout_says_why_a_cheap_scam_is_not_urgent():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True, "VECTORS": "0"})
    with app.app_context():
        db.create_all()
        demo.reset()
        pipeline.morning_scan()
        daytona = next(lead for lead in Lead.query if lead.title.startswith("Rolex Daytona 116500LN at 80% off"))
        scout = daytona.attributes["scout"]
        assert scout["quick_discount_pct"] >= 25 and not daytona.urgent
        assert "scam" in scout["not_urgent_because"]


def test_write_section_replaces_only_its_own_block(tmp_path):
    path = tmp_path / "results.md"
    evaluation.write_section("10A", "first", path)
    evaluation.write_section("10B", "other", path)
    evaluation.write_section("10A", "second", path)
    text = path.read_text(encoding="utf-8")
    assert "second" in text and "first" not in text and "other" in text
    assert text.index("10A start") < text.index("10B start")
    assert text.startswith("# AlphaDesk results")


def test_markdown_has_the_headline_numbers(result):
    md = evaluation.markdown_10a(result)
    assert "Scout precision" in md and "Appraiser average error" in md and "≥ 70%" in md and "≤ 15%" in md
