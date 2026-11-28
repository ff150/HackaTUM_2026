"""Only these bounded, server-owned operations send student turns to OpenAI."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import struct
import time
import wave
from decimal import Decimal
from urllib.parse import urlencode

import httpx
from websockets.asyncio.client import connect

from .budget import MICROS, ceil_micros
from .config import Settings
from .pricing import REPLY_OUTPUT_LIMIT, TRANSCRIBE, TTS_MAX_CHARS

CAPTURE_RATE = 16_000
MAX_SECONDS = 30
MAX_WAV_BYTES = 44 + CAPTURE_RATE * 2 * MAX_SECONDS
TRANSCRIBE_MODEL = "gpt-transcribe"
_RATE = Decimal(str(TRANSCRIBE[TRANSCRIBE_MODEL]["per_minute"])) * MICROS / 60


def wav_seconds(body: bytes) -> Decimal:
    if len(body) < 46 or len(body) > MAX_WAV_BYTES or len(body) % 2:
        raise ValueError("Expected a PCM WAV question up to 30 seconds")
    expected = (b"RIFF", len(body) - 8, b"WAVE", b"fmt ", 16, 1, 1, CAPTURE_RATE,
                CAPTURE_RATE * 2, 2, 16, b"data", len(body) - 44)
    if struct.unpack("<4sI4s4sIHHIIHH4sI", body[:44]) != expected:
        raise ValueError("Expected mono 16 kHz PCM WAV with a matching audio length")
    return Decimal(len(body) - 44) / (CAPTURE_RATE * 2)


def transcription_reservation(seconds: Decimal) -> int:
    return ceil_micros(seconds) * int(_RATE)  # Leave room for whole-second rounding.


MAX_STT_RESERVATION = transcription_reservation(Decimal(MAX_SECONDS))


async def transcribe(client: httpx.AsyncClient, s: Settings, audio: bytes) -> dict:
    r = await client.post(
        f"{s.openai_base_url}/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {s.budget_api_key}"},
        data={"model": TRANSCRIBE_MODEL, **({"languages[]": s.transcribe_language} if s.transcribe_language else {})},
        files={"file": ("question.wav", audio, "audio/wav")},
    )
    r.raise_for_status()
    return r.json()


def transcription_charge(result: dict, seconds: Decimal) -> tuple[int, dict]:
    usage = result.get("usage") or {"type": "duration", "seconds": float(seconds), "estimated": True}
    if usage.get("type") != "duration" or usage.get("estimated"):
        # Preserve any token counts OpenAI returned. Billing for this model is by duration.
        return transcription_reservation(seconds), {**usage, "audio_seconds": float(seconds)}
    billed_seconds = Decimal(str(usage["seconds"]))
    if not billed_seconds.is_finite() or billed_seconds < 0:
        raise ValueError("Invalid transcription usage")
    return ceil_micros(billed_seconds * _RATE), usage


def _wav_audio(pcm: bytes) -> str:
    audio = io.BytesIO()
    with wave.open(audio, "wb") as out:
        out.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
        out.writeframes(pcm)
    return base64.b64encode(audio.getvalue()).decode("ascii")


async def patient_reply(s: Settings, instructions: str, voice: str, question: str,
                        history: list[tuple[str, str]]) -> tuple[list[dict], str | None]:
    url = f"{s.openai_ws_url}?{urlencode({'model': s.realtime_model})}"
    headers = {"Authorization": f"Bearer {s.budget_api_key}"}
    # Text history avoids re-billing previous audio as input and bounds the price of each turn.
    messages = []
    for previous_question, answer in history[-8:]:
        messages.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": previous_question}]})
        if answer:
            messages.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": answer}]})
    messages.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": question}]})
    response = {"type": "response.create", "response": {
        "conversation": "none", "instructions": instructions, "output_modalities": ["audio"],
        "max_output_tokens": REPLY_OUTPUT_LIMIT,
        "audio": {"output": {"voice": voice, "format": {"type": "audio/pcm", "rate": 24_000}}},
        "input": messages,
    }}
    events: list[dict] = []
    pcm = bytearray()
    t0 = time.perf_counter()
    first_audio: float | None = None
    connected: float | None = None
    async with asyncio.timeout(50):
        async with connect(url, additional_headers=headers, open_timeout=8, close_timeout=1) as ws:
            connected = time.perf_counter()
            await ws.send(json.dumps(response))
            async for raw in ws:
                event = json.loads(raw)
                kind = event.get("type")
                if kind == "response.output_audio.delta":
                    if first_audio is None:
                        first_audio = time.perf_counter()
                    pcm.extend(base64.b64decode(event["delta"], validate=True))
                elif kind in {"response.created", "response.done"}:
                    data = event["response"]
                    events.append({"type": kind, "response": {k: data[k] for k in ("id", "status", "usage") if k in data}})
                    if kind == "response.done":
                        done = time.perf_counter()
                        events[-1]["timing"] = {
                            "connect_ms": round((connected - t0) * 1000),
                            "first_audio_ms": round((first_audio - t0) * 1000) if first_audio else None,
                            "reply_ms": round((done - t0) * 1000),
                            "audio_ms": round(len(pcm) / 48),  # 24 kHz, 16-bit mono: 48 bytes per ms
                        }
                        return events, _wav_audio(pcm) if pcm else None
                elif kind == "response.output_item.added":
                    item = event["item"]
                    if item.get("role") == "assistant":
                        events.append({"type": kind, "response_id": event["response_id"],
                                       "item": {k: item[k] for k in ("type", "role", "id")}})
                elif kind == "response.output_audio_transcript.done":
                    events.append({k: event[k] for k in ("type", "response_id", "item_id", "transcript")})
                elif kind == "error":
                    err = event.get("error") or {}
                    raise ValueError(f"The patient model rejected the response: {err.get('code') or err.get('type')}: {err.get('message')}"[:500])
    raise ValueError("The patient model disconnected before reporting usage")


async def speak(client: httpx.AsyncClient, s: Settings, text: str, voice: str, style: str) -> tuple[str, Decimal]:
    """Text to speech for an approved bank answer: (base64 WAV, seconds of audio). Same format as
    patient_reply's audio (24 kHz, 16-bit mono), so the browser plays both the same way."""
    if not text.strip() or len(text) > TTS_MAX_CHARS:
        raise ValueError("Text for speech is empty or too long")
    r = await client.post(
        f"{s.openai_base_url}/v1/audio/speech",
        headers={"Authorization": f"Bearer {s.budget_api_key}"},
        json={"model": s.tts_model, "voice": voice, "input": text, "response_format": "pcm", "instructions": style},
    )
    r.raise_for_status()
    pcm = r.content
    if not pcm or len(pcm) % 2:
        raise ValueError("The speech model returned no usable audio")
    return _wav_audio(pcm), Decimal(len(pcm)) / 48_000  # 24 kHz x 2 bytes
