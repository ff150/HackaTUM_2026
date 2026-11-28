"""USD prices, sent to the browser for the live cost counter.

Source: https://developers.openai.com/api/docs/pricing (checked Nov 28, 2026).
Realtime prices are per 1M tokens. A `None` cached price falls back to the uncached one
(over-estimates, never under-estimates). Unknown models get no price and the UI says so.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .budget import ceil_micros

REALTIME: dict[str, dict[str, float | None]] = {
    "gpt-realtime-2.1-mini": {
        "audio_in": 10.00, "audio_in_cached": 0.30, "audio_out": 20.00,
        "text_in": 0.60, "text_in_cached": 0.06, "text_out": 2.40,
    },
    "gpt-realtime-mini": {
        "audio_in": 10.00, "audio_in_cached": 0.30, "audio_out": 20.00,
        "text_in": 0.60, "text_in_cached": 0.06, "text_out": 2.40,
    },
    "gpt-realtime-2.1": {
        "audio_in": 32.00, "audio_in_cached": 0.40, "audio_out": 64.00,
        "text_in": 4.00, "text_in_cached": 0.40, "text_out": 24.00,
    },
}

# Either per minute of audio, or per 1M tokens (audio_in / text_out).
TRANSCRIBE: dict[str, dict[str, float]] = {
    "gpt-realtime-whisper": {"per_minute": 0.017},
    "gpt-transcribe": {"per_minute": 0.0045},
    # Audio-input prices ($1.25 / $2.50 are these models' *text*-input prices). Re-check on the page.
    "gpt-4o-mini-transcribe": {"audio_in": 3.00, "text_out": 5.00},
    "gpt-4o-transcribe": {"audio_in": 6.00, "text_out": 10.00},
}

REPLY_OUTPUT_LIMIT = 1024


def reply_reservation(model: str) -> int:
    p = REALTIME[model]
    # Requests carry text only, and start with an empty upstream conversation. All supported
    # models have at most 128k input tokens. Use the highest output rate for the whole cap.
    return ceil_micros(128_000 * Decimal(str(p["text_in"])) + REPLY_OUTPUT_LIMIT * Decimal(str(max(p["text_out"], p["audio_out"]))))


def reply_micros(model: str, usage: dict) -> int:
    p = {k: Decimal(str(v)) for k, v in REALTIME[model].items() if v is not None}
    input_count, output_count = usage["input_tokens"], usage["output_tokens"]
    inputs = usage.get("input_token_details") or {}
    outputs = usage.get("output_token_details") or {}
    cached = inputs.get("cached_tokens", 0)
    audio_in = inputs.get("audio_tokens", 0)
    audio_out = outputs.get("audio_tokens", 0)
    text_out = outputs.get("text_tokens", 0)
    counts = (input_count, output_count, cached, audio_in, audio_out, text_out)
    if any(type(value) is not int or value < 0 for value in counts):
        raise ValueError("Invalid token usage")
    if audio_in or inputs.get("image_tokens") or cached > input_count or audio_out + text_out > output_count:
        raise ValueError("Unexpected token usage for a text-input reply")
    return ceil_micros(
        (input_count - cached) * p["text_in"] + cached * p.get("text_in_cached", p["text_in"])
        + text_out * p["text_out"] + (output_count - text_out) * p["audio_out"]
    )


def prices_for(realtime_model: str, transcribe_model: str | None) -> dict[str, Any]:
    return {
        "realtime_model": realtime_model,
        "realtime": REALTIME.get(realtime_model),
        "transcribe_model": transcribe_model,
        "transcribe": TRANSCRIBE.get(transcribe_model or ""),
    }
