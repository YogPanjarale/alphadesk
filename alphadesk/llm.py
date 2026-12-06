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
        why under `agent`. It never raises. The retry tells the model why its first answer was rejected.

WP 8A (real LLM): reasoning models (gpt-oss) get reasoning_effort="low" and some extra max_tokens; calls are
paced from the provider's x-ratelimit-* headers and a 429 waits (Retry-After) and tries again, within
RATE_WAIT_BUDGET_S. Every call is logged on the `alphadesk.llm` logger (time, tokens, finish reason).
"""
import copy
import json
import logging
import re
import threading
import time

from flask import current_app, has_app_context

from .config import Config

TIMEOUT_S = 30
_log = logging.getLogger(__name__)
_client = None
_client_key = None

# WP 8A, real LLM (Groq, openai/gpt-oss-120b). Reasoning models spend part of max_tokens on hidden reasoning:
# at the default effort a 400-token answer often ran out before the JSON ("Failed to validate JSON"). "low"
# effort answers in about 0.6 s and leaves the budget for the answer; REASONING_HEADROOM covers the rest.
REASONING_EFFORT = {"openai/gpt-oss": "low"}  # model-name prefix -> reasoning_effort sent with each call
REASONING_HEADROOM = 200
# Rate limits (Groq free tier: 8,000 tokens per minute, 1,000 requests per day). The scheduler's jobs and the
# clicks share one budget, so calls are paced from the x-ratelimit-* headers, and a 429 waits and tries again.
# A call never waits more than RATE_WAIT_BUDGET_S in total; after that it fails and chat_json falls back.
RATE_WAIT_BUDGET_S = 25.0
RATE_RETRIES = 3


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


# ---------- pacing (shared by every thread of this process) ----------

class _RateLimits:
    """What the provider last said about the token budget, minus what calls in flight have reserved."""

    def __init__(self):
        self.lock = threading.Lock()
        self.limit = None  # tokens per minute
        self.remaining = None
        self.seen_at = 0.0

    def update(self, headers) -> None:
        try:
            limit = int(headers.get("x-ratelimit-limit-tokens"))
            remaining = int(headers.get("x-ratelimit-remaining-tokens"))
        except (TypeError, ValueError):
            return
        with self.lock:
            self.limit, self.remaining, self.seen_at = limit, remaining, time.monotonic()

    def reserve(self, tokens: int) -> float:
        """Seconds to wait before a call that may use `tokens` (0 = go now). Reserves them when it can go."""
        with self.lock:
            if not self.limit or self.remaining is None:
                return 0.0
            per_s = self.limit / 60.0
            now = time.monotonic()
            available = min(self.limit, self.remaining + (now - self.seen_at) * per_s)
            need = min(tokens, self.limit)
            if available >= need:
                self.remaining, self.seen_at = available - need, now
                return 0.0
            return (need - available) / per_s + 0.2


_rates = _RateLimits()


def _on_response(response) -> None:  # httpx event hook: every reply carries the current budget
    _rates.update(response.headers)


def _retry_after(exc) -> float | None:
    """Seconds the provider asks us to wait after a 429, from the header or its message ("try again in 7.4s")."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)(ms|s)", str(exc))
    if m:
        seconds = float(m.group(2)) / (1000 if m.group(3) == "ms" else 1)
        return seconds + 60 * int(m.group(1) or 0)
    return None


def _is_rate_limit(exc) -> bool:
    return getattr(exc, "status_code", None) == 429 or type(exc).__name__ == "RateLimitError"


def _get_client():
    global _client, _client_key
    import httpx
    from openai import OpenAI

    key = (_setting("LLM_BASE_URL"), _setting("LLM_API_KEY"))
    if _client is None or _client_key != key:
        http = httpx.Client(timeout=TIMEOUT_S, event_hooks={"response": [_on_response]})
        _client = OpenAI(base_url=key[0], api_key=key[1], timeout=TIMEOUT_S, max_retries=0, http_client=http)
        _client_key = key
    return _client


def _model_kwargs(model: str, max_tokens: int) -> dict:
    for prefix, effort in REASONING_EFFORT.items():
        if (model or "").startswith(prefix):
            return {"reasoning_effort": effort, "max_tokens": max_tokens + REASONING_HEADROOM}
    return {"max_tokens": max_tokens}


def chat(system: str, user: str, json_mode: bool = False, mock: str | None = None,
         temperature: float = 0.7, max_tokens: int = 400) -> str:
    """One call to the LLM. Returns the reply text. Waits for the rate limit (at most RATE_WAIT_BUDGET_S)."""
    if is_mock():
        if mock is None:
            raise LLMUnavailable("mock mode or no LLM_API_KEY, and no mock answer")
        return mock
    model = _setting("LLM_MODEL")
    kwargs = _model_kwargs(model, max_tokens)
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    estimate = (len(system) + len(user)) // 3 + kwargs["max_tokens"]  # the provider counts prompt + max_tokens
    started = time.monotonic()
    waited = 0.0
    attempt = 0
    while True:
        pause = _rates.reserve(estimate)
        if pause:
            if waited + pause > RATE_WAIT_BUDGET_S:
                _log.warning("LLM call skipped: the token budget needs %.1f s more", pause)
                raise LLMError(f"rate limit: no token budget for {pause:.0f} s")
            _log.info("LLM call waits %.1f s for the token budget", pause)
            time.sleep(pause)
            waited += pause
            continue
        attempt += 1
        try:
            resp = _get_client().chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=temperature,
                **kwargs,
            )
            text = resp.choices[0].message.content
        except Exception as exc:
            wait = _retry_after(exc) if _is_rate_limit(exc) else None
            if wait is not None and attempt <= RATE_RETRIES and waited + wait <= RATE_WAIT_BUDGET_S:
                _log.warning("LLM rate limited (429), waiting %.1f s and trying again", wait)
                time.sleep(wait + 0.2)
                waited += wait + 0.2
                continue
            _log.warning("LLM call failed after %.1f s: %s", time.monotonic() - started,
                         f"{type(exc).__name__}: {exc}"[:200])
            raise LLMError(f"{type(exc).__name__}: {exc}"[:300]) from exc
        break
    usage = getattr(resp, "usage", None)
    _log.info("LLM call %.1f s (waited %.1f s), finish=%s, tokens=%s", time.monotonic() - started, waited,
              getattr(resp.choices[0], "finish_reason", None), getattr(usage, "total_tokens", None))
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
    ask = user
    for attempt in (1, 2):
        try:
            data = parse_json(chat(system, ask, json_mode=True, mock=mock_text,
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
            _log.warning("LLM answer for %s unusable (attempt %d): %s", agent, attempt, str(exc)[:200])
            if not isinstance(exc, LLMError):  # WP 8A: say what was wrong, so the retry can fix it
                ask = (f"{user}\n\nYour previous answer was rejected because: {str(exc)[:200]}. "
                       "Answer again and follow every rule.")

    result = copy.deepcopy(fallback)
    result["_fallback"] = True
    if has_app_context():
        from .models import log

        log(agent, "LLM answer unusable, used the safe default", problems=problems)
    return result
