"""Budget for live calls (pipeline "live").

A live call has no per-turn request we could reserve money for: audio flows between the
browser and OpenAI. So the sideband books every reply's and every transcription's real cost as
soon as OpenAI reports it, and when the shared cap is reached the server hangs up the calls.
The overshoot is at most the replies already running at that moment (a few tenths of a cent each
on the mini model). The turn pipeline keeps its stricter reserve-then-settle (paid_voice.py).
"""

from __future__ import annotations

import itertools
from collections.abc import Awaitable, Callable
from typing import Any

from . import pricing
from .budget import MICROS, Budget
from .sessions import Session

_ids = itertools.count(1)


def make_accountant(
    session: Session,
    model: str,
    budget: Budget,
    on_cutoff: Callable[[], Awaitable[None] | None],
) -> Callable[[dict[str, Any]], Awaitable[None]]:
    """An on_event hook for run_sideband: books usage, calls on_cutoff once at the cap."""
    state = {"cut": False}

    async def account(event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "response.done":
            r = event.get("response") or {}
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
