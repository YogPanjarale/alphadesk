"""One place for LLM calls (session 3). Use any OpenAI-compatible endpoint (Groq or Gemini).

Pattern: ask for JSON, parse into a dataclass or dict, retry once, then fall back to a SAFE default
(pass / block), never to an action. The LLM writes text and makes choices; Python sets every number.
In mock mode (ALPHADESK_MOCK=1) return fixed answers so the offline demo and tests work.

Two functions:

    chat(system, user, json_mode=False, mock=None) -> str
        One raw call. In mock mode, or with no LLM_API_KEY, it returns `mock` (or raises LLMUnavailable
        when no mock answer was given). Network and API errors raise LLMError.

    chat_json(system, user, *, required=(), fallback, mock=None, agent="llm", validate=None) -> dict
        What agents should use. Asks for a JSON object, checks the `required` keys (and `validate`, if
        given), retries once, and otherwise returns `fallback` (copied) with "_fallback": True and logs
        why under `agent`. It never raises.
"""
import copy
import json
import re

from flask import current_app, has_app_context

from .config import Config

TIMEOUT_S = 30
_client = None
_client_key = None


class LLMError(Exception):
    """The LLM call failed (network, auth, quota, bad response)."""


class LLMUnavailable(LLMError):
    """No LLM to call: mock mode, or no API key, and no mock answer given."""


def _setting(key: str, default=None):
    if has_app_context():
        return current_app.config.get(key, default)
    return getattr(Config, key, default)


def is_mock() -> bool:
    return bool(_setting("MOCK", True)) or not _setting("LLM_API_KEY", "")


def _get_client():
    global _client, _client_key
    from openai import OpenAI

    key = (_setting("LLM_BASE_URL"), _setting("LLM_API_KEY"))
    if _client is None or _client_key != key:
        _client = OpenAI(base_url=key[0], api_key=key[1], timeout=TIMEOUT_S, max_retries=0)
        _client_key = key
    return _client


def chat(system: str, user: str, json_mode: bool = False, mock: str | None = None,
         temperature: float = 0.7, max_tokens: int = 400) -> str:
    """One call to the LLM. Returns the reply text."""
    if is_mock():
        if mock is None:
            raise LLMUnavailable("mock mode or no LLM_API_KEY, and no mock answer")
        return mock
    kwargs = {"response_format": {"type": "json_object"}} if json_mode else {}
    try:
        resp = _get_client().chat.completions.create(
            model=_setting("LLM_MODEL"),
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        text = resp.choices[0].message.content
    except Exception as exc:
        raise LLMError(f"{type(exc).__name__}: {exc}"[:300]) from exc
    if not text:
        raise LLMError("empty reply")
    return text


def parse_json(text: str) -> dict:
    """The first JSON object in `text` (models sometimes wrap it in ``` fences or prose)."""
    text = text.strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError("no JSON object in the reply") from None
        value = json.loads(match.group(0))
    if not isinstance(value, dict):
        raise ValueError("the reply is JSON but not an object")
    return value


def chat_json(system: str, user: str, *, fallback: dict, required: tuple = (), mock: dict | None = None,
              agent: str = "llm", validate=None, temperature: float = 0.7, max_tokens: int = 400) -> dict:
    """Ask for a JSON object; check it; retry once; else return the safe `fallback`. Never raises."""
    system = system + "\n\nAnswer with one JSON object only, no other text."
    mock_text = json.dumps(mock) if mock is not None else None
    problems = []
    for attempt in (1, 2):
        try:
            data = parse_json(chat(system, user, json_mode=True, mock=mock_text,
                                   temperature=temperature, max_tokens=max_tokens))
            missing = [k for k in required if k not in data]
            if missing:
                raise ValueError(f"missing keys: {', '.join(missing)}")
            if validate is not None:
                problem = validate(data)
                if problem:
                    raise ValueError(problem)
            return data
        except LLMUnavailable as exc:
            problems.append(str(exc))
            break  # retrying won't help
        except (LLMError, ValueError, json.JSONDecodeError) as exc:
            problems.append(f"attempt {attempt}: {exc}"[:300])

    result = copy.deepcopy(fallback)
    result["_fallback"] = True
    if has_app_context():
        from .models import log

        log(agent, "LLM answer unusable, used the safe default", problems=problems)
    return result
