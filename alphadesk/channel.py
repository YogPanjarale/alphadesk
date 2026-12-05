"""Message channel (WP 2C). The Closer only ever talks to a Channel, so a real Gmail or WhatsApp
plug-in can replace DummyChannel later without changing any agent.

MVP: DummyChannel stores everything in the Message table. Nothing leaves the app.

Each side of a conversation holds its own channel:

    fund = DummyChannel("fund")      # Closer / approvals: sends "out" messages, receives "in"
    seller = DummyChannel("seller")  # Seller Sim (personas, human takeover): sends "in", receives "out"

`send()` is the moment a message leaves its side: call it only after approval (WP 4D). It marks the
message `sent`, saves it and commits, so the other platform sees it on its next poll.

`receive()` returns raw message objects. Inbound (seller → fund) bodies are UNTRUSTED: they must go
through `guard.check()` and only `agents/reader.py` may read them (AGENTS.md rules 7 and 8).
"""
from typing import Protocol

from .models import Contact, Message, db, log

SIDES = ("fund", "seller")
_DIRECTION = {"fund": "out", "seller": "in"}  # Message.direction written by each side


class Channel(Protocol):
    def send(self, message: Message) -> None: ...

    def receive(self, since_id: int = 0) -> list[Message]: ...


class DummyChannel:
    def __init__(self, side: str = "fund"):
        if side not in SIDES:
            raise ValueError(f"side must be one of {SIDES}, not {side!r}")
        self.side = side
        self.direction = _DIRECTION[side]
        self.other_direction = _DIRECTION["seller" if side == "fund" else "fund"]

    def send(self, message: Message) -> None:
        """Deliver `message` to the other side: save it as `sent` and commit."""
        if not message.contact_id:
            raise ValueError("a message needs a contact_id")
        if not (message.body or "").strip():
            raise ValueError("a message needs a body")
        if message.status in ("sent", "rejected"):
            raise ValueError(f"message is already {message.status}")
        if message.direction and message.direction != self.direction:
            raise ValueError(f"the {self.side} side can only send {self.direction!r} messages")

        contact = db.session.get(Contact, message.contact_id)
        if contact is None:
            raise ValueError(f"no contact with id {message.contact_id}")

        message.direction = self.direction
        message.channel = message.channel or contact.channel or "email"
        message.status = "sent"
        message.read = False
        db.session.add(message)
        db.session.flush()  # assigns message.id for the log
        route = f"fund → {contact.name}" if self.side == "fund" else f"{contact.name} → fund"
        log("channel", f"Message sent ({route}, {message.channel})", deal_id=message.deal_id, message_id=message.id, contact_id=contact.id,
            direction=message.direction, channel=message.channel)
        db.session.commit()

    def receive(self, since_id: int = 0) -> list[Message]:
        """Messages the other side has sent with id > since_id, oldest first.

        Poll with the highest id you have already seen. Draft, pending and rejected messages are
        never delivered.
        """
        return (Message.query
                .filter(Message.direction == self.other_direction, Message.status == "sent", Message.id > since_id)
                .order_by(Message.id)
                .all())
