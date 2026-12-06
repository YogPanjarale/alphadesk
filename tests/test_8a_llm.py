"""WP 8A: what the real LLM (Groq, openai/gpt-oss-120b) broke in llm.py, pinned with a fake client.

  - reasoning models spent the whole max_tokens on hidden reasoning ("Failed to validate JSON"): they now get
    reasoning_effort="low" and extra tokens; other models are called as before;
  - 429s (8,000 tokens per minute) made agents fall back: a 429 now waits (Retry-After) and tries again, and
    calls are paced from the x-ratelimit-* headers; past the wait budget it still fails SAFELY (fallback);
  - the retry now tells the model why its first answer was rejected.
"""
from types import SimpleNamespace

import httpx
import openai
import pytest

from alphadesk import config, create_app, llm
from alphadesk.models import Event, db


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:", "MOCK": False,
                      "LLM_API_KEY": "test-key", "LLM_MODEL": "openai/gpt-oss-120b"})
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture(autouse=True)
def fresh_rates(monkeypatch):
    monkeypatch.setattr(llm, "_rates", llm._RateLimits())


@pytest.fixture
def sleeps(monkeypatch):
    """A fake clock for llm.py: sleeping moves it on at once."""
    slept, now = [], [1000.0]

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(llm, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: now[0]))
    return slept


def rate_limited(retry_after="2"):
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    response = httpx.Response(429, headers=headers, request=httpx.Request("POST", "http://llm.test/chat"))
    return openai.RateLimitError("Rate limit reached ... Please try again in 7.4s.", response=response, body=None)


class FakeClient:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.replies.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=item), finish_reason="stop")],
                               usage=SimpleNamespace(total_tokens=120))


def use(monkeypatch, *replies):
    client = FakeClient(*replies)
    monkeypatch.setattr(llm, "_get_client", lambda: client)
    return client


def test_default_model_is_gpt_oss_120b():
    import inspect

    assert 'os.getenv("LLM_MODEL", "openai/gpt-oss-120b")' in inspect.getsource(config)


def test_reasoning_model_gets_low_effort_and_headroom(app, monkeypatch):
    client = use(monkeypatch, '{"a": 1}')
    llm.chat("s", "u", json_mode=True, max_tokens=400)
    call = client.calls[0]
    assert call["reasoning_effort"] == "low"
    assert call["max_tokens"] == 400 + llm.REASONING_HEADROOM


def test_other_models_are_called_as_before(app, monkeypatch):
    app.config["LLM_MODEL"] = "llama-3.3-70b-versatile"
    client = use(monkeypatch, '{"a": 1}')
    llm.chat("s", "u", max_tokens=300)
    assert "reasoning_effort" not in client.calls[0] and client.calls[0]["max_tokens"] == 300


def test_a_429_waits_and_tries_again(app, monkeypatch, sleeps):
    client = use(monkeypatch, rate_limited("2"), '{"decision": "pass"}')
    assert llm.chat_json("s", "u", fallback={"decision": "block"}, required=("decision",)) == {"decision": "pass"}
    assert len(client.calls) == 2 and sleeps and 2 <= sleeps[0] < 3


def test_a_429_past_the_wait_budget_falls_back_safely(app, monkeypatch, sleeps):
    use(monkeypatch, rate_limited("3600"), rate_limited("3600"))  # the daily limit: don't wait an hour
    result = llm.chat_json("s", "u", fallback={"decision": "block"}, required=("decision",), agent="risk_agent")
    assert result == {"decision": "block", "_fallback": True} and not sleeps
    assert "RateLimitError" in Event.query.filter_by(agent="risk_agent").one().data["problems"][0]


def test_retry_after_from_the_message():
    assert llm._retry_after(rate_limited(None)) == pytest.approx(7.4)
    assert llm._retry_after(RuntimeError("try again in 1m2.5s")) == pytest.approx(62.5)
    assert llm._retry_after(RuntimeError("try again in 450ms")) == pytest.approx(0.45)
    assert llm._retry_after(RuntimeError("boom")) is None


def test_calls_are_paced_from_the_rate_limit_headers(app, monkeypatch, sleeps):
    llm._rates.update({"x-ratelimit-limit-tokens": "6000", "x-ratelimit-remaining-tokens": "100"})
    use(monkeypatch, '{"a": 1}')
    assert llm.chat("s" * 300, "u", max_tokens=400) == '{"a": 1}'
    assert sleeps and sleeps[0] > 1  # waited for the budget to refill (100 tokens/s) before calling


def test_no_budget_within_the_wait_limit_raises(app, monkeypatch, sleeps):
    llm._rates.update({"x-ratelimit-limit-tokens": "60", "x-ratelimit-remaining-tokens": "0"})  # 1 token/s
    client = use(monkeypatch, '{"a": 1}')
    with pytest.raises(llm.LLMError, match="rate limit"):
        llm.chat("s", "u", max_tokens=400)
    assert client.calls == []


def test_reserve_takes_tokens_so_parallel_calls_queue():
    rates = llm._RateLimits()
    rates.update({"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "1500"})
    assert rates.reserve(1000) == 0.0
    assert rates.reserve(1000) > 0  # the first call's tokens are taken until the next headers arrive


def test_the_retry_says_why_the_first_answer_was_rejected(app, monkeypatch):
    client = use(monkeypatch, '{"message": "Would you take $900?"}', '{"message": "Would you take $800?"}')
    result = llm.chat_json("s", "Offer: $800", fallback={"message": "template"}, required=("message",),
                           validate=lambda d: None if "$800" in d["message"] else "the offer must be $800")
    assert result == {"message": "Would you take $800?"}
    first, second = (c["messages"][1]["content"] for c in client.calls)
    assert first == "Offer: $800"
    assert second.startswith("Offer: $800") and "rejected because: the offer must be $800" in second


def test_network_errors_retry_with_the_same_question(app, monkeypatch):
    client = use(monkeypatch, RuntimeError("connection reset"), '{"a": 1}')
    assert llm.chat_json("s", "u", fallback={}, required=("a",)) == {"a": 1}
    assert client.calls[1]["messages"][1]["content"] == "u"
