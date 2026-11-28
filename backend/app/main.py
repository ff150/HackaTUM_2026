"""FastAPI app. Run from backend/:  uvicorn app.main:app --reload --port 8000

Routes (all under /api, proxied by Vite in dev and nginx in production):
  GET  /api/health                 key present? which model and mode?
  GET  /api/config                 cases + personas for the picker, modes, prices
  GET  /api/budget                 Shared spend and cutoff status
  POST /api/session                Start an interview without making a billable call
  POST /api/session/{id}/turn/{turn_id}   WAV question in, transcript and patient reply out
  POST /api/session/{id}/end       browser hung up
  POST /api/log                    browser records (turns, latency, usage) -> logs/<id>.jsonl

Run a single worker: live interviews are kept in this process. Budget state persists in SQLite.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from websockets.exceptions import WebSocketException

from . import pricing
from .budget import Budget, MICROS
from .cases import load_case, scan_cases
from .config import MODES, Settings
from .controller import ControllerSession
from .logs import SessionLog, existing_log, new_session_id
from .paid_voice import (
    MAX_STT_RESERVATION, MAX_WAV_BYTES, TRANSCRIBE_MODEL, patient_reply, transcribe,
    transcription_charge, transcription_reservation, wav_seconds,
)
from .prompt import build_instructions
from .sessions import Session, SessionStore

log = logging.getLogger("vip")

BROWSER_KINDS = {
    "turn", "latency", "usage", "transcription_usage", "turn_truncated",
    "error", "events_seen", "client", "watchdog", "exam_request",
}
RESERVED_KEYS = {"session_id", "kind", "ts", "source"}
LOG_KEY_RE = re.compile(r"[a-z_]{1,40}")
MAX_LOG_BYTES = 64 * 1024
TURN_ID_RE = re.compile(r"[a-f0-9-]{36}")


async def _read_limited(request: Request, limit: int) -> bytes:
    """Read the body but stop at `limit` bytes instead of holding an unbounded upload in memory."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, "request body too large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(413, "request body too large")
    return bytes(body)


def create_app(settings: Settings | None = None, http_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    s = settings or Settings.from_env()
    sessions = SessionStore()
    max_age_s = (s.max_session_minutes + 10) * 60  # the browser hangs up at max_session_minutes

    reply_limit = pricing.reply_reservation(s.realtime_model) if s.realtime_model in pricing.REALTIME else None
    budget = Budget(s.log_dir / "budget.sqlite3", s.budget_phase, s.budget_opening_usd,
                    (reply_limit or 0) + MAX_STT_RESERVATION)
    app = FastAPI(title="VIP – Virtual Interview Patient")
    app.state.settings = s
    app.state.sessions = sessions
    app.state.http_transport = http_transport
    if s.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(s.cors_origins),
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "has_key": bool(s.budget_api_key),
            "model": s.realtime_model,
            "mode": s.disclosure_mode,
            "transport": "server",
            "delivery": "instructions",
            "live_sessions": len(sessions.all()),
        }

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        valid, case_errors = scan_cases(s.cases_dir)
        cases = []
        for c in valid:
            cases.append({
                "id": c.id,
                "title": c.title,
                "personas": [
                    {"id": p.id, "name": p.name, "age": p.age, "style": p.style, "voice": s.voice or p.voice}
                    for p in c.personas
                ],
            })
        return {
            "default_case": s.default_case,
            "default_mode": s.disclosure_mode,
            "modes": list(s.allowed_modes),
            "cases": cases,
            "case_errors": case_errors,
            "has_key": bool(s.budget_api_key),
            "access_code_required": bool(s.access_code),
            "vad_threshold": s.vad_threshold,
            "vad_prefix_ms": s.vad_prefix_ms,
            "vad_silence_ms": s.vad_silence_ms,
            "max_session_minutes": s.max_session_minutes,
            "idle_stop_minutes": s.idle_stop_minutes,
            "pricing": {
                "realtime_model": s.realtime_model,
                "realtime": pricing.REALTIME.get(s.realtime_model),
                "transcribe": pricing.TRANSCRIBE,
            },
        }

    @app.post("/api/session")
    async def create_session(request: Request, case: str | None = None, persona: str | None = None, mode: str | None = None) -> dict:
        if s.require_access_code and not s.access_code:
            # public server: never let anyone on the internet spend the key
            raise HTTPException(503, "this server needs ACCESS_CODE in /etc/avelios/secrets.env before sessions can start")
        if s.access_code and not secrets.compare_digest(request.headers.get("x-access-code", ""), s.access_code):
            raise HTTPException(401, "access code required")
        if not s.budget_api_key:
            raise HTTPException(503, "The OpenAI key for this budget phase is missing")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "expected Content-Type: application/json")
        if reply_limit is None:
            raise HTTPException(503, "The configured voice model has no verified budget limit")
        if TRANSCRIBE_MODEL not in s.transcribe_models:
            raise HTTPException(503, "TRANSCRIBE_MODELS must include gpt-transcribe for budgeted audio uploads")
        mode = mode or s.disclosure_mode
        if mode not in MODES:
            raise HTTPException(400, f"mode must be one of {', '.join(MODES)}")
        if mode not in s.allowed_modes:
            raise HTTPException(403, f"mode {mode!r} is switched off on this server (ALLOWED_MODES)")
        try:
            the_case = load_case(s.cases_dir, case or s.default_case)
            the_persona = the_case.persona(persona)
        except KeyError as e:
            raise HTTPException(404, str(e.args[0]))
        except ValueError as e:  # the case file exists but is broken
            raise HTTPException(422, f"case file {case or s.default_case!r} is invalid: {str(e)[:1500]}")
        snapshot = budget.snapshot()
        if not snapshot["can_start"]:
            raise HTTPException(402, "The budget cannot cover another interview turn")
        sessions.sweep(max_age_s)
        sid = new_session_id()
        slog = SessionLog(s.log_dir, sid)
        session = Session(sid, the_case, the_persona, mode, slog, transcribe_model=TRANSCRIBE_MODEL)
        slog.write(
            "session_started",
            case=the_case.id,
            persona=the_persona.id,
            mode=mode,
            transport="server",
            delivery="instructions" if mode == "controller" else "",
            model=s.realtime_model,
            transcribe_model=TRANSCRIBE_MODEL,
            transcribe_language=s.transcribe_language,
            turn_detection={"type": "browser_vad", "threshold": s.vad_threshold,
                            "prefix_padding_ms": s.vad_prefix_ms, "silence_duration_ms": s.vad_silence_ms},
            voice=s.voice or the_persona.voice,
            budget_phase=s.budget_phase,
        )
        if mode == "controller":
            session.controller = ControllerSession(
                the_case, the_persona, delivery="instructions", log=lambda kind, **f: slog.write(kind, **f)
            )
        sessions.add(session)
        return {"sessionId": sid, "mode": mode, "transcribeModel": TRANSCRIBE_MODEL, "budget": snapshot}

    @app.get("/api/budget")
    def get_budget(response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return budget.snapshot()

    @app.post("/api/session/{session_id}/turn/{turn_id}")
    async def submit_turn(session_id: str, turn_id: str, request: Request) -> dict:
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "unknown session")
        if session.ended:
            raise HTTPException(402, "The budget cannot cover another interview turn")
        if not TURN_ID_RE.fullmatch(turn_id):
            raise HTTPException(400, "invalid turn ID")
        if request.headers.get("content-type") != "audio/wav":
            raise HTTPException(415, "expected Content-Type: audio/wav")
        body = await _read_limited(request, MAX_WAV_BYTES)
        try:
            seconds = wav_seconds(body)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        if session.ended:
            raise HTTPException(409, "This interview has ended")
        if session.turn_active:
            raise HTTPException(409, "This interview is already processing a question")
        assert reply_limit is not None
        turn = f"{session_id}:{turn_id}"
        result = budget.reserve_turn(turn, transcription_reservation(seconds), reply_limit)
        if result == "duplicate":
            raise HTTPException(409, "This question was already submitted")
        if result == "cutoff":
            session.stop()
            raise HTTPException(402, "The budget cannot cover another interview turn")

        session.turn_active = True
        controller = session.controller
        events: list[dict] = []
        reply_started = False
        audio = None
        error = None
        try:
            if controller:
                controller.handle({"type": "input_audio_buffer.speech_stopped"})
            async with httpx.AsyncClient(timeout=20, transport=app.state.http_transport) as client:
                async with asyncio.timeout(22):
                    transcription = await transcribe(client, s, body)
            stt_micros, usage = transcription_charge(transcription, seconds)
            budget.settle(turn + ":stt", stt_micros, usage)
            session.log.write("transcription_usage", item_id=turn_id, usage=usage, usd=stt_micros / MICROS, source="server")
            question = transcription["text"].strip()
            transcript_event = {"type": "conversation.item.input_audio_transcription.completed",
                                "item_id": turn_id, "transcript": question, "usage": usage, "usd": stt_micros / MICROS}
            events.append(transcript_event)
            if controller:
                controller.handle({"type": "input_audio_buffer.committed", "item_id": turn_id})
                controller.handle(transcript_event)
            if question and not session.ended:
                instructions = build_instructions(session.case, session.persona, session.mode,
                                                  controller.unlocked if controller else None)
                reply_started = True
                reply_events, audio = await patient_reply(s, instructions, s.voice or session.persona.voice,
                                                          question, session.history)
                events.extend(reply_events)
                response = reply_events[-1]["response"]
                usage = response["usage"]
                micros = pricing.reply_micros(s.realtime_model, usage)
                budget.settle(turn + ":reply", micros, usage)
                reply_events[-1]["usd"] = micros / MICROS
                session.log.write("reply_usage", response_id=response["id"], usage=usage, usd=micros / MICROS, source="server")
                answer = next((e["transcript"] for e in reversed(reply_events)
                               if e["type"] == "response.output_audio_transcript.done"), "")
                session.history.append((question, answer))
                session.history = session.history[-8:]
                if controller:
                    for event in reply_events:
                        controller.handle(event)
        except (httpx.HTTPError, OSError, TimeoutError, WebSocketException, ValueError, KeyError, TypeError, ArithmeticError) as e:
            # A send may have reached OpenAI even if its result was lost. Keep that reservation.
            if isinstance(e, httpx.HTTPStatusError) and 400 <= e.response.status_code < 500:
                budget.settle(turn + ":stt", 0)
            log.warning("Paid turn %s failed: %s", turn, type(e).__name__)
            error = "The patient reply could not be completed." if reply_started else "The question could not be transcribed."
            if not events:
                events.append({"type": "conversation.item.input_audio_transcription.failed", "item_id": turn_id})
        finally:
            if not reply_started:
                budget.settle(turn + ":reply", 0)
            session.turn_active = False
        snapshot = budget.snapshot()
        if snapshot["cutoff"]:
            for active_session in sessions.all():
                active_session.stop()
        return {"events": events, "audio": audio, "budget": snapshot, "error": error}

    @app.post("/api/session/{session_id}/end")
    async def end_session(session_id: str) -> dict[str, Any]:
        session = sessions.pop(session_id)
        if session is None:
            raise HTTPException(404, "unknown session")
        session.stop()
        session.log.write("session_ended", unlocked=session.controller.unlocked if session.controller else None)
        return {"ok": True}

    @app.post("/api/log")
    async def browser_log(request: Request) -> dict[str, Any]:
        # Late records (after /end, e.g. the final flush on tab close) are accepted on purpose.
        body = await _read_limited(request, MAX_LOG_BYTES)
        try:
            data = json.loads(body)
        except ValueError:
            raise HTTPException(400, "expected JSON")
        if not isinstance(data, dict):
            raise HTTPException(400, "expected a JSON object")
        slog = existing_log(s.log_dir, data.get("session_id", ""))
        if slog is None:
            raise HTTPException(404, "unknown session")
        kind = data.get("kind")
        if not isinstance(kind, str) or kind not in BROWSER_KINDS:
            raise HTTPException(400, f"kind must be one of {sorted(BROWSER_KINDS)}")
        fields = {k: v for k, v in data.items() if k not in RESERVED_KEYS and LOG_KEY_RE.fullmatch(k)}
        slog.write(kind, source="browser", **fields)
        return {"ok": True}

    return app


app = create_app()
