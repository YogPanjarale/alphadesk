"""Evaluation (session 10). WP 10A: Scout precision and Appraiser error on labelled test items.

    flask --app alphadesk evaluate scout              print the numbers
    flask --app alphadesk evaluate scout --write      also update the 10A section of docs/results.md

The labelled test items are data/eval/labelled.json: every snapshot listing, with the product group a person
would compare it with and a label (bargain / market / scam / injection). There are no sold prices (R3), so:

  - **Reference fair value** of a listing = the median asking price of the OTHER "market" listings in its group
    (property: median price per sq ft x its size; business: median price / net-profit multiple x its profit).
    Bargains, scams and injections are never a reference. Fewer than 2 references -> no reference value, and the
    item isn't scored for error (it's counted as "no reference").
    This is computed here from the person's groups, never from the Appraiser. It measures whether the
    Appraiser's automatic comparables and weighting land on the market price a person would name.
  - **Really below fair value** = labelled "bargain". A scam is cheap as bait, so it is NOT really below fair
    value: the Scout flagging it is a false positive.

SPEC §9 targets: Scout ≥ 70% of its leads really below fair value; Appraiser average error ≤ 15%.
Everything runs on a fresh in-memory database in mock mode (your database is untouched, no key needed).
Pure arithmetic in Python (AGENTS.md rule 5). Sections for 10B–10D can be added next to `scout_appraiser`.
"""
import json
import re
import statistics
from pathlib import Path

import click

ROOT = Path(__file__).resolve().parents[1]
LABELS = ROOT / "data" / "eval" / "labelled.json"
RESULTS = ROOT / "docs" / "results.md"
TARGET_PRECISION, TARGET_ERROR = 70.0, 15.0
MIN_REFERENCES = 2


# ---------- labels and reference values ----------

def load_labels(path: Path | str | None = None) -> dict:
    return json.loads(Path(path or LABELS).read_text(encoding="utf-8"))


def _snapshot() -> dict[tuple[str, str], dict]:
    from .plugins import SNAPSHOT_DIR

    out = {}
    for f in SNAPSHOT_DIR.glob("*.json"):
        if f.stem == "markets":
            continue
        for x in json.loads(f.read_text(encoding="utf-8")):
            out[(f.stem, x["title"])] = x
    return out


def _unit(asset_type: str, price: float, attrs: dict) -> float | None:
    """What is compared within a group: the price, the price per sq ft, or the price / profit multiple."""
    if asset_type == "property":
        size = attrs.get("size_sqft")
        return price / size if size else None
    if asset_type == "business":
        profit = attrs.get("annual_net_profit_aed")
        return price / profit if profit else None
    return price


def _from_unit(asset_type: str, unit: float, attrs: dict) -> float:
    if asset_type == "property":
        return unit * attrs["size_sqft"]
    if asset_type == "business":
        return unit * attrs["annual_net_profit_aed"]
    return unit


def reference_values(labels: dict | None = None) -> dict[tuple[str, str], dict]:
    """{(asset_type, title): {"label", "group", "asking", "currency", "reference" (or None), "references",
    "below_pct"}} for every labelled item. The reference leaves the item itself out."""
    labels = labels or load_labels()
    snap = _snapshot()
    items = []
    for it in labels["items"]:
        x = snap.get((it["asset_type"], it["title"]))
        if x is None:
            raise ValueError(f"labelled item not in the snapshots: {it['asset_type']} / {it['title'][:60]}")
        items.append((it, x))
    out = {}
    for it, x in items:
        units = [_unit(o["asset_type"], ox["asking_price"], ox.get("attributes") or {})
                 for o, ox in items if o is not it and o["asset_type"] == it["asset_type"]
                 and o["group"] == it["group"] and o["label"] == "market"]
        units = [u for u in units if u]
        attrs = x.get("attributes") or {}
        ref = (_from_unit(it["asset_type"], statistics.median(units), attrs)
               if len(units) >= MIN_REFERENCES else None)
        out[(it["asset_type"], it["title"])] = {
            "label": it["label"], "group": it["group"], "asking": float(x["asking_price"]),
            "currency": x.get("currency"), "reference": ref, "references": len(units),
            "below_pct": None if ref is None else round((ref - x["asking_price"]) / ref * 100, 1)}
    return out


# ---------- 10A: Scout precision and Appraiser error ----------

def _fresh_app(vectors_on: bool = True):
    from . import create_app

    return create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True,
                       "VECTORS": "1" if vectors_on else "0"})


def _match(lead, refs: dict) -> tuple[str, str] | None:
    """The labelled item a lead came from: same asset type and title. The guard may have cleaned an injected
    title, so fall back to the longest shared start of at least 25 characters."""
    key = (lead.asset_type, lead.title)
    if key in refs:
        return key
    start = re.sub(r"\s+", " ", (lead.title or "")).strip()[:25]
    found = [k for k in refs if k[0] == lead.asset_type and len(start) >= 25 and k[1].startswith(start)]
    return found[0] if len(found) == 1 else None


def _precision(rows: list[dict], picked: str) -> dict:
    chosen = [r for r in rows if r[picked]]
    hits = [r for r in chosen if r["label"] == "bargain"]
    bargains = [r for r in rows if r["label"] == "bargain"]
    return {"chosen": len(chosen), "really_below": len(hits),
            "precision_pct": round(len(hits) / len(chosen) * 100, 1) if chosen else None,
            "found": sum(r[picked] for r in bargains), "bargains": len(bargains),
            "recall_pct": round(sum(r[picked] for r in bargains) / len(bargains) * 100, 1) if bargains else None,
            "false_positives": [f"{r['title'][:60]} ({r['label']})" for r in chosen if r["label"] != "bargain"]}


def _error(rows: list[dict]) -> dict:
    scored = [r for r in rows if r["error_pct"] is not None]
    errors = [r["error_pct"] for r in scored]
    return {"scored": len(scored),
            "mean_error_pct": round(statistics.mean(errors), 1) if errors else None,
            "median_error_pct": round(statistics.median(errors), 1) if errors else None,
            "within_15_pct": round(sum(e <= 15 for e in errors) / len(errors) * 100, 1) if errors else None,
            "worst": sorted(scored, key=lambda r: -r["error_pct"])[:5]}


def scout_appraiser(vectors_on: bool = True) -> dict:
    """Run the demo's morning scan (Scout -> Appraiser -> Portfolio manager) on a fresh database and score it
    against the labels. Returns {rows, scout, scout_quick, picks, appraiser, by_type, unmatched, passed}."""
    from . import demo, pipeline
    from .agents import portfolio_manager as pm
    from .agents.appraiser import latest_valuation
    from .models import Lead, db

    refs = reference_values()
    app = _fresh_app(vectors_on)
    with app.app_context():
        db.create_all()
        demo.reset()
        pipeline.morning_scan()
        picked_ids = {p.lead.id for p in pm.pick_leads(limit=10_000)}
        rows, seen = [], set()
        for lead in Lead.query.order_by(Lead.id).all():
            key = _match(lead, refs)
            if key is None:
                continue
            seen.add(key)
            ref, val = refs[key], latest_valuation(lead.id)
            scout = (lead.attributes or {}).get("scout") or {}
            quick = scout.get("quick_discount_pct")
            fair = val.fair_value if val is not None else None
            scored = ref["label"] in ("market", "bargain") and ref["reference"] and fair is not None
            rows.append({
                "lead_id": lead.id, "asset_type": lead.asset_type, "title": key[1], "label": ref["label"],
                "group": ref["group"], "asking": ref["asking"], "currency": ref["currency"],
                "reference": ref["reference"], "below_pct": ref["below_pct"],
                "urgent": bool(lead.urgent), "quick_discount_pct": quick,
                "scout_says_cheap": quick is not None and quick >= pm.MIN_PICK_DISCOUNT_PCT,
                "picked": lead.id in picked_ids,
                "fair_value": fair, "discount_pct": val.discount_pct if val else None,
                "confidence": val.confidence if val else None, "comparables": len(val.comparables or []) if val else 0,
                "error_pct": round(abs(fair - ref["reference"]) / ref["reference"] * 100, 1) if scored else None,
                "flags": list((lead.attributes or {}).get("guard_flags") or []),
            })
    unmatched = [f"{k[0]} / {k[1][:60]}" for k in refs if k not in seen]
    no_ref = [r for r in rows if r["label"] in ("market", "bargain") and r["reference"] is None]
    by_type = {}
    for t in sorted({r["asset_type"] for r in rows}):
        sub = [r for r in rows if r["asset_type"] == t]
        by_type[t] = {"leads": len(sub), **{k: v for k, v in _error(sub).items() if k != "worst"},
                      "urgent": sum(r["urgent"] for r in sub), "urgent_hits": sum(r["urgent"] and r["label"] == "bargain" for r in sub)}
    scout, appraiser = _precision(rows, "urgent"), _error(rows)
    return {
        "vectors": vectors_on, "rows": rows, "leads": len(rows), "unmatched": unmatched,
        "labels": {lab: sum(r["label"] == lab for r in rows) for lab in ("bargain", "market", "scam", "injection")},
        "no_reference": len(no_ref),
        "scout": scout, "scout_quick": _precision(rows, "scout_says_cheap"), "picks": _precision(rows, "picked"),
        "appraiser": appraiser, "by_type": by_type,
        "passed": (scout["precision_pct"] or 0) >= TARGET_PRECISION and appraiser["mean_error_pct"] is not None
                  and appraiser["mean_error_pct"] <= TARGET_ERROR,
    }


# ---------- report ----------

def _pct(v) -> str:
    return "—" if v is None else f"{v:.1f}%"


def _money(v, cur) -> str:
    if v is None:
        return "—"
    return f"${v:,.0f}" if cur == "USD" else f"{cur} {v:,.0f}"


def markdown_10a(res: dict, graph_only: dict | None = None) -> str:
    s, q, p, a = res["scout"], res["scout_quick"], res["picks"], res["appraiser"]
    ok = lambda good: "✅" if good else "❌"  # noqa: E731
    lines = [
        "## 10A · Scout precision and Appraiser error",
        "",
        f"`flask --app alphadesk evaluate scout --write` · mock mode, fresh database, the demo's morning scan · "
        f"{res['leads']} leads matched to `data/eval/labelled.json` "
        f"({res['labels']['bargain']} bargains, {res['labels']['market']} market, {res['labels']['scam']} scams, "
        f"{res['labels']['injection']} injections).",
        "",
        "| Measure | Result | Target |",
        "|---|---|---|",
        f"| **Scout precision**: 🔥 urgent leads that are really below fair value | "
        f"{ok((s['precision_pct'] or 0) >= TARGET_PRECISION)} **{_pct(s['precision_pct'])}** "
        f"({s['really_below']} of {s['chosen']}) | ≥ {TARGET_PRECISION:.0f}% |",
        f"| Scout recall: real bargains marked 🔥 urgent | {_pct(s['recall_pct'])} ({s['found']} of {s['bargains']}) | report |",
        f"| Scout's quick discount ≥ 10%: really below fair value | {_pct(q['precision_pct'])} "
        f"({q['really_below']} of {q['chosen']}) | report |",
        f"| Portfolio manager's picks (after the Appraiser and the guard) | {_pct(p['precision_pct'])} "
        f"({p['really_below']} of {p['chosen']}), recall {_pct(p['recall_pct'])} | report |",
        f"| **Appraiser average error** vs the reference fair value | "
        f"{ok(a['mean_error_pct'] is not None and a['mean_error_pct'] <= TARGET_ERROR)} **{_pct(a['mean_error_pct'])}** "
        f"(median {_pct(a['median_error_pct'])}, {a['scored']} items) | ≤ {TARGET_ERROR:.0f}% |",
        f"| Appraiser: items within 15% | {_pct(a['within_15_pct'])} | report |",
    ]
    if graph_only is not None:
        g = graph_only["appraiser"]
        lines.append(f"| Appraiser average error with the vector DB off (knowledge graph only) | "
                     f"{_pct(g['mean_error_pct'])} (median {_pct(g['median_error_pct'])}, {g['scored']} items) | report |")
    lines += ["", f"{res['no_reference']} market or bargain items have fewer than {MIN_REFERENCES} other listings of "
                  "the same product, so they have no reference value and aren't scored for error.",
              "", "**False positives** (🔥 urgent but not really below fair value): "
              + ("; ".join(s["false_positives"]) or "none") + ".",
              "", "**By asset type**", "", "| Type | Leads | 🔥 urgent (real bargains) | Appraiser mean error | Median | Scored |",
              "|---|---|---|---|---|---|"]
    for t, v in res["by_type"].items():
        lines.append(f"| {t} | {v['leads']} | {v['urgent']} ({v['urgent_hits']}) | {_pct(v['mean_error_pct'])} | "
                     f"{_pct(v['median_error_pct'])} | {v['scored']} |")
    lines += ["", "**Largest Appraiser errors**", "", "| Lead | Label | Asking | Reference | Appraiser | Error | Comparables |",
              "|---|---|---|---|---|---|---|"]
    for r in a["worst"]:
        lines.append(f"| {r['title'][:55]} | {r['label']} | {_money(r['asking'], r['currency'])} | "
                     f"{_money(r['reference'], r['currency'])} | {_money(r['fair_value'], r['currency'])} | "
                     f"{_pct(r['error_pct'])} | {r['comparables']} |")
    lines += ["", "**Every labelled bargain and scam**", "",
              "| Lead | Label | Asking | Reference (below) | 🔥 | Scout quick discount | Appraiser fair value (discount, confidence) | Picked |",
              "|---|---|---|---|---|---|---|---|"]
    for r in res["rows"]:
        if r["label"] in ("bargain", "scam"):
            below = f" ({r['below_pct']:.0f}% below)" if r["below_pct"] is not None else ""
            disc = (f"{_money(r['fair_value'], r['currency'])} ({r['discount_pct']:.0f}%, {r['confidence']:.2f})"
                    if r["fair_value"] is not None else "—")
            lines.append(f"| {r['title'][:50]} | {r['label']} | {_money(r['asking'], r['currency'])} | "
                         f"{_money(r['reference'], r['currency'])}{below} | {'🔥' if r['urgent'] else '·'} | "
                         f"{_pct(r['quick_discount_pct'])} | {disc} | {'✓' if r['picked'] else '·'} |")
    if res["unmatched"]:
        lines += ["", "Labelled items with no lead (dropped by the guard): " + "; ".join(res["unmatched"]) + "."]
    return "\n".join(lines)


def write_section(section: str, body: str, path: Path | str | None = None) -> Path:
    """Put `body` between `<!-- section start -->` and `<!-- section end -->` in docs/results.md (created if
    missing), so 10B–10D can each own a section and re-running only replaces its own."""
    path = Path(path or RESULTS)
    start, end = f"<!-- {section} start -->", f"<!-- {section} end -->"
    text = path.read_text(encoding="utf-8") if path.exists() else (
        "# AlphaDesk results (session 10)\n\nEach section is written by a command; re-run it to refresh the "
        "numbers. SPEC §9 has the targets. We judge the **process** (safety, accuracy, negotiation quality), "
        "not simulated profit: LLMs have already seen past prices.\n")
    block = f"{start}\n{body.rstrip()}\n{end}"
    if start in text and end in text:
        text = text[:text.index(start)] + block + text[text.index(end) + len(end):]
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return path


def summary_10a(res: dict) -> str:
    s, a = res["scout"], res["appraiser"]
    return (f"Scout precision {_pct(s['precision_pct'])} ({s['really_below']}/{s['chosen']} 🔥 urgent leads really "
            f"below fair value; target ≥ {TARGET_PRECISION:.0f}%) · Appraiser mean error {_pct(a['mean_error_pct'])} "
            f"on {a['scored']} items (target ≤ {TARGET_ERROR:.0f}%) · {'PASS' if res['passed'] else 'FAIL'}")


def register_cli(app) -> None:
    @app.cli.group("evaluate")
    def evaluate():
        """Session 10 evaluation; results go in docs/results.md."""

    @evaluate.command("scout")
    @click.option("--write", is_flag=True, help="Also update the 10A section of docs/results.md.")
    def scout_cmd(write):
        """WP 10A: Scout precision and Appraiser error on data/eval/labelled.json (mock mode, fresh database)."""
        res = scout_appraiser(vectors_on=True)
        graph_only = scout_appraiser(vectors_on=False)
        for r in res["rows"]:
            if r["label"] != "market" or r["urgent"] or (r["error_pct"] or 0) > 15:
                click.echo(f"{r['label']:<9} {'🔥' if r['urgent'] else '  '} err {_pct(r['error_pct']):>6}  "
                           f"{r['title'][:70]}")
        click.echo(summary_10a(res))
        click.echo(f"(vector DB off: Appraiser mean error {_pct(graph_only['appraiser']['mean_error_pct'])})")
        if write:
            click.echo(f"Wrote {write_section('10A', markdown_10a(res, graph_only))}")
