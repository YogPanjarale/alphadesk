"""WP 7A: the buyer agents wired into one LangGraph workflow.
Done when: one click on Pursue runs the whole chain (Appraiser -> Portfolio manager -> Rule engine -> Closer ->
trust level), and the seller's replies come back through Reader -> (Risk agent) -> Closer."""
import pytest

from alphadesk import create_app, pipeline, rules, workflow, workflow_graph
from alphadesk.agents.personas import respond
from alphadesk.models import Contact, Deal, Event, Lead, Message, Setting, Valuation, db
from alphadesk.rules import Verdict

PURSUE = ["appraiser", "portfolio_manager", "rule_engine", "closer", "human"]


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": True})
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture
def verdicts(app, monkeypatch):
    """A stand-in rule engine: allow everything unless a test sets a verdict for an action."""
    table = {}
    monkeypatch.setattr(rules, "check", lambda action, payload: table.get(action, Verdict(allowed=True)))
    return table


def make_lead(asking=1000.0, fair=2000.0, persona="haggler", secret=800.0, title="MacBook Pro 14 M4 Max",
              confidence=0.9):
    contact = Contact(name="Omar", persona=persona, channel="whatsapp", secret_min_price=secret)
    db.session.add(contact)
    db.session.flush()
    lead = Lead(asset_type="electronics", title=title, asking_price=asking, currency="USD",
                attributes={"model": "MacBook Pro 14 M4 Max"}, contact_id=contact.id)
    db.session.add(lead)
    db.session.flush()
    if fair is not None:
        db.session.add(Valuation(lead_id=lead.id, fair_value=fair, confidence=confidence,
                                 discount_pct=round((fair - asking) / fair * 100, 1)))
    db.session.commit()
    return lead, contact


def runs():
    return [e.data for e in Event.query.filter_by(agent="workflow").order_by(Event.id)]


# ---------- the definition ----------

def test_graph_has_the_buyer_chain_with_workflow_page_ids(app):
    d = workflow.definition()
    assert set(workflow.NODES) <= set(d["nodes"])
    assert set(workflow.NODES) <= set(workflow_graph.NODE_BY_ID)  # 7D can light up the same ids
    edges = {(s, t) for s, t, _cond in d["edges"]}
    for pair in [("scout", "appraiser"), ("appraiser", "portfolio_manager"), ("portfolio_manager", "rule_engine"),
                 ("rule_engine", "closer"), ("closer", "human"), ("reader", "risk_agent"), ("reader", "closer"),
                 ("risk_agent", "closer")]:
        assert pair in edges


def test_unknown_mode_is_refused(app):
    with pytest.raises(ValueError):
        workflow.run("buy_everything")


# ---------- done when: one click on Pursue runs the whole chain ----------

def test_pursue_click_runs_the_whole_chain(app, verdicts):
    lead, _contact = make_lead()
    client = app.test_client()
    resp = client.post(f"/leads/{lead.id}/pursue")
    assert resp.status_code == 302
    deal = Deal.query.one()
    assert (deal.opening_offer, deal.walk_away_price) == (800, 950)
    assert Message.query.filter_by(deal_id=deal.id).one().status == "pending_approval"  # trust level 1 holds it
    assert runs()[-1]["path"] == PURSUE and runs()[-1]["mode"] == "pursue"
    page = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert "Chain: Appraiser → Portfolio manager → Rule engine → Closer → You (approvals)" in page
    agents = {e.agent for e in Event.query}
    assert {"portfolio_manager", "pipeline", "closer", "trust", "workflow"} <= agents


def test_lead_without_valuation_is_valued_inside_the_chain(app, verdicts):
    lead, _ = make_lead(fair=None)
    pipeline.start_deal(lead)
    assert Valuation.query.filter_by(lead_id=lead.id).count() == 1  # the appraiser node ran
    assert runs()[-1]["path"][:2] == ["appraiser", "portfolio_manager"]


def test_trust_level_2_sends_the_opening_through_the_chain(app, verdicts):
    db.session.add(Setting(key="trust_level", value=2))
    lead, _ = make_lead()
    deal, msg, note = pipeline.start_deal(lead)
    assert msg.status == "sent" and "sent automatically" in note
    assert db.session.get(Deal, deal.id).stage == "contacted"


def test_portfolio_manager_pass_stops_the_chain_there(app, verdicts):
    lead, _ = make_lead(confidence=0.3)  # fair value too shaky: the Portfolio manager passes
    deal, msg, note = pipeline.start_deal(lead)
    assert (deal, msg) == (None, None) and "decided not to pursue" in note
    assert runs()[-1]["path"] == ["appraiser", "portfolio_manager"]


def test_rule_engine_block_stops_the_chain_at_the_rule_engine(app, verdicts):
    verdicts["pursue_deal"] = Verdict(allowed=False, reasons=["test rule: no laptops today"])
    lead, _ = make_lead()
    deal, msg, note = pipeline.start_deal(lead)
    assert (deal, msg) == (None, None) and "no laptops today" in note
    assert runs()[-1]["path"] == ["appraiser", "portfolio_manager", "rule_engine"]
    assert Deal.query.count() == 0 and Message.query.count() == 0


def test_rule_asking_for_approval_holds_the_opening_even_at_level_3(app, verdicts):
    db.session.add(Setting(key="trust_level", value=3))
    verdicts["pursue_deal"] = Verdict(allowed=True, needs_approval=True, reasons=["test rule: check it"])
    lead, _ = make_lead()
    _deal, msg, note = pipeline.start_deal(lead)
    assert msg.status == "pending_approval" and "approve this deal first" in note
    assert runs()[-1]["path"] == PURSUE


def test_no_seller_runs_no_graph(app):
    lead, _ = make_lead()
    lead.contact_id = None
    db.session.commit()
    assert pipeline.start_deal(lead)[2].startswith("No seller to contact")
    assert runs() == []


def test_rejected_opening_is_redrafted_from_the_closer_node(app, verdicts):
    from alphadesk import trust

    lead, _ = make_lead()
    deal, msg, _ = pipeline.start_deal(lead)
    trust.reject(msg, "too low")
    db.session.commit()
    deal2, msg2, note = pipeline.start_deal(lead)
    assert deal2.id == deal.id and msg2.id != msg.id and msg2.status == "pending_approval"
    assert runs()[-1]["path"] == ["closer", "human"]


# ---------- Closer <-> Reader ----------

def test_seller_reply_comes_back_through_reader_and_closer(app, verdicts):
    from alphadesk import trust

    lead, contact = make_lead(persona="haggler", secret=800)
    deal, msg, _ = pipeline.start_deal(lead)
    trust.approve(msg)
    respond(contact)  # the Haggler counters at $900
    result = pipeline.negotiate_deal(db.session.get(Deal, deal.id))
    assert result["read"] == 1
    assert runs()[-1]["path"] == ["reader", "risk_agent", "closer", "human"]  # the Risk agent runs after a read
    counter = Message.query.filter_by(deal_id=deal.id, direction="out").order_by(Message.id.desc()).first()
    assert counter.id != msg.id  # the Closer answered the counter-offer

    again = pipeline.negotiate_deal(db.session.get(Deal, deal.id))  # nothing new to read
    assert again["read"] == 0 and runs()[-1]["path"] == ["reader", "closer", "human"]


def test_read_replies_button_shows_the_chain(app, verdicts):
    from alphadesk import trust

    lead, contact = make_lead(persona="eager", secret=850)
    deal, msg, _ = pipeline.start_deal(lead)
    trust.approve(msg)
    respond(contact)
    resp = app.test_client().post(f"/deals/{deal.id}/read")
    page = app.test_client().get(resp.headers["Location"]).get_data(as_text=True)
    assert "Chain: Reader (quarantined) → Risk agent → Closer → You (approvals)" in page


# ---------- the scan ----------

def test_morning_scan_runs_scout_appraiser_portfolio_manager(app):
    new = pipeline.morning_scan(["electronics"])
    assert new and all(isinstance(lead, Lead) for lead in new)
    assert runs()[-1]["path"] == ["scout", "appraiser", "portfolio_manager"]
    assert Valuation.query.count() >= len(new)


def test_scan_at_level_2_runs_a_pursue_chain_for_each_pick_with_a_seller(app, verdicts):
    db.session.add(Setting(key="trust_level", value=2))
    db.session.commit()
    lead, _ = make_lead()  # a bargain with a seller, already valued
    pipeline.morning_scan([])  # no new listings; the Portfolio manager still picks from the brief
    modes = [(r["mode"], r["path"]) for r in runs()]
    assert ("pursue", PURSUE) in modes and modes[-1] == ("scan", ["scout", "appraiser", "portfolio_manager"])
    assert Deal.query.filter_by(lead_id=lead.id).count() == 1


def test_langgraph_json_route(app, verdicts):
    lead, _ = make_lead()
    pipeline.start_deal(lead)
    data = app.test_client().get("/workflow/langgraph.json").get_json()
    assert "closer" in data["nodes"] and ["closer", "human", False] in data["edges"]
    assert data["modes"] == ["scan", "pursue", "negotiate", "markets", "track"]  # 7C added the markets paths
    assert data["runs"][0]["path"] == PURSUE and data["runs"][0]["lead_id"] == lead.id
