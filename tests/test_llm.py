"""llm.py: one place for LLM calls (JSON, retry once, safe fallback, mock mode)."""
from types import SimpleNamespace

import pytest

from alphadesk import create_app, llm
from alphadesk.models import Event, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": False,
                      "LLM_API_KEY": "test-key", "LLM_MODEL": "test-model"})
    with app.app_context():
        db.create_all()
        yield app


class FakeClient:
    """Stands in for openai.OpenAI: returns the queued replies (str) or raises the queued exceptions."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=item))])


def use(monkeypatch, client):
    monkeypatch.setattr(llm, "_get_client", lambda: client)
    return client


def test_mock_mode_returns_the_mock_answer():
    app = create_app({"TESTING": True, "MOCK": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        assert llm.is_mock()
        assert llm.chat("s", "u", mock="fixed") == "fixed"
        with pytest.raises(llm.LLMUnavailable):
            llm.chat("s", "u")
        assert llm.chat_json("s", "u", fallback={"ok": False}, mock={"ok": True}) == {"ok": True}


def test_no_api_key_counts_as_mock():
    app = create_app({"TESTING": True, "MOCK": False, "LLM_API_KEY": "", "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        assert llm.is_mock()


def test_chat_sends_model_messages_and_json_mode(app, monkeypatch):
    client = use(monkeypatch, FakeClient('{"a": 1}'))
    assert llm.chat("system text", "user text", json_mode=True) == '{"a": 1}'
    call = client.calls[0]
    assert call["model"] == "test-model"
    assert call["messages"][0] == {"role": "system", "content": "system text"}
    assert call["response_format"] == {"type": "json_object"}


def test_chat_json_retries_once_then_succeeds(app, monkeypatch):
    client = use(monkeypatch, FakeClient("not json at all", '```json\n{"decision": "pass"}\n```'))
    assert llm.chat_json("s", "u", fallback={"decision": "block"}, required=("decision",)) == {"decision": "pass"}
    assert len(client.calls) == 2


def test_chat_json_falls_back_to_the_safe_default_and_logs(app, monkeypatch):
    use(monkeypatch, FakeClient('{"wrong": 1}', RuntimeError("rate limited")))
    result = llm.chat_json("s", "u", fallback={"decision": "block"}, required=("decision",), agent="guard")
    assert result == {"decision": "block", "_fallback": True}
    event = Event.query.filter_by(agent="guard").one()
    assert "safe default" in event.message and len(event.data["problems"]) == 2
    assert "missing keys: decision" in event.data["problems"][0]
    assert "rate limited" in event.data["problems"][1]


def test_validate_hook_and_fallback_is_a_copy(app, monkeypatch):
    use(monkeypatch, FakeClient('{"price": 5}', '{"price": 7}'))
    fallback = {"price": None, "nested": {"x": 1}}
    result = llm.chat_json("s", "u", fallback=fallback, validate=lambda d: "price changed" if d["price"] != 10 else None)
    assert result["_fallback"] is True
    result["nested"]["x"] = 2
    assert fallback == {"price": None, "nested": {"x": 1}}  # the caller's default is never modified


def test_parse_json():
    assert llm.parse_json('Sure! {"a": [1, 2]} hope that helps') == {"a": [1, 2]}
    with pytest.raises(ValueError):
        llm.parse_json("[1, 2]")
    with pytest.raises(ValueError):
        llm.parse_json("no json here")
