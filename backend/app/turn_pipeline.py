"""The turn-by-turn voice pipeline: one recorded question in, one spoken reply out.

    WAV --> STT --> route --> TTS --> events + WAV
                     |
                     +-- the approved bank answer (ANSWER_ENGINE=1), checked by the controller
                     +-- otherwise a small text model (FALLBACK_MODEL) in the persona

It never touches the Realtime model: that is the live pipeline (WebRTC, sideband.py), which shares only
the case, the persona and the controller with this one. Every paid call is reserved before the first
one starts (budget.reserve_turn) and settled as it finishes. The reply keeps the shape the browser
already reads: Realtime-style events plus one WAV.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import HTTPException

from . import pricing
from .answer_engine import AnswerEngine, FactTag, bank_patient_id, bank_spoken_text, bank_verdict, speaking_instructions, text_llm
from .budget import MICROS, Budget
from .config import Settings
from .controller import is_noise
from .paid_voice import speak, transcribe, transcription_charge, transcription_reservation
from .prompt import build_instructions
from .sessions import Session

log = logging.getLogger("vip")

# The paid call in flight -> its budget charge id suffix. Its hold stays if it fails after the request may have gone out.
CHARGE = {"transcription": "stt", "fallback": "fallback", "speech": "tts"}
_FAILURES = (httpx.HTTPError, OSError, TimeoutError, ValueError, KeyError, TypeError, ArithmeticError, text_llm.FallbackError)


@dataclass
class Answer:
    """The route's result: the words to speak, and where they came from."""
    text: str
    source: str  # "vector_db" | "llm_fallback"
    entry_id: str | None = None
    confidence: float | None = None
    credit: Callable[[], Any] | None = None  # runs once the reply was spoken (a bank answer the controller missed)
    usage: dict[str, Any] | None = None
    micros: int = 0


def _refused(e: Exception) -> bool:
    """The provider refused the request outright (4xx): nothing was spent, so the hold can go."""
    if isinstance(e, httpx.HTTPStatusError):
        return 400 <= e.response.status_code < 500
    return isinstance(e, text_llm.FallbackError) and "returned 4" in str(e)


class TurnPipeline:
    def __init__(self, s: Settings, budget: Budget, engine: AnswerEngine | None,
                 fact_tags: dict[str, dict[str, FactTag | None]], transport: httpx.AsyncBaseTransport | None = None):
        self.s = s
        self.budget = budget
        self.engine = engine
        self.fact_tags = fact_tags
        self.transport = transport
        self._http: httpx.AsyncClient | None = None
        self._warmed = float("-inf")

    def ready(self) -> str | None:
        """Why this server cannot run turns (a configuration problem), or None."""
        if self.s.fallback_model not in text_llm.RATES:
            return f"FALLBACK_MODEL {self.s.fallback_model!r} has no price in text_llm.RATES"
        return None

    @property
    def http(self) -> httpx.AsyncClient:
        # One pooled keep-alive client: a fresh one per stage paid a TLS handshake each time. The asyncio.timeout
        # around each call is the real deadline, so the client timeout is only a backstop.
        if self._http is None:
            # keepalive_expiry: httpx drops idle connections after 5 s, shorter than the pause between two questions, so every
            # turn paid a new TLS handshake (measured: ~0.28 s on STT). The warm-up call below opens one while the student talks.
            self._http = httpx.AsyncClient(timeout=22, transport=self.transport, limits=httpx.Limits(keepalive_expiry=120))
        return self._http

    async def warm(self) -> None:
        """Open (or keep) the connection to OpenAI before the question's audio arrives. A free call; best effort."""
        now = time.monotonic()
        if now - self._warmed < 10:
            return
        self._warmed = now
        try:
            await self.http.get(f"{self.s.openai_base_url}/v1/models", headers={"Authorization": f"Bearer {self.s.budget_api_key}"},
                                timeout=5)
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    # --- stage 1: speech to text ---------------------------------------------------------------

    async def _transcribe(self, session: Session, turn: str, turn_id: str, audio: bytes, seconds: Any,
                          timing: dict[str, Any], t0: float) -> dict[str, Any]:
        async with asyncio.timeout(22):
            transcription = await transcribe(self.http, self.s, audio)
        timing["stt_ms"] = round((time.perf_counter() - t0) * 1000)
        micros, usage = transcription_charge(transcription, seconds)
        self.budget.settle(turn + ":stt", micros, usage)
        session.log.write("transcription_usage", item_id=turn_id, usage=usage, usd=micros / MICROS, source="server")
        return {"text": transcription["text"].strip(), "usage": usage, "micros": micros}

    # --- stage 2: the route, chosen by settings ------------------------------------------------

    async def _route(self, session: Session, turn: str, turn_id: str, question: str, timing: dict[str, Any],
                     t_search: float, step: list[str], started: set[str]) -> Answer:
        controller = session.controller
        patient_id = bank_patient_id(session.case.id, session.persona.id)
        if self.engine is not None and self.engine.has_bank(patient_id):
            t0 = time.perf_counter()
            hit = await asyncio.to_thread(self.engine.answer, session.id, patient_id, question, list(session.history))
            timing["engine_ms"] = round((time.perf_counter() - t0) * 1000)
            if hit is None:
                session.log.write("engine_miss", item_id=turn_id, question=question)
            else:
                # The controller decides what she may say; the bank only words it (answer_engine.bank_verdict).
                tag = self.fact_tags.get(session.case.id, {}).get(hit.entry_id)
                verdict = bank_verdict(tag, controller)
                if verdict != "skip":
                    credit = None
                    if verdict == "credit" and tag and controller:
                        credit = lambda: controller.credit(tag.fact, f"bank answer '{hit.entry_id}'", turn_id, question)
                    timing["search_ms"] = round((time.perf_counter() - t_search) * 1000, 2)
                    return Answer(bank_spoken_text(hit.reply_text), "vector_db", hit.entry_id, hit.confidence, credit)
                session.log.write("engine_skip", item_id=turn_id, question=question, entry_id=hit.entry_id,
                                  fact=tag.fact if tag else None, tier=tag.tier if tag else None)
        timing["search_ms"] = round((time.perf_counter() - t_search) * 1000, 2)
        return await self._text_answer(session, turn, turn_id, question, timing, step, started)

    async def _text_answer(self, session: Session, turn: str, turn_id: str, question: str, timing: dict[str, Any],
                           step: list[str], started: set[str]) -> Answer:
        step[:] = ["fallback"]
        started.add("fallback")
        controller = session.controller
        model = self.s.fallback_model
        # built after the controller saw the question, so the patient may tell exactly what is unlocked
        instructions = build_instructions(session.case, session.persona, session.mode, controller.unlocked if controller else None,
                                          mood_section=controller.mood.mood_section() if controller else "")
        t0 = time.perf_counter()
        async with asyncio.timeout(16):
            text, usage = await text_llm.generate(self.http, self.s.openai_base_url, self.s.budget_api_key, model,
                                                  instructions, question, session.history)
        micros = text_llm.charge_micros(model, usage)
        timing["generate_ms"] = round((time.perf_counter() - t0) * 1000)
        self.budget.settle(turn + ":fallback", micros, {"type": "fallback", "model": model, **usage})
        session.log.write("reply_usage", response_id=f"fallback_{turn_id[:8]}", usage=usage, usd=micros / MICROS, source="server")
        return Answer(text, "llm_fallback", usage=usage, micros=micros)

    # --- stage 3: text to speech ---------------------------------------------------------------

    async def _speak(self, session: Session, turn: str, text: str, timing: dict[str, Any],
                     on_audio: Callable[[bytes], Awaitable[None]] | None = None) -> tuple[str | None, Any, int]:
        t0 = time.perf_counter()
        style = speaking_instructions(session.persona)
        if session.controller:  # the mood after this question: the answer should sound like it (mood.py)
            style += " " + session.controller.mood.voice_line()
        async with asyncio.timeout(22):
            audio, seconds = await speak(self.http, self.s, text, self.s.voice or session.persona.voice, style, on_audio)
        micros = pricing.tts_micros(self.s.tts_model, seconds)
        self.budget.settle(turn + ":tts", micros, {"type": "tts", "model": self.s.tts_model, "tts_seconds": float(seconds), "chars": len(text)})
        timing["tts_ms"] = round((time.perf_counter() - t0) * 1000)
        return audio, seconds, micros

    # --- the turn ------------------------------------------------------------------------------

    def reserve(self, session: Session, turn_id: str, seconds: Any) -> str:
        """Book the worst case of the whole turn before any provider call. Raises the HTTP error to send."""
        result = self.budget.reserve_turn(
            f"{session.id}:{turn_id}", transcription_reservation(seconds),
            {"fallback": text_llm.reservation_micros(self.s.fallback_model), "tts": pricing.tts_reservation(self.s.tts_model)})
        if result == "duplicate":
            raise HTTPException(409, "This question was already submitted")
        if result == "cutoff":
            session.stop()
            raise HTTPException(402, "The budget cannot cover another interview turn")
        return f"{session.id}:{turn_id}"

    async def run(self, session: Session, turn_id: str, turn: str, audio: bytes, seconds: Any,
                  on_audio: Callable[[bytes], Awaitable[None]] | None = None,
                  on_events: Callable[[list[dict]], None] | None = None) -> dict[str, Any]:
        """`turn` is the id reserve() returned. Result: {"events", "audio", "error"}. With on_audio the reply's PCM goes
        there as it is spoken and "audio" is None; with on_events the transcript and the start of the reply go there as soon
        as they exist, and "events" holds only the rest."""
        session.turn_active = True
        t_received = time.perf_counter()
        timing: dict[str, Any] = {"question_ms": round(float(seconds) * 1000)}
        controller = session.controller
        events: list[dict] = []
        sent = 0

        def flush() -> None:
            nonlocal sent
            if on_events and len(events) > sent:
                on_events(events[sent:])
                sent = len(events)
        out_audio = None
        error = None

        async def first_audio(pcm: bytes) -> None:  # server time from the question's arrival to the patient's first sound
            if "first_audio_ms" not in timing:
                timing["first_audio_ms"] = round((time.perf_counter() - t_received) * 1000)
            await on_audio(pcm)

        step = ["transcription"]  # where the turn is; a CHARGE key while a paid call is in flight
        started = {"stt"}
        try:
            if controller:
                # The whole recording counts as the question's speech (the student's pace, mood.py).
                controller.handle({"type": "input_audio_buffer.speech_stopped",
                                   "audio_start_ms": 0, "audio_end_ms": round(float(seconds) * 1000)})
            heard = await self._transcribe(session, turn, turn_id, audio, seconds, timing, t_received)
            question = heard["text"]
            ignored = bool(controller and is_noise(question))
            # the conversation, kept by the server too (the browser's turn records can be lost with a closed tab)
            session.log.write("utterance", who="student", item_id=turn_id, text=question, noise=ignored or not question,
                              pipeline="turn")
            transcript_event = {"type": "conversation.item.input_audio_transcription.completed",
                                "item_id": turn_id, "transcript": question, "ignored": ignored,
                                "usage": heard["usage"], "usd": heard["micros"] / MICROS, "timing": {"stt_ms": timing["stt_ms"]}}
            events.append(transcript_event)
            flush()
            t_search = time.perf_counter()  # "find the answer": which facts the question unlocks
            if controller:
                controller.handle({"type": "input_audio_buffer.committed", "item_id": turn_id})
                controller.handle(transcript_event)
            if question and not ignored and not session.ended:
                step[:] = ["route"]
                answer = await self._route(session, turn, turn_id, question, timing, t_search, step, started)
                step[:] = ["speech"]
                started.add("tts")
                events.extend(self._reply_start(turn_id, answer))
                flush()  # the transcript and the reply's text reach the browser before its voice does
                out_audio, tts_seconds, tts_micros = await self._speak(session, turn, answer.text, timing, first_audio if on_audio else None)
                events.append(self._reply_done(turn_id, answer, tts_seconds, tts_micros, timing))
                session.log.write("reply_usage", response_id=f"resp_bank_{turn_id[:8]}", usage={"type": "tts", "seconds": float(tts_seconds)},
                                  usd=tts_micros / MICROS, source="server")
                session.log.write("utterance", who="patient", item_id=f"item_bank_{turn_id[:8]}", response_id=f"resp_bank_{turn_id[:8]}",
                                  text=answer.text, pipeline="turn", source=answer.source, entry_id=answer.entry_id)
                if answer.credit:
                    answer.credit()
                session.history.append((question, answer.text))
                session.history = session.history[-8:]
                if controller:
                    for event in events[1:]:
                        controller.handle(event)
        except _FAILURES as e:
            # A send may have reached OpenAI even if its result was lost. Keep that reservation.
            if _refused(e) and step[0] in CHARGE:
                self.budget.settle(f"{turn}:{CHARGE[step[0]]}", 0)
            log.warning("Paid turn %s failed at %s: %s: %s", turn, step[0], type(e).__name__, str(e)[:500])
            session.log.write("turn_error", item_id=turn_id, step=step[0], error=f"{type(e).__name__}: {str(e)[:500]}")
            error = "The question could not be transcribed." if step[0] == "transcription" else "The patient reply could not be completed."
            if not events:
                events.append({"type": "conversation.item.input_audio_transcription.failed", "item_id": turn_id})
        finally:
            for name in ("fallback", "tts"):
                if name not in started:
                    self.budget.settle(f"{turn}:{name}", 0)  # never sent: release the hold
            session.turn_active = False
            timing["server_ms"] = round((time.perf_counter() - t_received) * 1000)
            log.info("Turn %s: STT %s ms | search %s ms | generate %s ms | TTS %s ms | first audio %s ms | total %s ms",
                     turn, timing.get("stt_ms"), timing.get("search_ms"), timing.get("generate_ms"),
                     timing.get("tts_ms"), timing.get("first_audio_ms"), timing["server_ms"])
            session.log.write("server_timing", item_id=turn_id, pipeline="turn", **timing)
        return {"events": events[sent:], "audio": out_audio, "error": error}

    def _reply_start(self, turn_id: str, answer: Answer) -> list[dict]:
        """The reply, shaped like a Realtime one: the browser's transcript and cost code read these."""
        rid, iid = f"resp_bank_{turn_id[:8]}", f"item_bank_{turn_id[:8]}"
        return [
            {"type": "response.created", "response": {"id": rid, "status": "in_progress"}},
            {"type": "response.output_item.added", "response_id": rid, "item": {"type": "message", "role": "assistant", "id": iid}},
            {"type": "response.output_audio_transcript.done", "response_id": rid, "item_id": iid, "transcript": answer.text},
        ]

    def _reply_done(self, turn_id: str, answer: Answer, seconds: Any, tts_micros: int, timing: dict[str, Any]) -> dict:
        rid = f"resp_bank_{turn_id[:8]}"
        audio_ms = round(float(seconds) * 1000)
        timing.update(source=answer.source, matched_entry_id=answer.entry_id, confidence=answer.confidence, audio_ms=audio_ms)
        return {"type": "response.done", "response": {"id": rid, "status": "completed"}, "usd": (tts_micros + answer.micros) / MICROS,
                "source": answer.source, "matched_entry_id": answer.entry_id,
                "timing": {"engine_ms": timing.get("engine_ms"), "generate_ms": timing.get("generate_ms"),
                           "tts_ms": timing["tts_ms"], "audio_ms": audio_ms}}
