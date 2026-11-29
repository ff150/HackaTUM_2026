"""Spike 2: fair STT comparison. Warm shared HTTP client vs default keep-alive vs streaming, runs spaced like real turns,
and whether the streamed delta text at commit already equals the final transcript (needed for speculation).

Spends a few cents, outside the ledger. Never prints the key.   python scripts/stt_warm.py
"""

from __future__ import annotations

import asyncio
import base64
import json
import statistics
import sys
import time
from pathlib import Path

import httpx
from websockets.asyncio.client import connect

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stt_spike import CHUNK_MS, resample_24k_to_16k, synth, wav16k  # noqa: E402

from app.config import Settings  # noqa: E402

RUNS = 5
GAP_S = 8  # the pause between two questions


def med(xs: list[float]) -> str:
    return f"median {statistics.median(xs):.0f} ms (min {min(xs):.0f}, max {max(xs):.0f})"


async def batch_runs(s: Settings, wav: bytes, limits: httpx.Limits | None, label: str) -> None:
    client = httpx.AsyncClient(timeout=30, **({"limits": limits} if limits else {}))
    ms = []
    async with client:
        await client.get(f"{s.openai_base_url}/v1/models", headers={"Authorization": f"Bearer {s.budget_api_key}"})  # warm up
        for i in range(RUNS):
            await asyncio.sleep(GAP_S)
            t0 = time.perf_counter()
            r = await client.post(f"{s.openai_base_url}/v1/audio/transcriptions",
                                  headers={"Authorization": f"Bearer {s.budget_api_key}"},
                                  data={"model": "gpt-transcribe"}, files={"file": ("q.wav", wav, "audio/wav")})
            r.raise_for_status()
            ms.append((time.perf_counter() - t0) * 1000)
    print(f"batch gpt-transcribe, {label}: {med(ms)}")


async def stream_runs(s: Settings, model: str, pcm24: bytes) -> None:
    after_commit, last_delta_gap, same = [], [], 0
    for _ in range(RUNS):
        await asyncio.sleep(GAP_S)
        session = {"type": "transcription", "audio": {"input": {
            "format": {"type": "audio/pcm", "rate": 24000},
            "transcription": {"model": model, "language": "en"}, "turn_detection": None}}}
        async with connect(f"{s.openai_ws_url}?intent=transcription",
                           additional_headers={"Authorization": f"Bearer {s.budget_api_key}"}, max_size=2**24) as ws:
            await ws.send(json.dumps({"type": "session.update", "session": session}))
            text, last_delta, text_at_commit = "", None, None

            async def reader() -> tuple[str, float]:
                nonlocal text, last_delta
                async for raw in ws:
                    ev = json.loads(raw)
                    kind = ev.get("type", "")
                    if kind.endswith("transcription.delta"):
                        text += ev.get("delta", "")
                        last_delta = time.perf_counter()
                    if kind.endswith("transcription.completed"):
                        return ev.get("transcript", ""), time.perf_counter()
                raise RuntimeError("closed")

            task = asyncio.create_task(reader())
            step = 48 * CHUNK_MS
            for i in range(0, len(pcm24), step):
                await ws.send(json.dumps({"type": "input_audio_buffer.append",
                                          "audio": base64.b64encode(pcm24[i:i + step]).decode()}))
                await asyncio.sleep(CHUNK_MS / 1000)
            t_commit = time.perf_counter()
            text_at_commit = text
            await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            final, t_done = await asyncio.wait_for(task, 15)
            after_commit.append((t_done - t_commit) * 1000)
            if last_delta:
                last_delta_gap.append((last_delta - t_commit) * 1000)
            norm = lambda x: "".join(c for c in x.lower() if c.isalnum() or c == " ").split()  # noqa: E731
            same += norm(text_at_commit) == norm(final)
            print(f"  at commit: {text_at_commit!r}\n  final:     {final!r}")
    print(f"streaming {model}: commit -> completed {med(after_commit)}; last delta {med(last_delta_gap)} after commit "
          f"(negative = before it); text at commit already final in {same}/{RUNS} runs")


async def main() -> None:
    s = Settings.from_env()
    pcm24 = await synth(s)
    wav = wav16k(resample_24k_to_16k(pcm24))
    await batch_runs(s, wav, None, "shared client, default keep-alive")
    await batch_runs(s, wav, httpx.Limits(keepalive_expiry=120), "shared client, keepalive_expiry=120")
    await stream_runs(s, "gpt-realtime-whisper", pcm24)


asyncio.run(main())
