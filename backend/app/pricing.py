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

# Text to speech, by audio length. OpenAI quotes ~$0.015 per minute for gpt-4o-mini-tts (token prices:
# $0.60 / 1M text in, $12 / 1M audio out); re-check on the pricing page. Seconds are rounded up.
TTS: dict[str, dict[str, float]] = {"gpt-4o-mini-tts": {"per_minute": 0.015}}
TTS_MAX_CHARS = 1000  # bank answers are one or two sentences; longer text never goes to TTS
TTS_MAX_SECONDS = 90  # what TTS_MAX_CHARS can take at a slow reading pace: the reservation


def tts_micros(model: str, seconds: Decimal) -> int:
    """Unknown models are charged at the dearest known rate rather than not at all."""
    per_minute = (TTS.get(model) or {}).get("per_minute") or max(m["per_minute"] for m in TTS.values())
    return ceil_micros(Decimal(seconds).to_integral_value(rounding="ROUND_CEILING") * Decimal(str(per_minute)) * MICROS_PER_USD / 60)


def tts_reservation(model: str) -> int:
    return tts_micros(model, Decimal(TTS_MAX_SECONDS))


REPLY_OUTPUT_LIMIT = 1024


def reply_reservation(model: str) -> int:
    p = REALTIME[model]
    # Requests carry text only, and start with an empty upstream conversation. All supported
    # models have at most 128k input tokens. Use the highest output rate for the whole cap.
    return ceil_micros(128_000 * Decimal(str(p["text_in"])) + REPLY_OUTPUT_LIMIT * Decimal(str(max(p["text_out"], p["audio_out"]))))


def reply_micros(model: str, usage: dict) -> int:
    """One turn-pipeline reply, from its usage block. The request carries text only, yet OpenAI
    reports some input audio tokens too (28 Nov 2026: 160 of 1079, 128 of them cached) and counts
    reasoning inside the text output. Missing details are charged conservatively: input without a
    breakdown as text, output without one as audio, anything left over at the audio rates.
    Never under-estimates. (The reservation assumes text input; real inputs are ~1k tokens, far
    below its 128k bound even at the audio rate.)"""
    p = {k: Decimal(str(v)) for k, v in REALTIME[model].items() if v is not None}
    input_count, output_count = _count(usage, "input_tokens"), _count(usage, "output_tokens")
    inputs = usage.get("input_token_details") or {}
    outputs = usage.get("output_token_details") or {}
    audio_in = _count(inputs, "audio_tokens")
    text_in = _count(inputs, "text_tokens") if "text_tokens" in inputs else max(0, input_count - audio_in)
    other_in = max(0, input_count - audio_in - text_in)  # e.g. image tokens: the dearest input rate
    split = inputs.get("cached_tokens_details")
    if isinstance(split, dict):
        cached_audio, cached_text = _count(split, "audio_tokens"), _count(split, "text_tokens")
    else:
        cached = _count(inputs, "cached_tokens")
        if cached > input_count:
            raise ValueError("Invalid token usage: more cached than input tokens")
        cached_text = min(cached, text_in)
        cached_audio = min(cached - cached_text, audio_in)
    if cached_text > text_in or cached_audio > audio_in:
        raise ValueError("Invalid token usage: more cached than input tokens")
    audio_out = _count(outputs, "audio_tokens")
    text_out = _count(outputs, "text_tokens")
    other_out = max(0, output_count - audio_out - text_out)
    return ceil_micros(
        (text_in - cached_text) * p["text_in"] + cached_text * p.get("text_in_cached", p["text_in"])
        + (audio_in - cached_audio) * p["audio_in"] + cached_audio * p.get("audio_in_cached", p["audio_in"])
        + other_in * p["audio_in"]
        + text_out * p["text_out"] + (audio_out + other_out) * p["audio_out"]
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
