"""Phase 5 on the turn pipeline: a miss is answered by a small text model, then spoken by TTS.

Transport only. The persona and the facts the patient may tell live in the caller's `instructions`
(CLAUDE.md §2: no persona prompting on our side); this module sends them and returns the text.
Much faster than a Realtime call per miss: no websocket handshake, no audio generation, a tiny output cap.
Imports only httpx so the backend can use it without the engine's heavy dependencies.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from typing import Any

import httpx

MAX_OUTPUT_TOKENS = 120  # the patient answers in a sentence or two
MAX_INPUT_CHARS = 48_000  # ~12k tokens: more than any case prompt plus history; beyond it, refuse
# USD per million input, cached input and output tokens (check the pricing page before adding a model).
RATES = {"gpt-4.1-mini": (Decimal("0.40"), Decimal("0.10"), Decimal("1.60")),
         "gpt-4.1-nano": (Decimal("0.10"), Decimal("0.025"), Decimal("0.40")),
         "gpt-6-luna": (Decimal("0.10"), Decimal("0.01"), Decimal("0.50")),
         "gpt-5.4-mini": (Decimal("0.75"), Decimal("0.075"), Decimal("4.50")),
         "gpt-5.4-nano": (Decimal("0.20"), Decimal("0.02"), Decimal("1.25"))}  # developers.openai.com, 28 Nov 2026
REASONING = {"gpt-6-luna", "gpt-5.4-mini", "gpt-5.4-nano"}  # all accept effort "none"  # default effort is "medium": hidden reasoning tokens would eat the cap and the time


class FallbackError(Exception):
    pass


def reservation_micros(model: str) -> int:
    """Worst case of one call, in micro-USD (1 token at $1/M = 1 micro-USD)."""
    inp, _, out = RATES[model]
    return int((Decimal(MAX_INPUT_CHARS // 3) * inp + MAX_OUTPUT_TOKENS * out).to_integral_value(ROUND_CEILING))


def charge_micros(model: str, usage: dict[str, Any]) -> int:
    inp, cached_rate, out = RATES[model]
    n_in, n_out = usage["input_tokens"], usage["output_tokens"]
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
    if any(type(n) is not int or n < 0 for n in (n_in, n_out, cached)) or cached > n_in:
        raise ValueError("Invalid fallback token usage")
    return int(((n_in - cached) * inp + cached * cached_rate + n_out * out).to_integral_value(ROUND_CEILING))  # Decimal // truncates: not a ceiling


async def generate(client: httpx.AsyncClient, base_url: str, api_key: str, model: str, instructions: str,
                   question: str, history: list[tuple[str, str]]) -> tuple[str, dict[str, Any]]:
    """(reply text, usage). Raises FallbackError on anything but a usable reply: the caller then uses its own fallback."""
    messages: list[dict[str, str]] = []
    for q, a in history[-6:]:
        messages.append({"role": "user", "content": q})
        if a:
            messages.append({"role": "assistant", "content": a})
    messages.append({"role": "user", "content": question})
    if len(instructions) + sum(len(m["content"]) for m in messages) > MAX_INPUT_CHARS:
        raise FallbackError("prompt too long")
    r = await client.post(f"{base_url}/v1/responses", headers={"Authorization": f"Bearer {api_key}"}, json={
        "model": model, "instructions": instructions, "input": messages, "store": False,
        "max_output_tokens": MAX_OUTPUT_TOKENS, **({"reasoning": {"effort": "none"}} if model in REASONING else {})})
    if r.status_code >= 400:
        raise FallbackError(f"OpenAI returned {r.status_code}: {r.text[:300]}")
    try:
        data = r.json()
        text = data.get("output_text") or "".join(
            c.get("text", "") for item in data.get("output") or [] if item.get("type") == "message"
            for c in item.get("content") or [] if c.get("type") == "output_text")
        usage = data["usage"]
    except (ValueError, KeyError, AttributeError, TypeError) as e:
        raise FallbackError(f"unusable response: {e!r}") from e
    if data.get("status") == "incomplete" or not text.strip():
        raise FallbackError("empty or cut-off reply")  # a cut-off sentence is worse than a Realtime answer
    return text.strip(), usage
