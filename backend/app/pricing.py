"""USD prices, sent to the browser for the live cost counter.

Source: https://developers.openai.com/api/docs/pricing (checked Nov 28, 2026).
Realtime prices are per 1M tokens. A `None` cached price falls back to the uncached one
(over-estimates, never under-estimates). Unknown models get no price and the UI says so.
"""

from __future__ import annotations

from typing import Any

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
        "text_in": 4.00, "text_in_cached": None, "text_out": 24.00,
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


def prices_for(realtime_model: str, transcribe_model: str | None) -> dict[str, Any]:
    return {
        "realtime_model": realtime_model,
        "realtime": REALTIME.get(realtime_model),
        "transcribe_model": transcribe_model,
        "transcribe": TRANSCRIBE.get(transcribe_model or ""),
    }
