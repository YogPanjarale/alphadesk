"""Message channel (WP 2C). The Closer only ever talks to a Channel, so a real Gmail or WhatsApp
plug-in can replace DummyChannel later without changing any agent.

MVP: DummyChannel stores everything in the Message table. Nothing leaves the app.
"""
from typing import Protocol

from .models import Message


class Channel(Protocol):
    def send(self, message: Message) -> None: ...

    def receive(self, since_id: int = 0) -> list[Message]: ...


class DummyChannel:
    def send(self, message: Message) -> None:
        raise NotImplementedError("WP 2C")

    def receive(self, since_id: int = 0) -> list[Message]:
        raise NotImplementedError("WP 2C")
