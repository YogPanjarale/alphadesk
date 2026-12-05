"""Seller Sim (/seller): dummy sellers, each an AI persona or a teammate who has taken over."""
from flask import Blueprint, abort, render_template

from ..models import Contact, Message, db

bp = Blueprint("seller", __name__)


@bp.route("/")
def contacts():
    return render_template("seller/contacts.html", contacts=Contact.query.all())


@bp.route("/<int:contact_id>")
def thread(contact_id):
    contact = db.session.get(Contact, contact_id) or abort(404)
    messages = Message.query.filter_by(contact_id=contact_id, status="sent").order_by(Message.created_at).all()
    return render_template("seller/thread.html", contact=contact, messages=messages)
