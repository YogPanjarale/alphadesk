"""One place for LLM calls (session 3). Use any OpenAI-compatible endpoint (Groq or Gemini).

Pattern: ask for JSON, parse into a dataclass or dict, retry once, then fall back to a SAFE default
(pass / block), never to an action. The LLM writes text and makes choices; Python sets every number.
In mock mode (ALPHADESK_MOCK=1) return fixed answers so the offline demo and tests work.
"""


def chat(system: str, user: str, json_mode: bool = False) -> str:
    raise NotImplementedError("Session 3")
