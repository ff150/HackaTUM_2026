"""Spike: time to first audio for turn-by-turn TTS candidates, and whether the Realtime model can read fixed text verbatim.

Spends a few cents of the real key, outside the budget ledger. Never prints the key.
  python scripts/tts_spike.py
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings  # noqa: E402

SHORT = "It's a tight, pressing feeling right in the middle of my chest."
LONG = ("It started about an hour ago while I was carrying the shopping upstairs. It's a tight, pressing feeling right in "
        "the middle of my chest, and it goes into my left arm. I feel a bit sweaty and sick as well.")
RUNS = 3


async def http_tts(s: Settings, model: str, text: str, instructions: bool) -> tuple[float, float]:
    body = {"model": model, "voice": "ash" if model.startswith("tts-1") else "cedar", "input": text, "response_format": "pcm"}
    if instructions:
        body["instructions"] = "Speak like a worried middle-aged patient, slightly breathless."
    t0 = time.perf_counter()
    first = None
    async with httpx.AsyncClient(timeout=40) as c:
        async with c.stream("POST", f"{s.openai_base_url}/v1/audio/speech",
                            headers={"Authorization": f"Bearer {s.budget_api_key}"}, json=body) as r:
            if r.is_error:
                await r.aread()
                raise RuntimeError(f"{r.status_code} {r.text[:200]}")
            async for _ in r.aiter_bytes():
                first = first or time.perf_counter() - t0
    return first * 1000, (time.perf_counter() - t0) * 1000


async def realtime_say(s: Settings, model: str, text: str) -> tuple[float, float, str]:
    """Ask the Realtime model to read `text` verbatim: (first audio ms, done ms, what it actually said)."""
    url = f"{s.openai_ws_url}?model={model}"
    async with connect(url, additional_headers={"Authorization": f"Bearer {s.budget_api_key}"}, max_size=2**24) as ws:
        await ws.send(json.dumps({"type": "session.update", "session": {
            "type": "realtime", "model": model, "output_modalities": ["audio"],
            "instructions": "You are a text-to-speech engine. Read the user's text aloud exactly, word for word. Add nothing.",
            "audio": {"output": {"voice": "cedar"}}}}))
        await ws.send(json.dumps({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}))
        t0 = time.perf_counter()
        await ws.send(json.dumps({"type": "response.create"}))
        first, spoken = None, ""
        async for raw in ws:
            ev = json.loads(raw)
            kind = ev.get("type", "")
            if kind == "error":
                raise RuntimeError(str(ev.get("error"))[:200])
            if kind in ("response.output_audio.delta", "response.audio.delta") and first is None:
                first = (time.perf_counter() - t0) * 1000
            if kind in ("response.output_audio_transcript.done", "response.audio_transcript.done"):
                spoken = ev.get("transcript", "")
            if kind == "response.done":
                return first or -1, (time.perf_counter() - t0) * 1000, spoken
    raise RuntimeError("closed")


def show(label: str, firsts: list[float], totals: list[float]) -> None:
    print(f"  {label}: first audio median {statistics.median(firsts):.0f} ms (min {min(firsts):.0f}, max {max(firsts):.0f}), "
          f"complete median {statistics.median(totals):.0f} ms")


async def main() -> None:
    s = Settings.from_env()
    for name, text in (("short", SHORT), ("long", LONG)):
        print(f"{name} reply, {len(text)} chars")
        for model, instr in (("gpt-4o-mini-tts", True), ("tts-1", False), ("tts-1-hd", False)):
            try:
                runs = [await http_tts(s, model, text, instr) for _ in range(RUNS)]
                show(model, [r[0] for r in runs], [r[1] for r in runs])
            except Exception as e:  # noqa: BLE001 - a spike
                print(f"  {model}: failed: {str(e)[:200]}")
        for model in (s.realtime_model, "gpt-realtime-2.1"):
            try:
                runs = [await realtime_say(s, model, text) for _ in range(RUNS)]
                show(f"realtime {model}", [r[0] for r in runs], [r[1] for r in runs])
                print(f"    verbatim? {all(r[2].strip() == text for r in runs)}  e.g. {runs[0][2]!r}")
            except Exception as e:  # noqa: BLE001
                print(f"  realtime {model}: failed: {str(e)[:200]}")


if __name__ == "__main__":
    asyncio.run(main())
