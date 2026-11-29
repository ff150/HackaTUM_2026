"""Provider calls with the cache in front and the ledger behind. Keys come from the environment only
(OPENAI_API_KEY, ANTHROPIC_API_KEY); this module never reads backend/.env."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .common import Cache, Ledger, cost_usd

OPENAI_URL = "https://api.openai.com"
FALLBACK_MAX_OUTPUT = 120  # mirrors text_llm.MAX_OUTPUT_TOKENS (a test pins the equality)


class CallError(Exception):
    pass


@dataclass
class Ctx:
    cache: Cache
    ledger: Ledger
    http: httpx.Client = field(default_factory=lambda: httpx.Client(timeout=60))
    offline: bool = False  # True: a cache miss is an error instead of a paid call
    openai_base_url: str = OPENAI_URL


@dataclass
class Result:
    text: str
    n_in: int
    n_out: int
    usd: float
    cached: bool
    model: str
    note: str = ""


def _need_key(name: str) -> str:
    key = os.environ.get(name, "")
    if not key:
        raise CallError(f"{name} is not set in the environment (the framework never reads backend/.env). "
                        f"Export it for this shell, or run with cached results only.")
    return key


def _cached(ctx: Ctx, stage: str, request: dict, provider: str, model: str, run) -> Result:
    hit = ctx.cache.get(stage, request)
    if hit:
        ctx.ledger.hit()
        return Result(hit["text"], hit["n_in"], hit["n_out"], 0.0, True, model, hit.get("note", ""))
    if ctx.offline:
        raise CallError(f"offline: no cached response for stage '{stage}' ({request.get('label', '')})")
    # worst-case projection for the cap: input chars/3 tokens plus the output cap
    projected = cost_usd(provider, model, len(str(request)) // 3, request.get("max_tokens", 1000))
    ctx.ledger.check(stage, projected)
    text, n_in, n_out, note = run()
    usd = cost_usd(provider, model, n_in, n_out)
    ctx.ledger.record(stage, provider, model, n_in, n_out, usd)
    ctx.cache.put(stage, request, {"text": text, "n_in": n_in, "n_out": n_out, "usd": usd, "provider": provider,
                                   "model": model, "note": note})
    return Result(text, n_in, n_out, usd, False, model, note)


def _openai_post(ctx: Ctx, body: dict) -> dict:
    key = _need_key("OPENAI_API_KEY")
    for attempt in range(4):
        r = ctx.http.post(f"{ctx.openai_base_url}/v1/responses", headers={"Authorization": f"Bearer {key}"}, json=body)
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
            time.sleep(2 ** attempt)
            continue
        if r.status_code >= 400:
            raise CallError(f"OpenAI returned {r.status_code}: {r.text[:300]}")
        return r.json()
    raise CallError("OpenAI: retries exhausted")


def _openai_text(data: dict) -> str:
    return (data.get("output_text") or "".join(
        c.get("text", "") for item in data.get("output") or [] if item.get("type") == "message"
        for c in item.get("content") or [] if c.get("type") == "output_text")).strip()


def _is_reasoning(model: str) -> bool:
    from patient_sim.phase5_fallback import text_llm
    return model in text_llm.REASONING


def openai_body(model: str, instructions: str, messages: list[dict], max_tokens: int,
                temperature: float | None) -> dict:
    """The production request shape (text_llm.generate) plus an optional temperature."""
    body: dict[str, Any] = {"model": model, "instructions": instructions, "input": messages, "store": False,
                            "max_output_tokens": max_tokens}
    if _is_reasoning(model):
        body["reasoning"] = {"effort": "none"}
    elif temperature is not None:
        body["temperature"] = temperature
    return body


def openai_complete(ctx: Ctx, stage: str, model: str, instructions: str, messages: list[dict], max_tokens: int,
                    temperature: float | None = 0.0, label: str = "") -> Result:
    body = openai_body(model, instructions, messages, max_tokens, temperature)
    request = {"provider": "openai", "label": label, **body}

    def run():
        data = _openai_post(ctx, body)
        text = _openai_text(data)
        if data.get("status") == "incomplete" or not text:
            raise CallError("OpenAI: empty or cut-off reply")
        u = data["usage"]
        return text, int(u["input_tokens"]), int(u["output_tokens"]), ""
    return _cached(ctx, stage, request, "openai", model, run)


def anthropic_complete(ctx: Ctx, stage: str, model: str, system: str, messages: list[dict], max_tokens: int,
                       label: str = "") -> Result:
    # Current Claude models reject temperature/top_p, so determinism here comes from the cache, not sampling.
    request = {"provider": "anthropic", "label": label, "model": model, "system": system, "messages": messages,
               "max_tokens": max_tokens, "effort": "low"}

    def run():
        _need_key("ANTHROPIC_API_KEY")
        try:
            import anthropic
        except ImportError as e:
            raise CallError("pip install -r stress_test/requirements.txt (the anthropic SDK) to use Claude") from e
        client = anthropic.Anthropic()
        try:
            msg = client.messages.create(model=model, max_tokens=max_tokens, system=system, messages=messages,
                                         output_config={"effort": "low"})
        except anthropic.APIError as e:
            raise CallError(f"Anthropic error: {e}") from e
        if msg.stop_reason == "refusal":
            return "", msg.usage.input_tokens, msg.usage.output_tokens, "refusal"
        text = "".join(b.text for b in msg.content if b.type == "text").strip()
        if msg.stop_reason == "max_tokens" and not text:
            raise CallError("Anthropic: max_tokens reached before any text; raise the cap")
        return text, msg.usage.input_tokens, msg.usage.output_tokens, msg.stop_reason or ""
    return _cached(ctx, stage, request, "anthropic", model, run)


def complete(ctx: Ctx, stage: str, provider: str, model: str, system: str, messages: list[dict], max_tokens: int,
             temperature: float | None = 0.0, label: str = "") -> Result:
    if provider == "anthropic":
        return anthropic_complete(ctx, stage, model, system, messages, max_tokens, label)
    if provider == "openai":
        return openai_complete(ctx, stage, model, system, messages, max_tokens, temperature, label)
    raise ValueError(f"unknown provider {provider!r}")
