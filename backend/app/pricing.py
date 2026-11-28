"""USD prices, sent to the browser for the live cost counter.

Source: https://developers.openai.com/api/docs/pricing (checked Nov 28, 2026).
Realtime prices are per 1M tokens. A `None` cached price falls back to the uncached one
(over-estimates, never under-estimates). Unknown models get no price and the UI says so.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .budget import MICROS, ceil_micros

MICROS_PER_USD = Decimal(MICROS)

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


def _count(d: dict, key: str) -> int:
    v = d.get(key, 0)
    if type(v) is not int or v < 0:
        raise ValueError(f"Invalid token count {key}={v!r}")
    return v


def live_reply_micros(model: str, usage: dict) -> int:
    """One live-call response.done usage block (audio and text in, audio and text out). Same
    formula as responseCost() in frontend/src/cost.ts: a cached total without a split counts as
    text first, which over-estimates and never under-estimates."""
    p = {k: Decimal(str(v)) for k, v in REALTIME[model].items() if v is not None}
    inputs = usage.get("input_token_details") or {}
    outputs = usage.get("output_token_details") or {}
    audio_in, text_in = _count(inputs, "audio_tokens"), _count(inputs, "text_tokens")
    split = inputs.get("cached_tokens_details")
    if isinstance(split, dict):
        cached_audio, cached_text = _count(split, "audio_tokens"), _count(split, "text_tokens")
    else:
        cached = _count(inputs, "cached_tokens")
        cached_text = min(cached, text_in)
        cached_audio = min(cached - cached_text, audio_in)
    return ceil_micros(
        max(0, audio_in - cached_audio) * p["audio_in"] + cached_audio * p.get("audio_in_cached", p["audio_in"])
        + max(0, text_in - cached_text) * p["text_in"] + cached_text * p.get("text_in_cached", p["text_in"])
        + _count(outputs, "audio_tokens") * p["audio_out"] + _count(outputs, "text_tokens") * p["text_out"]
    )


def transcription_micros(model: str, usage: dict) -> int:
    """The usage on a live call's transcription event. An unknown model is charged at the
    dearest known rate rather than not at all."""
    known = TRANSCRIBE.get(model)
    if usage.get("type") == "duration":
        per_minute = (known or {}).get("per_minute") or max(m.get("per_minute", 0) for m in TRANSCRIBE.values())
        seconds = Decimal(str(usage.get("seconds", 0)))
        if not seconds.is_finite() or seconds < 0:
            raise ValueError("Invalid transcription duration")
        return ceil_micros(seconds * Decimal(str(per_minute)) * MICROS_PER_USD / 60)
    audio_rate = (known or {}).get("audio_in") or max(m.get("audio_in", 0) for m in TRANSCRIBE.values())
    text_rate = (known or {}).get("text_out") or max(m.get("text_out", 0) for m in TRANSCRIBE.values())
    details = usage.get("input_token_details") or {}
    audio = _count(details, "audio_tokens") if "audio_tokens" in details else _count(usage, "input_tokens")
    return ceil_micros(audio * Decimal(str(audio_rate)) + _count(usage, "output_tokens") * Decimal(str(text_rate)))


def prices_for(realtime_model: str, transcribe_model: str | None) -> dict[str, Any]:
    return {
        "realtime_model": realtime_model,
        "realtime": REALTIME.get(realtime_model),
        "transcribe_model": transcribe_model,
        "transcribe": TRANSCRIBE.get(transcribe_model or ""),
    }
