"""Seller Sim (/seller): dummy sellers, each an AI persona or a teammate who has taken over.

WP 2D: contact list, thread view (email or WhatsApp style), and a human reply box. Messages go through
`DummyChannel("seller")`, so the fund platform receives them exactly as it would from a real seller.
Both pages poll an HTMX partial every 3 s, so messages from the fund appear without reloading.

This is the seller side: it may show `Contact.secret_min_price`. Buyer-side code must never import it.

WP 6D: AI personas answer by themselves after a short delay (`personas.auto_reply_tick`, run by the scheduler).
Each contact has a **Take over / Hand back to AI** button (sets `Contact.human_takeover`, logged under agent
`takeover`), and `/seller/` has a global switch for the `seller_auto_reply` setting (logged under `seller`).
Decision R7: while the AI persona is in control, the reply box is disabled with a hint to Take over first.
A hand reply that arrives anyway (an old form, a script) takes the contact over first, so the AI never
answers on top of a teammate.
"""
from flask import Blueprint, abort, redirect, render_template, request, url_for

from ..agents.personas import AUTO_REPLY_SETTING, auto_reply_on, auto_reply_status
from ..channel import DummyChannel
from ..models import Contact, Message, Setting, db, log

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
            "auto": auto_reply_status(c),
        })
    # Conversations with the newest message first, then contacts without messages.
    rows.sort(key=lambda r: (r["last"] is None, -(r["last"].id if r["last"] else 0)))
    return rows


def _ai_in_control(contact: Contact) -> bool:
    """An AI persona answers this contact (it has a persona and no teammate took it over)."""
    return contact.persona in PERSONAS and not contact.human_takeover


def _deal_id(contact_id: int):
    """The contact's deal: from its delivered messages, else (WP 8B: a Take over before the first message is
    delivered) its newest deal, so the takeover shows on that deal's history and replay."""
    from ..models import Deal

    found = next((m.deal_id for m in reversed(_thread(contact_id)) if m.deal_id), None)
    if found is None:
        deal = Deal.query.filter_by(contact_id=contact_id).order_by(Deal.id.desc()).first()
        found = deal.id if deal else None
    return found


def _set_takeover(contact: Contact, on: bool, why: str = "") -> None:
    """Take over (on) or hand back to the AI (off), logged under agent `takeover` (workflow node seller_human)."""
    if bool(contact.human_takeover) == on:
        return
    contact.human_takeover = on
    persona = (contact.persona or "no persona").capitalize()
    text = (f"A teammate took over {contact.name} ({persona}){why}: the AI persona stops replying" if on else
            f"{contact.name} handed back to the AI persona ({persona}): it answers on its own again")
    log("takeover", text, deal_id=_deal_id(contact.id), contact_id=contact.id, human_takeover=on,
        persona=contact.persona)
    db.session.commit()


def _score(contact_id: int):
    """WP 7E: the fund's score on this seller's agreed deal (SPEC §10 scene 1:30). Seller side: uses the secret."""
    from ..models import Deal
    from ..scoring import deal_score

    deal_id = _deal_id(contact_id)
    return deal_score(db.session.get(Deal, deal_id)) if deal_id else None


def _messages_partial(contact: Contact):
    return render_template("seller/_messages.html", contact=contact, messages=_thread(contact.id),
                           auto=auto_reply_status(contact), score=_score(contact.id))


def _back(contact: Contact | None = None):
    """Where a control button returns to: the contact list (back=list) or the contact's thread."""
    if contact is None or request.form.get("back") == "list":
        return redirect(url_for("seller.contacts"))
    return redirect(url_for("seller.thread", contact_id=contact.id))


@bp.route("/")
def contacts():
    return render_template("seller/contacts.html", personas=PERSONAS, channels=CHANNELS, auto_on=auto_reply_on(),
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
    return render_template("seller/thread.html", contact=contact, messages=messages, score=_score(contact_id),
                           reply_subject=_reply_subject(messages), ai=request.args.get("ai"),
                           auto=auto_reply_status(contact), auto_on=auto_reply_on(),
                           ai_in_control=_ai_in_control(contact), currency=_contact_currency(contact_id))


def _contact_currency(contact_id: int) -> str | None:
    """WP 11A (display): the currency of the listing this seller sells, for the secret price label. None if no
    listing is linked yet."""
    from ..models import Lead

    lead = Lead.query.filter_by(contact_id=contact_id).order_by(Lead.id.desc()).first()
    return lead.currency if lead is not None else None


@bp.route("/<int:contact_id>/messages")
def thread_messages(contact_id):
    """HTMX partial, polled every 3 s by the thread page."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    _mark_fund_messages_read(contact_id)
    return _messages_partial(contact)


@bp.route("/<int:contact_id>/takeover", methods=["POST"])
def take_over(contact_id):
    """WP 6D: a teammate answers this seller by hand from now on; the AI persona stops (mid-thread is fine)."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    _set_takeover(contact, True)
    return _back(contact)


@bp.route("/<int:contact_id>/handback", methods=["POST"])
def hand_back(contact_id):
    """WP 6D: give the contact back to its AI persona; it answers the fund's latest message after its delay."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    if contact.persona not in PERSONAS:
        return ("This contact has no AI persona to hand back to.", 400)
    _set_takeover(contact, False)
    return _back(contact)


@bp.route("/auto-reply", methods=["POST"])
def auto_reply_switch():
    """WP 6D: the global switch. Off = no persona answers on its own (the manual buttons still work)."""
    on = request.form.get("on") == "1"
    row = db.session.get(Setting, AUTO_REPLY_SETTING)
    if row is None:
        db.session.add(Setting(key=AUTO_REPLY_SETTING, value=on))
    else:
        row.value = on
    log("seller", f"AI auto-reply switched {'on' if on else 'off'} for every persona", seller_auto_reply=on)
    db.session.commit()
    contact = db.session.get(Contact, request.form.get("contact_id", type=int) or 0)
    return _back(contact)


@bp.route("/<int:contact_id>/reply", methods=["POST"])
def reply(contact_id):
    """A human answers as the seller. The message goes to the fund through the dummy channel."""
    contact = db.session.get(Contact, contact_id) or abort(404)
    body = request.form.get("body", "").strip()
    if not body:
        return ("Write a message first.", 400)
    if _ai_in_control(contact):  # R7: the box is disabled in the page; a reply that comes anyway takes over
        _set_takeover(contact, True, why=" by replying by hand")
    messages = _thread(contact_id)
    msg = Message(contact_id=contact.id, direction="in", body=body,
                  deal_id=next((m.deal_id for m in reversed(messages) if m.deal_id), None))
    if contact.channel == "email":
        msg.subject = request.form.get("subject", "").strip() or _reply_subject(messages)
    DummyChannel("seller").send(msg)

    if request.headers.get("HX-Request"):
        return _messages_partial(contact)
    return redirect(url_for("seller.thread", contact_id=contact.id))


@bp.route("/<int:contact_id>/ai-reply", methods=["POST"])
def ai_reply(contact_id):
    """WP 3D: let this contact's AI persona answer the fund's latest message now."""
    from ..agents.personas import respond

    contact = db.session.get(Contact, contact_id) or abort(404)
    msg = respond(contact)
    if request.headers.get("HX-Request"):
        return _messages_partial(contact)
    return redirect(url_for("seller.thread", contact_id=contact.id, ai="replied" if msg else "silent"))


@bp.route("/ai-reply-all", methods=["POST"])
def ai_reply_all():
    """WP 3D: every AI persona with an unanswered fund message replies once, now (6D: also automatic)."""
    from ..agents.personas import respond, waiting_contacts

    sent = sum(respond(c) is not None for c in waiting_contacts())
    return redirect(url_for("seller.contacts", ai_replies=sent))


def _reply_subject(messages: list[Message]) -> str:
    last = next((m.subject for m in reversed(messages) if m.subject), None)
    if not last:
        return "Re: your message"
    return last if last.lower().startswith("re:") else f"Re: {last}"
