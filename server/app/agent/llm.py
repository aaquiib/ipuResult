"""The model behind the two LLM steps (understand, write_sql), with a spend cap.

Two providers, picked from the configuration (see app/config.py):
  - OpenAI (default model gpt-4.1-mini), over plain HTTPS with `requests`;
  - Groq, through langchain-groq's ChatGroq.

Both expose the same two calls: ``.invoke(messages) -> AIMessage`` and
``.with_structured_output(Model).invoke(messages) -> Model``.

OpenAI calls are paid, so every call's token usage is added to a small JSON
ledger (LLM_USAGE_FILE) and calls stop once the estimated spend reaches
LLM_SPEND_CAP_USD. The ledger survives restarts.
"""
import json
import threading
import time
from pathlib import Path

import groq
import requests
from langchain_core.messages import AIMessage

from app.config import (LLM_API_KEY, LLM_MODEL, LLM_PRICE_PER_M, LLM_PROVIDER, LLM_SPEND_CAP_USD,
                        LLM_USAGE_FILE)


class LLMRateLimit(Exception):
    pass


class LLMRefusal(Exception):
    pass


class SpendCapReached(RuntimeError):
    pass


# Every `except RateLimitError` / `except BadRequestError` catches both providers.
RateLimitError = (groq.RateLimitError, LLMRateLimit)
BadRequestError = (groq.BadRequestError, LLMRefusal)

_lock = threading.Lock()
_usage = {"calls": 0, "input": 0, "cached": 0, "output": 0}
if LLM_USAGE_FILE and Path(LLM_USAGE_FILE).exists():
    _usage.update(json.loads(Path(LLM_USAGE_FILE).read_text()))


def spent_usd():
    p = LLM_PRICE_PER_M
    return ((_usage["input"] - _usage["cached"]) * p["input"] + _usage["cached"] * p["cached"]
            + _usage["output"] * p["output"]) / 1e6


def _record(usage):
    with _lock:
        _usage["calls"] += 1
        _usage["input"] += usage.get("prompt_tokens", 0)
        _usage["output"] += usage.get("completion_tokens", 0)
        _usage["cached"] += (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        if LLM_USAGE_FILE:
            Path(LLM_USAGE_FILE).parent.mkdir(parents=True, exist_ok=True)
            Path(LLM_USAGE_FILE).write_text(json.dumps(_usage))


def strict_schema(schema):
    """OpenAI strict structured output: every property listed as required (optional ones stay
    nullable), no extra properties, no defaults."""
    if isinstance(schema, dict):
        schema = {k: strict_schema(v) for k, v in schema.items() if k != "default"}
        if "properties" in schema:
            schema["required"] = list(schema["properties"])
            schema["additionalProperties"] = False
        return schema
    if isinstance(schema, list):
        return [strict_schema(v) for v in schema]
    return schema


class OpenAIChat:
    """A minimal stand-in for ChatGroq: .invoke(messages) -> AIMessage, and
    .with_structured_output(Model).invoke(messages) -> a validated Model."""
    ROLES = {"system": "system", "human": "user", "ai": "assistant"}

    def __init__(self, model, api_key, schema=None, max_tokens=2048):
        self.model, self.api_key, self.schema, self.max_tokens = model, api_key, schema, max_tokens

    def with_structured_output(self, schema):
        return OpenAIChat(self.model, self.api_key, schema, self.max_tokens)

    def invoke(self, messages):
        if spent_usd() >= LLM_SPEND_CAP_USD:
            raise SpendCapReached(f"LLM spend cap reached (${spent_usd():.3f} of ${LLM_SPEND_CAP_USD:.2f})")
        body = {"model": self.model, "temperature": 0, "max_tokens": self.max_tokens,
                "messages": [{"role": self.ROLES[m.type], "content": m.content} for m in messages]}
        if self.schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": self.schema.__name__, "strict": True,
                "schema": strict_schema(self.schema.model_json_schema())}}
        r = requests.post("https://api.openai.com/v1/chat/completions", json=body, timeout=90,
                          headers={"Authorization": f"Bearer {self.api_key}"})
        if r.status_code == 429:
            raise LLMRateLimit(r.text[:300])
        if r.status_code != 200:
            raise RuntimeError(f"OpenAI error {r.status_code}: {r.text[:300]}")
        data = r.json()
        _record(data.get("usage") or {})
        msg = data["choices"][0]["message"]
        if msg.get("refusal"):
            raise LLMRefusal(msg["refusal"])
        if self.schema is not None:
            return self.schema.model_validate_json(msg["content"])
        return AIMessage(msg["content"] or "")


_llm = None


def get_llm():
    """Built on first use, so the server starts without a key (the route checks for one)."""
    global _llm
    if _llm is None:
        if LLM_PROVIDER == "openai":
            _llm = OpenAIChat(LLM_MODEL, LLM_API_KEY)
        else:
            from langchain_groq import ChatGroq
            _llm = ChatGroq(model=LLM_MODEL, api_key=LLM_API_KEY, temperature=0, max_tokens=2048)
    return _llm


def call_llm(runnable, messages, attempts=3):
    """Retry rate limits (429) with a short backoff."""
    for k in range(attempts):
        try:
            return runnable.invoke(messages)
        except RateLimitError:
            if k == attempts - 1:
                raise
            time.sleep(2 ** k)
