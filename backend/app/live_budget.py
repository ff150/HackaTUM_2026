"""Budget and timing for live calls (pipeline "live").

A live call has no per-turn request we could reserve money for: audio flows between the
browser and OpenAI. So the sideband books every reply's and every transcription's real cost as
soon as OpenAI reports it, and when the shared cap is reached the server hangs up the calls.
The overshoot is at most the replies already running at that moment (a few tenths of a cent each
on the mini model). The turn pipeline keeps its stricter reserve-then-settle (paid_voice.py).

The same hook logs a `server_timing` record per reply, as seen from the server: end of the
student's speech -> transcript (stt_ms) -> reply started (wait_ms, from end of speech) -> reply
done (reply_ms). The browser measures what the student hears (latency at the ear).
"""

from __future__ import annotations

import itertools
import time
from collections.abc import Awaitable, Callable
from typing import Any

from . import pricing
from .budget import MICROS, Budget
from .controller import is_noise
from .sessions import Session

_ids = itertools.count(1)


def make_accountant(
    session: Session,
    model: str,
    budget: Budget,
    on_cutoff: Callable[[], Awaitable[None] | None],
    clock: Callable[[], float] = time.monotonic,
) -> Callable[[dict[str, Any]], Awaitable[None]]:
    """An on_event hook for run_sideband: books usage, logs timing, calls on_cutoff once at the cap."""
    state: dict[str, Any] = {"cut": False, "stopped": None, "transcript": None, "created": {}}

    def ms(a: float | None, b: float | None) -> int | None:
        return round((b - a) * 1000) if a is not None and b is not None and b >= a else None

    async def account(event: dict[str, Any]) -> None:
        kind = event.get("type")
        now = clock()
        # the conversation, kept by the server too (the browser's turn records can be lost with a closed tab)
        if kind == "conversation.item.input_audio_transcription.completed":
            text = (event.get("transcript") or "").strip()
            session.log.write("utterance", who="student", item_id=event.get("item_id"), text=text,
                              noise=is_noise(text), pipeline="live")
        elif kind == "response.output_audio_transcript.done":
            session.log.write("utterance", who="patient", item_id=event.get("item_id"), response_id=event.get("response_id"),
                              text=(event.get("transcript") or "").strip(), pipeline="live")
        if kind == "input_audio_buffer.speech_stopped":
            state["stopped"], state["transcript"] = now, None
        elif kind == "conversation.item.input_audio_transcription.completed" and state["stopped"] is not None:
            state["transcript"] = state["transcript"] or now
        elif kind == "response.created":
            r = event.get("response") or {}
            # who asked for it: the controller, the browser watchdog, or the model itself (prompt mode)
            state["created"][r.get("id")] = (now, (r.get("metadata") or {}).get("source") or "auto")
        if kind == "response.done":
            r = event.get("response") or {}
            created, source = state["created"].pop(r.get("id"), (None, "auto"))
            stopped = state["stopped"] if state["stopped"] is not None and created is not None and state["stopped"] <= created else None
            session.log.write(
                "server_timing", pipeline="live", response_id=r.get("id"), status=r.get("status"),
                stt_ms=ms(stopped, state["transcript"]) if stopped is not None else None,
                wait_ms=ms(stopped, created), reply_ms=ms(created, now),
                source=source,
            )
            if stopped is not None:
                state["stopped"] = state["transcript"] = None  # this speech has its reply
            usage = r.get("usage")
            if not usage:
                return
            micros = pricing.live_reply_micros(model, usage)
            budget.record(f"{session.id}:reply:{r.get('id') or next(_ids)}", micros, usage)
            session.log.write("reply_usage", response_id=r.get("id"), usage=usage, usd=micros / MICROS, source="sideband")
        elif kind == "conversation.item.input_audio_transcription.completed" and event.get("usage"):
            usage = event["usage"]
            micros = pricing.transcription_micros(session.transcribe_model, usage)
            budget.record(f"{session.id}:stt:{event.get('item_id') or next(_ids)}", micros, usage)
            session.log.write("transcription_usage", item_id=event.get("item_id"), usage=usage, usd=micros / MICROS, source="sideband")
        else:
            return
        if not state["cut"] and budget.snapshot()["cutoff"]:
            state["cut"] = True
            session.log.write("budget_cutoff", source="sideband")
            result = on_cutoff()
            if result is not None:
                await result

    return account
