"""WP 8D–E: fix whatever 8A–8C found. Done when: the checklist is all green (docs/checks/8DE.md).

What this package fixed (the rest of the 8A–8C findings belong to 9A, 9C, 10C or 11A; see the checklist):
  - R69: "Scan now" embedded 112 search queries one by one (about 40 s with MiniLM). The Appraiser now gets
    every query vector in one lookup (`vectors.query_vectors`), reusing the vectors just indexed. Same results.
  - Guard events now carry the deal and message they belong to (8B: they had no deal id, so replay guessed).
  - The Reader's log said "accepts" when the seller said yes to a different price (8B, msg 30).
  - "…Seen in 1 seller message.." in the Closer's note: one full stop (8B).
"""
import re

import pytest

from alphadesk import create_app, demo, pipeline, trust, vectors, workflow_live as wl
from alphadesk.agents import appraiser
from alphadesk.agents.personas import respond
from alphadesk.agents.reader import SellerReply, _summary
from alphadesk.models import Contact, Deal, Event, Lead, Message, Valuation, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        demo.reset()
        yield app


def planted(persona):
    return next(lead for lead in Lead.query.filter(Lead.contact_id.isnot(None))
                if db.session.get(Contact, lead.contact_id).persona == persona)


def run_deal(persona):
    """Pursue the persona's lead, approve the opening, let the seller answer, read the answer."""
    lead = planted(persona)
    deal, msg, _ = pipeline.start_deal(lead)
    trust.approve(msg)
    db.session.commit()
    respond(db.session.get(Contact, lead.contact_id))
    pipeline.negotiate_deal(db.session.get(Deal, deal.id))
    return db.session.get(Deal, deal.id)


class CountingEmbed:
    """Wraps the store's embedding function and counts calls."""

    def __init__(self, real):
        self.real, self.name, self.label = real, real.name, real.label
        self.calls = 0

    def __call__(self, texts):
        self.calls += 1
        return self.real(texts)


# ---------- R69: the scan embeds its queries once ----------

def test_scan_looks_up_every_query_vector_at_once(app, monkeypatch):
    store = vectors.get_store()
    counter = CountingEmbed(store.embed)
    monkeypatch.setattr(store, "embed", counter)
    pipeline.morning_scan()
    assert Valuation.query.count() == 112
    assert counter.calls <= 2  # indexing the new listings (one batch) + at most one batch of queries; was 113


def test_batched_vectors_give_the_same_valuations(app, monkeypatch):
    pipeline.morning_scan()
    leads = Lead.query.order_by(Lead.id).all()
    batched = {v.lead_id: (v.fair_value, v.confidence, v.method) for v in Valuation.query}
    Valuation.query.delete()
    monkeypatch.setattr(vectors, "query_vectors", lambda *a, **k: {})  # the old path: one embedding per lead
    appraiser.appraise_many(leads)
    one_by_one = {v.lead_id: (v.fair_value, v.confidence, v.method) for v in Valuation.query}
    assert batched == one_by_one


def test_query_vectors_reuses_stored_vectors_and_embeds_changed_text(app):
    pipeline.morning_scan()
    a, b = Lead.query.order_by(Lead.id).limit(2).all()
    store = vectors.get_store()
    texts = {a.id: vectors.listing_text(a), b.id: "a text that was never indexed"}
    found = vectors.query_vectors("listings", texts)
    assert set(found) == {a.id, b.id}
    for rid, text in texts.items():
        assert found[rid] == pytest.approx(store.embed([text])[0], abs=1e-6)


def test_search_with_a_given_vector_matches_search_by_text(app):
    pipeline.morning_scan()
    lead = planted("haggler")
    text = vectors.listing_text(lead)
    (vector,) = vectors.query_vectors("listings", {lead.id: text}).values()
    by_text = vectors.search("listings", text, k=5)
    by_vector = vectors.search("listings", text, k=5, embedding=vector)
    assert [h.id for h in by_text] == [h.id for h in by_vector]


def test_query_vectors_never_touches_seller_messages(app):
    with pytest.raises(ValueError):
        vectors.query_vectors("messages", {1: "hello"})


def test_query_vectors_off_returns_nothing(app, monkeypatch):
    monkeypatch.setattr(vectors, "get_store", lambda: None)
    assert vectors.query_vectors("listings", {1: "text"}) == {}


# ---------- guard events carry their deal ----------

def test_guard_events_name_the_deal_and_message(app):
    pipeline.morning_scan()
    deal = run_deal("scammer")
    guard = [e for e in Event.query.filter_by(agent="guard", deal_id=deal.id)]
    assert guard and all((e.data or {}).get("message_id") for e in guard)
    assert "scam" in guard[-1].data["flags"]


def test_replay_takes_only_this_deals_guard_check(app):
    pipeline.morning_scan()
    scam = run_deal("scammer")
    attack = run_deal("attacker")
    steps = wl.replay(deal_id=scam.id)["steps"]
    guard_ids = {s["event_id"] for s in steps if s["node"] == "guard"}
    assert guard_ids and all(db.session.get(Event, i).deal_id == scam.id for i in guard_ids)
    assert not guard_ids & {e.id for e in Event.query.filter_by(agent="guard", deal_id=attack.id)}


# ---------- the Reader's words ----------

@pytest.mark.parametrize("accepts, price, ours, words", [
    (True, 850, 850, "accepts 850"),
    (True, None, 850, "accepts"),
    (True, 7550, 7220, "says yes, but at 7,550 (our offer was 7,220)"),
    (True, 7550, None, "says yes at 7,550"),
    (False, 900, 850, "counters at 900"),
    (False, None, 850, "names no price"),
])
def test_reader_summary_says_what_the_seller_said(accepts, price, ours, words):
    assert _summary(SellerReply(accepts=accepts, counter_price=price), ours) == words


def test_haggler_acceptance_still_reads_as_accepts(app):
    pipeline.morning_scan()
    lead = planted("haggler")
    deal, _msg, _ = pipeline.start_deal(lead)
    for _ in range(6):
        for m in Message.query.filter_by(deal_id=deal.id, direction="out", status="pending_approval").all():
            trust.approve(m)
        db.session.commit()
        respond(db.session.get(Contact, lead.contact_id))
        pipeline.negotiate_deal(db.session.get(Deal, deal.id))
        if db.session.get(Deal, deal.id).stage == "agreed":
            break
    reads = [e.message for e in Event.query.filter_by(agent="reader", deal_id=deal.id).order_by(Event.id)]
    assert reads[:3] == ["Read the seller's reply: counters at 900", "Read the seller's reply: counters at 870",
                         "Read the seller's reply: accepts 850"]  # then the pick-up line names no price


# ---------- one full stop ----------

def test_notes_end_with_one_full_stop(app):
    assert pipeline._sentence("Nothing sent: Rule #4: never pay. Seen in 1 seller message.").endswith("message.")
    assert pipeline._sentence("Nothing sent: blocked") == "Nothing sent: blocked."
    pipeline.morning_scan()
    run_deal("scammer")
    doubled = re.compile(r"[^.]\.\.(\s|$)")
    assert not [e.message for e in Event.query if doubled.search(e.message or "")]


# ---------- the checklist in one command ----------

def test_demo_check_passes_every_scene_in_mock_mode(monkeypatch):
    from alphadesk import demo_check

    monkeypatch.setenv("ALPHADESK_VECTORS", "0")
    rows = demo_check.run_check(mock=True)
    assert [r["scene"][:4] for r in rows] == ["0:00", "0:30", "1:00", "1:30", "2:30", "2:30", "2:30", "3:30", "4:45"]
    assert all(r["passed"] for r in rows), [r for r in rows if not r["passed"]]
    assert sum(r["fallbacks"] for r in rows) == 0
    assert "agreed at $850, 75% of the possible discount" in rows[3]["detail"]


def test_demo_check_command_fails_loudly(monkeypatch):
    from alphadesk import demo_check

    monkeypatch.setenv("ALPHADESK_VECTORS", "0")
    monkeypatch.setattr(demo_check.Check, "s100_lead", lambda self: (_ for _ in ()).throw(AssertionError("broken")))
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    out = app.test_cli_runner().invoke(args=["demo-check", "--mock"])
    assert out.exit_code == 1
    assert "FAIL  1:00 Lead page" in out.output and "broken" in out.output and "8/9 scenes passed" in out.output
