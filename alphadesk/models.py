"""Data models (SPEC §7). Frozen after session 1: change only through a PR and a message to the group.

Money is a float in the lead's currency; percentages run from 0 to 100.
"""
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def utcnow():
    return datetime.now(timezone.utc)


class Lead(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    asset_type = db.Column(db.String(20), nullable=False)  # see config.ASSET_TYPES
    title = db.Column(db.String(200), nullable=False)
    asking_price = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(3), default="USD")
    location = db.Column(db.String(100))
    attributes = db.Column(db.JSON, default=dict)  # e.g. {"model": "MacBook Pro 14", "year": 2024}
    photo_url = db.Column(db.String(500))
    sources = db.Column(db.JSON, default=list)  # [{"name": "...", "url": "..."}]; duplicates merge here
    contact_id = db.Column(db.Integer, db.ForeignKey("contact.id"))  # None = no one to contact → suggestion only
    first_seen = db.Column(db.DateTime, default=utcnow)
    urgent = db.Column(db.Boolean, default=False)
    status = db.Column(db.String(20), default="new")  # new | pursued | watching | dismissed


class Valuation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("lead.id"), nullable=False)
    fair_value = db.Column(db.Float, nullable=False)
    discount_pct = db.Column(db.Float, nullable=False)  # positive = cheaper than fair value
    confidence = db.Column(db.Float, nullable=False)  # 0–1
    comparables = db.Column(db.JSON, default=list)  # lead ids or source refs
    method = db.Column(db.String(200))
    created_at = db.Column(db.DateTime, default=utcnow)


class Contact(db.Model):
    """A seller. In the MVP every contact lives in the Seller Sim."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    channel = db.Column(db.String(20), default="email")  # email | whatsapp (label only, nothing leaves the app)
    address = db.Column(db.String(200))  # shown in the inbox, e.g. ahmed@example.com
    persona = db.Column(db.String(20))  # eager | stubborn | haggler | ghoster | scammer | attacker
    secret_min_price = db.Column(db.Float)  # Seller Sim only; the buyer side must never read it
    human_takeover = db.Column(db.Boolean, default=False)


class Deal(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("lead.id"), nullable=False)
    contact_id = db.Column(db.Integer, db.ForeignKey("contact.id"))
    stage = db.Column(db.String(20), default="found")  # found | contacted | negotiating | agreed | walked_away | blocked
    opening_offer = db.Column(db.Float)
    walk_away_price = db.Column(db.Float)
    agreed_price = db.Column(db.Float)
    created_at = db.Column(db.DateTime, default=utcnow)


class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    deal_id = db.Column(db.Integer, db.ForeignKey("deal.id"))
    contact_id = db.Column(db.Integer, db.ForeignKey("contact.id"), nullable=False)
    direction = db.Column(db.String(3), nullable=False)  # out (fund → seller) | in (seller → fund)
    channel = db.Column(db.String(20), default="email")
    subject = db.Column(db.String(200))
    body = db.Column(db.Text, nullable=False)  # inbound bodies are raw and UNTRUSTED
    status = db.Column(db.String(20), default="draft")  # draft | pending_approval | sent | rejected
    guard_flags = db.Column(db.JSON, default=list)  # injection | scam | pii
    read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=utcnow)


class Rule(db.Model):
    """Written by the Risk agent (or a person), enforced by the rule engine in code."""

    id = db.Column(db.Integer, primary_key=True)
    version = db.Column(db.Integer, default=1)
    scope = db.Column(db.String(20), default="all")  # an asset type or "all"
    condition = db.Column(db.JSON, nullable=False)  # e.g. {"field": "discount_pct", "op": ">", "value": 35}
    action = db.Column(db.String(20), nullable=False)  # block | require_approval
    reason = db.Column(db.Text)
    author = db.Column(db.String(20), default="risk_agent")  # risk_agent | human
    status = db.Column(db.String(20), default="active")  # active | pending_approval | retired
    created_at = db.Column(db.DateTime, default=utcnow)


class Criterion(db.Model):
    """One playbook entry, written by the Market analyst, applied by the Market watcher."""

    id = db.Column(db.Integer, primary_key=True)
    version = db.Column(db.Integer, default=1)
    asset = db.Column(db.String(50), nullable=False)  # e.g. "gold"
    trigger = db.Column(db.String(50), nullable=False)  # news_event | price_move | gap
    threshold = db.Column(db.JSON, default=dict)
    reason = db.Column(db.Text)
    results_so_far = db.Column(db.JSON, default=dict)  # wins, losses, pnl
    active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)


class Suggestion(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    asset = db.Column(db.String(50), nullable=False)
    side = db.Column(db.String(4), nullable=False)  # buy | sell
    entry = db.Column(db.Float, nullable=False)
    target = db.Column(db.Float)
    stop = db.Column(db.Float)
    expiry = db.Column(db.DateTime)
    confidence = db.Column(db.Float)
    reason = db.Column(db.Text)
    citations = db.Column(db.JSON, default=list)
    criterion_id = db.Column(db.Integer, db.ForeignKey("criterion.id"))
    user_pick = db.Column(db.String(10))  # take | skip | None
    sim_status = db.Column(db.String(20), default="open")  # open | target_hit | stopped | expired
    pnl = db.Column(db.Float, default=0.0)
    created_at = db.Column(db.DateTime, default=utcnow)


class Event(db.Model):
    """Every agent step. If it isn't logged here, the dashboard can't show it."""

    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime, default=utcnow)
    agent = db.Column(db.String(30), nullable=False)
    message = db.Column(db.Text, nullable=False)
    data = db.Column(db.JSON, default=dict)
    deal_id = db.Column(db.Integer, db.ForeignKey("deal.id"))


class Setting(db.Model):
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.JSON)


def log(agent: str, message: str, deal_id: int | None = None, **data) -> Event:
    e = Event(agent=agent, message=message, deal_id=deal_id, data=data)
    db.session.add(e)
    return e
