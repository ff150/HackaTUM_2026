"""Spike: is streaming transcription faster than the batch call after the student stops talking?

Spends a few cents of the real key and bypasses the budget ledger. Never prints the key.
  python scripts/stt_spike.py [model ...]     # default: the candidates below
Synthesises one question with TTS (also times its first chunk), then per candidate streams it at real-time pace
to wss://.../v1/realtime?intent=transcription and times commit -> completed, against batch gpt-transcribe.
"""

from __future__ import annotations

import array
import asyncio
import base64
import io
import json
import sys
import time
import wave
from pathlib import Path

import httpx
from websockets.asyncio.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings  # noqa: E402

TEXT = "Does the pain spread to your left arm or up into your jaw?"
CANDIDATES = ["gpt-realtime-whisper", "gpt-live-transcribe", "gpt-transcribe"]
CHUNK_MS = 100


def resample_24k_to_16k(pcm: bytes) -> bytes:
    src = array.array("h")
    src.frombytes(pcm)
    out = array.array("h")
    for i in range(len(src) * 2 // 3):
        pos = i * 1.5
        j = int(pos)
        frac = pos - j
        nxt = src[j + 1] if j + 1 < len(src) else src[j]
        out.append(int(src[j] * (1 - frac) + nxt * frac))
    return out.tobytes()


def wav16k(pcm16: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        w.writeframes(pcm16)
    return buf.getvalue()


async def synth(s: Settings) -> bytes:
    t0 = time.perf_counter()
    first = None
    out = bytearray()
    async with httpx.AsyncClient(timeout=30) as c:
        async with c.stream("POST", f"{s.openai_base_url}/v1/audio/speech",
                            headers={"Authorization": f"Bearer {s.budget_api_key}"},
                            json={"model": s.tts_model, "voice": "cedar", "input": TEXT, "response_format": "pcm"}) as r:
            r.raise_for_status()
            async for piece in r.aiter_bytes():
                first = first or time.perf_counter() - t0
                out += piece
    print(f"TTS {s.tts_model}: first chunk {first * 1000:.0f} ms, total {(time.perf_counter() - t0) * 1000:.0f} ms, "
          f"{len(out) / 48000:.1f} s of audio")
    return bytes(out[: len(out) - len(out) % 2])


async def batch(s: Settings, pcm16: bytes) -> None:
    for _ in range(3):
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{s.openai_base_url}/v1/audio/transcriptions",
                             headers={"Authorization": f"Bearer {s.budget_api_key}"},
                             data={"model": "gpt-transcribe"}, files={"file": ("q.wav", wav16k(pcm16), "audio/wav")})
        r.raise_for_status()
        print(f"batch gpt-transcribe: {(time.perf_counter() - t0) * 1000:.0f} ms  {r.json()['text']!r}  usage={r.json().get('usage')}")


async def stream(s: Settings, model: str, pcm24: bytes, session_model_in_url: bool) -> None:
    url = f"{s.openai_ws_url}?intent=transcription" + (f"&model={model}" if session_model_in_url else "")
    session = {"type": "transcription", "audio": {"input": {
        "format": {"type": "audio/pcm", "rate": 24000},
        "transcription": {"model": model, "language": "en"},
        "turn_detection": None}}}
    try:
        async with connect(url, additional_headers={"Authorization": f"Bearer {s.budget_api_key}"}, max_size=2**24) as ws:
            await ws.send(json.dumps({"type": "session.update", "session": session}))
            t_start = time.perf_counter()
            first_delta = None

            async def reader() -> dict | None:
                nonlocal first_delta
                async for raw in ws:
                    ev = json.loads(raw)
                    kind = ev.get("type", "")
                    if kind == "error":
                        print(f"  [{model}] error: {ev.get('error')}")
                        return None
                    if kind.endswith("transcription.delta") and first_delta is None:
                        first_delta = time.perf_counter()
                    if kind.endswith("transcription.completed"):
                        return {**ev, "_at": time.perf_counter()}
                    if kind not in ("session.created", "session.updated") and not kind.endswith("delta"):
                        print(f"  [{model}] event: {kind}")
                return None

            task = asyncio.create_task(reader())
            step = 48 * CHUNK_MS  # 24 kHz x 2 bytes per ms
            for i in range(0, len(pcm24), step):  # real-time pace, like a microphone
                await ws.send(json.dumps({"type": "input_audio_buffer.append",
                                          "audio": base64.b64encode(pcm24[i:i + step]).decode()}))
                await asyncio.sleep(CHUNK_MS / 1000)
            t_commit = time.perf_counter()
            await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            try:
                done = await asyncio.wait_for(task, 15)
            except TimeoutError:
                print(f"  [{model}] no completed event within 15 s of commit (first delta: "
                      f"{'never' if first_delta is None else f'{(first_delta - t_commit) * 1000:.0f} ms after commit'})")
                return
            if done:
                fd = "none" if first_delta is None else f"{(first_delta - t_commit) * 1000:.0f} ms"
                print(f"  [{model}] commit -> completed {(done['_at'] - t_commit) * 1000:.0f} ms (first delta {fd} after commit) "
                      f"{done.get('transcript')!r} usage={done.get('usage')} connect+setup {(t_commit - t_start):.1f}s")
    except Exception as e:  # noqa: BLE001 - a spike: show whatever the API said
        print(f"  [{model}] failed: {type(e).__name__}: {str(e)[:300]}")


async def main() -> None:
    s = Settings.from_env()
    models = sys.argv[1:] or CANDIDATES
    pcm24 = await synth(s)
    await batch(s, resample_24k_to_16k(pcm24))
    for model in models:
        print(f"streaming {model}")
        for in_url in (False,):
            for _ in range(3):
                await stream(s, model, pcm24, in_url)


if __name__ == "__main__":
    asyncio.run(main())
