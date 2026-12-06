"""Seller Sim (/seller): dummy sellers, each an AI persona or a teammate who has taken over.

WP 2D: contact list, thread view (email or WhatsApp style), and a human reply box. Messages go through
`DummyChannel("seller")`, so the fund platform receives them exactly as it would from a real seller.
Both pages poll an HTMX partial every 3 s, so messages from the fund appear without reloading.

This is the seller side: it may show `Contact.secret_min_price`. Buyer-side code must never import it.
"""
from flask import Blueprint, abort, redirect, render_template, request, url_for

from ..channel import DummyChannel
from ..models import Contact, Message, db

bp = Blueprint("seller", __name__)

PERSONAS = ["eager", "stubborn", "haggler", "ghoster", "scammer", "attacker"]  # SPEC §5; behaviour is WP 3D
CHANNELS = ["email", "whatsapp"]


def _thread(contact_id: int) -> list[Message]:
    """Messages that were actually delivered, in either direction, oldest first."""
    return (Message.query.filter_by(contact_id=contact_id, status="sent")
            .order_by(Message.created_at, Message.id).all())


def _mark_fund_messages_read(contact_id: int) -> None:
    """The seller has seen every fund → seller message in this thread."""
    changed = (Message.query.filter_by(contact_id=contact_id, direction="out", status="sent", read=False)
               .update({"read": True}))
    if changed:
        db.session.commit()


def _contact_rows() -> list[dict]:
    rows = []
    for c in Contact.query.order_by(Contact.name).all():
        thread = _thread(c.id)
        rows.append({
            "contact": c,
            "last": thread[-1] if thread else None,
            "unread": sum(1 for m in thread if m.direction == "out" and not m.read),
        })
    # Conversations with the newest message first, then contacts without messages.
    rows.sort(key=lambda r: (r["last"] is None, -(r["last"].id if r["last"] else 0)))
    return rows


@bp.route("/")
def contacts():
    return render_template("seller/contacts.html", personas=PERSONAS, channels=CHANNELS,
                           error=request.args.get("error"), ai_replies=request.args.get("ai_replies", type=int))


@bp.route("/contacts/list")
def contact_list():
    """HTMX partial, polled every 3 s by the contacts page."""
    return render_template("seller/_contacts.html", rows=_contact_rows())


@bp.route("/contacts", methods=["POST"])
def add_contact():
    """Add a dummy seller by hand (WP 3D / 7B seed the real six)."""
    name = request.form.get("name", "").strip()
    channel = request.form.get("channel", "email")
    persona = request.form.get("persona") or None
    raw_min = request.form.get("secret_min_price", "").strip()
    if not name or channel not in CHANNELS or (persona and persona not in PERSONAS):
        return redirect(url_for("seller.contacts", error="Give a name and pick a valid channel and persona."))
    try:
        secret_min = float(raw_min) if raw_min else None
    except ValueError:
        return redirect(url_for("seller.contacts", error="The secret lowest price must be a number."))
    default_address = f"{name.lower().replace(' ', '.')}@example.com" if channel == "email" else "+971 50 000 0000"
    contact = Contact(name=name, channel=channel, persona=persona, secret_min_price=secret_min,
                      address=request.form.get("address", "").strip() or default_address)
    db.session.add(contact)
    db.session.commit()
    return redirect(url_for("seller.thread", contact_id=contact.id))


@bp.route("/<int:contact_id>")
def thread(contact_id):
    contact = db.session.get(Contact, contact_id) or abort(404)
    _mark_fund_messages_read(contact_id)
    messages = _thread(contact_id)
    return render_template("seller/thread.html", contact=contact, messages=messages,
                           reply_subject=_reply_subject(messages), ai=request.args.get("ai"))


@bp.route("/<int:contact_id>/messages")
def thread_messages(contact_id):
    """HTMX partial, polled every 3 s by the thread page."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    _mark_fund_messages_read(contact_id)
    return render_template("seller/_messages.html", contact=contact, messages=_thread(contact_id))


@bp.route("/<int:contact_id>/reply", methods=["POST"])
def reply(contact_id):
    """A human answers as the seller. The message goes to the fund through the dummy channel."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    body = request.form.get("body", "").strip()
    if not body:
        return ("Write a message first.", 400)
    messages = _thread(contact_id)
    msg = Message(contact_id=contact.id, direction="in", body=body,
                  deal_id=next((m.deal_id for m in reversed(messages) if m.deal_id), None))
    if contact.channel == "email":
        msg.subject = request.form.get("subject", "").strip() or _reply_subject(messages)
    DummyChannel("seller").send(msg)

    if request.headers.get("HX-Request"):
        return render_template("seller/_messages.html", contact=contact, messages=_thread(contact_id))
    return redirect(url_for("seller.thread", contact_id=contact.id))


@bp.route("/<int:contact_id>/ai-reply", methods=["POST"])
def ai_reply(contact_id):
    """WP 3D: let this contact's AI persona answer the fund's latest message now."""
    from ..agents.personas import respond

    contact = db.session.get(Contact, contact_id) or abort(404)
    msg = respond(contact)
    if request.headers.get("HX-Request"):
        return render_template("seller/_messages.html", contact=contact, messages=_thread(contact_id))
    return redirect(url_for("seller.thread", contact_id=contact.id, ai="replied" if msg else "silent"))


@bp.route("/ai-reply-all", methods=["POST"])
def ai_reply_all():
    """WP 3D: every AI persona with an unanswered fund message replies once (6D makes this automatic)."""
    from ..agents.personas import respond, waiting_contacts

    sent = sum(respond(c) is not None for c in waiting_contacts())
    return redirect(url_for("seller.contacts", ai_replies=sent))


def _reply_subject(messages: list[Message]) -> str:
    last = next((m.subject for m in reversed(messages) if m.subject), None)
    if not last:
        return "Re: your message"
    return last if last.lower().startswith("re:") else f"Re: {last}"
