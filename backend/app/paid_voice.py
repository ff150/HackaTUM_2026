"""The turn pipeline's two audio calls to OpenAI: speech to text and text to speech (bounded, server-owned)."""

from __future__ import annotations

import base64
import io
import struct
import wave
from collections.abc import Awaitable, Callable
from decimal import Decimal

import httpx

from .budget import MICROS, ceil_micros
from .config import Settings
from .pricing import TRANSCRIBE, TTS_MAX_CHARS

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


async def transcribe(client: httpx.AsyncClient, s: Settings, audio: bytes, hint: str = "") -> dict:
    """`hint`: the case's words (prompt.transcription_hint), so medical words aren't misheard."""
    data = {"model": TRANSCRIBE_MODEL, **({"languages[]": s.transcribe_language} if s.transcribe_language else {})}
    if hint:
        data["prompt"] = hint

    async def send() -> httpx.Response:
        return await client.post(
            f"{s.openai_base_url}/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {s.budget_api_key}"},
            data=data,
            files={"file": ("question.wav", audio, "audio/wav")},
        )

    r = await send()
    if hint and r.status_code == 400 and "prompt" in r.text.lower():  # a model without prompts: once more without
        data.pop("prompt")
        r = await send()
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


async def speak_pcm(client: httpx.AsyncClient, s: Settings, text: str, voice: str, style: str,
                    on_chunk: Callable[[bytes], Awaitable[None]] | None = None) -> bytes:
    """Text to speech for the patient's reply (a bank answer or the text model's): all of its 24 kHz 16-bit mono PCM.
    on_chunk gets each piece as OpenAI sends it (whole samples only), so playback can start before the speech is done."""
    if not text.strip() or len(text) > TTS_MAX_CHARS:
        raise ValueError("Text for speech is empty or too long")
    out = bytearray()
    carry = b""
    async with client.stream(
        "POST", f"{s.openai_base_url}/v1/audio/speech",
        headers={"Authorization": f"Bearer {s.budget_api_key}"},
        json={"model": s.tts_model, "voice": voice, "input": text, "response_format": "pcm", "instructions": style},
    ) as r:
        r.raise_for_status()
        async for piece in r.aiter_bytes():
            piece = carry + piece
            carry = piece[-1:] if len(piece) % 2 else b""  # a 16-bit sample may be split across two pieces
            piece = piece[:len(piece) - len(carry)]
            if piece:
                out += piece
                if on_chunk:
                    await on_chunk(piece)
    if not out or carry:
        raise ValueError("The speech model returned no usable audio")
    return bytes(out)


async def speak(client: httpx.AsyncClient, s: Settings, text: str, voice: str, style: str,
                on_chunk: Callable[[bytes], Awaitable[None]] | None = None) -> tuple[str, Decimal]:
    """(base64 WAV, seconds of audio); on_chunk, if given, also gets the PCM as it is spoken. The WAV is always built: the
    cache stores it."""
    pcm = await speak_pcm(client, s, text, voice, style, on_chunk)
    return _wav_audio(pcm), Decimal(len(pcm)) / 48_000  # 24 kHz x 2 bytes
