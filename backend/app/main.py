"""FastAPI app. Run from backend/:  uvicorn app.main:app --reload --port 8000

Routes (all under /api, proxied by Vite in dev and nginx in production):
  GET  /api/health                 key present? which model and mode?
  GET  /api/config                 cases + personas for the picker, modes, prices
  GET  /api/budget                 Shared spend and cutoff status
  POST /api/session                Start an interview. Two voice pipelines (VOICE_PIPELINE, ALLOWED_PIPELINES):
                                     live: SDP offer in (application/sdp), SDP answer out; one WebRTC call
                                       (headers X-Session-Id, X-Call-Id, ...), cost booked by the sideband
                                     turn: JSON in, no billable call yet; each question goes to /turn
  POST /api/session/{id}/turn/{turn_id}   turn: WAV question in, transcript and patient reply out
  POST /api/session/{id}/events    live + relay transport only: Realtime events in, client events out
  POST /api/session/{id}/end       browser hung up
  POST /api/log                    browser records (turns, latency, usage) -> logs/<id>.jsonl
  POST /api/session/{id}/feedback      {"diagnosis": [up to 3, most likely first]} -> rule-based report
  POST /api/session/{id}/feedback/llm  same body -> LLM coach panel (or {"enabled": false})

Run a single worker: live interviews (controller state, sideband) are kept in this process.
Budget state persists in SQLite.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from websockets.exceptions import WebSocketException

from . import pricing
<<<<<<< HEAD
from .answer_engine import AnswerEngine, bank_patient_id, build_engine, speaking_instructions, text_llm
=======
from .answer_engine import AnswerEngine, bank_patient_id, bank_spoken_text, bank_verdict, build_engine, load_fact_tags, speaking_instructions
>>>>>>> 9945a1fcc9b2dfe526e466434830f60964efec67
from .budget import Budget, MICROS
from .cases import load_case, persona_options, persona_with_traits, scan_cases
from .config import MODES, Settings
from .controller import NOISE_PHRASES, NOISE_WORDS, ControllerSession, is_noise
from .feedback import build_feedback, clean_guesses, read_records
from .feedback_llm import LlmError, coach, coach_charge, coach_reservation
from .live_budget import make_accountant
from .logs import SessionLog, existing_log, new_session_id
from .paid_voice import (
    MAX_STT_RESERVATION, MAX_WAV_BYTES, TRANSCRIBE_MODEL, patient_reply, transcribe,
    speak, transcription_charge, transcription_reservation, wav_seconds,
)
from .prompt import build_instructions
from .realtime import RealtimeError, create_call, hangup_call
from .sessions import Session, SessionStore
from .sideband import run_sideband

log = logging.getLogger("vip")

BROWSER_KINDS = {
    "turn", "latency", "usage", "transcription_usage", "turn_truncated",
    "error", "events_seen", "client", "watchdog", "exam_request",
}
RESERVED_KEYS = {"session_id", "kind", "ts", "source"}
LOG_KEY_RE = re.compile(r"[a-z_]{1,40}")
MAX_LOG_BYTES = 64 * 1024
MAX_FEEDBACK_BYTES = 4 * 1024
MAX_SDP_BYTES = 64 * 1024
MAX_RELAY_BYTES = 64 * 1024
MAX_RELAY_EVENTS = 20
TURN_ID_RE = re.compile(r"[a-f0-9-]{36}")
_KEY_RE = re.compile(r"sk-[A-Za-z0-9_*\-]{4,}")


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


def _report_task_error(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error("sideband task failed", exc_info=task.exception())


def _redact(text: str) -> str:
    """OpenAI's 401 message quotes the masked key; keep it off the projector."""
    return _KEY_RE.sub("sk-…", text)


def create_app(settings: Settings | None = None, http_transport: httpx.AsyncBaseTransport | None = None,
               engine: AnswerEngine | None = None) -> FastAPI:
    s = settings or Settings.from_env()
    engine = engine if engine is not None else build_engine(s)  # None: every question goes to the Realtime model
    fact_tags = load_fact_tags() if engine is not None else {}  # what each bank answer tells, checked per hit
    sessions = SessionStore()
    max_age_s = (s.max_session_minutes + 10) * 60  # the browser hangs up at max_session_minutes

    reply_limit = pricing.reply_reservation(s.realtime_model) if s.realtime_model in pricing.REALTIME else None
    coach_limit = coach_reservation(s.feedback_model)
    budget = Budget(s.log_dir / "budget.sqlite3", s.budget_phase, s.budget_opening_usd,
                    (reply_limit or 0) + MAX_STT_RESERVATION)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        # Server shutting down (or --reload): close the sidebands and let them log it.
        tasks = [t for t in (x.sideband_task for x in sessions.all()) if t and not t.done()]
        for session in sessions.all():
            session.stop()
        if tasks:
            await asyncio.wait(tasks, timeout=2)

    app = FastAPI(title="VIP – Virtual Interview Patient", lifespan=lifespan)
    app.state.settings = s
    app.state.sessions = sessions
    app.state.http_transport = http_transport
    if s.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(s.cors_origins),
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Session-Id", "X-Call-Id", "X-Mode", "X-Transcribe-Model", "X-Transport", "X-Pipeline",
                            "X-Case", "X-Persona", "X-Random"],
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "has_key": bool(s.budget_api_key),
            "model": s.realtime_model,
            "mode": s.disclosure_mode,
            "pipelines": list(s.allowed_pipelines),
            "default_pipeline": s.voice_pipeline,
            "transport": s.controller_transport,  # live pipeline, controller mode
            "delivery": s.unlock_delivery,  # live pipeline; the turn pipeline re-sends instructions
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
                # attribution (CC BY / OGL require it): names, links and licences only, never case facts
                "sources": [{"name": src.name, "url": src.url, "licence": src.licence} for src in c.sources],
                "personas": [
                    {"id": p.id, "name": p.name, "age": p.age, "style": p.style, "voice": s.voice or p.voice,
                     # the editable traits, for the personality editor (no case facts in these)
                     "hexaco": p.hexaco, "humour": p.humour, "cefr": p.cefr,
                     "speaking_style": p.speaking_style, "opening_line": p.opening_line}
                    for p in c.personas
                ],
            })
        return {
            "default_case": s.default_case,
            "default_mode": s.disclosure_mode,
            "modes": list(s.allowed_modes),
            "pipelines": list(s.allowed_pipelines),
            "default_pipeline": s.voice_pipeline,
            "transport": s.controller_transport,
            "watchdog_ms": s.watchdog_ms,
            "persona_options": persona_options(),
            "voice_override": s.voice,  # VOICE in .env: every persona speaks with it, the editor's voice is ignored
            "cases": cases,
            "case_errors": case_errors,
            "has_key": bool(s.budget_api_key),
            "access_code_required": bool(s.access_code),
            "vad_silence_ms": s.vad_silence_ms,
            "max_session_minutes": s.max_session_minutes,
            "idle_stop_minutes": s.idle_stop_minutes,
            "feedback_llm": s.feedback_llm and bool(s.budget_api_key) and coach_limit is not None,
            "noise": {"phrases": sorted(NOISE_PHRASES), "words": sorted(NOISE_WORDS)},
            "vad_threshold": s.vad_threshold,
            "vad_prefix_ms": s.vad_prefix_ms,
            "pricing": {
                "realtime_model": s.realtime_model,
                "realtime": pricing.REALTIME.get(s.realtime_model),
                "transcribe": pricing.TRANSCRIBE,
            },
        }

    async def end_live_call(session: Session, reason: str) -> None:
        """Hang up a live call from the server, then stop the session."""
        if session.call_id and not session.info.get("hung_up"):
            session.info["hung_up"] = reason
            async with httpx.AsyncClient(timeout=10, transport=app.state.http_transport) as client:
                ok = await hangup_call(client, s, session.call_id)
            session.log.write("call_hung_up", reason=reason, ok=ok)
        session.stop()

    async def cutoff_all() -> None:
        """The cap is reached: end every interview, live calls included."""
        for other in sessions.all():
            if other.call_id:
                await end_live_call(other, "budget")
            else:
                other.stop()

    def start_cutoff() -> None:
        # Its own task: stopping a session cancels that session's sideband task, which may be
        # the one that noticed the cap.
        asyncio.create_task(cutoff_all())

    async def live_sideband(session: Session) -> None:
        run_controller = session.controller is not None and s.controller_transport == "sideband"
        account = make_accountant(session, s.realtime_model, budget, start_cutoff)
        await run_sideband(session, s, on_event=account, run_controller=run_controller)
        if not session.ended and session.info.get("sideband") in ("failed", "gave_up"):
            # Nobody books this call's cost any more: end it rather than let it run unmetered.
            await end_live_call(session, "no budget accounting")

    def pick_random(case: str | None, persona: str | None, avoid: str | None) -> tuple[str | None, str | None, bool]:
        """case=random / persona=random: the server picks (logged), avoiding the cases in `avoid`
        (comma-separated, e.g. the one just played) while others are left."""
        if case != "random" and persona != "random":
            return case, persona, False
        rng = secrets.SystemRandom()
        valid, _ = scan_cases(s.cases_dir)
        if not valid:
            raise HTTPException(404, "no valid case to pick from")
        if case == "random":
            skip = {x.strip() for x in (avoid or "").split(",") if x.strip()}
            choice = rng.choice([c for c in valid if c.id not in skip] or valid)
        else:
            choice = next((c for c in valid if c.id == (case or s.default_case)), None)
            if choice is None:
                return case, persona, False  # let the normal lookup report it
        if persona == "random" or case == "random":
            persona = rng.choice(choice.personas).id
        return choice.id, persona, True

    @app.post("/api/session")
    async def create_session(request: Request, case: str | None = None, persona: str | None = None, mode: str | None = None,
                             avoid: str | None = None, traits: str | None = None) -> Any:
        if s.require_access_code and not s.access_code:
            # public server: never let anyone on the internet spend the key
            raise HTTPException(503, "this server needs ACCESS_CODE in /etc/avelios/secrets.env before sessions can start")
        if s.access_code and not secrets.compare_digest(request.headers.get("x-access-code", ""), s.access_code):
            raise HTTPException(401, "access code required")
        if not s.budget_api_key:
            raise HTTPException(503, "The OpenAI key for this budget phase is missing")
        # The body's type picks the pipeline. Neither is a "simple" content type, so another
        # website can't make a visitor's browser start interviews on our key without a CORS
        # preflight (which we refuse).
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        pipeline = {"application/sdp": "live", "application/json": "turn"}.get(content_type)
        if pipeline is None:
            raise HTTPException(415, "expected Content-Type: application/sdp (live call) or application/json (turn by turn)")
        if pipeline not in s.allowed_pipelines:
            raise HTTPException(403, f"the {pipeline!r} voice pipeline is switched off on this server (ALLOWED_PIPELINES)")
        if s.realtime_model not in pricing.REALTIME:
            raise HTTPException(503, "The configured voice model has no verified budget limit")
        if pipeline == "turn" and TRANSCRIBE_MODEL not in s.transcribe_models:
            raise HTTPException(503, "TRANSCRIBE_MODELS must include gpt-transcribe for budgeted audio uploads")
        mode = mode or s.disclosure_mode
        if mode not in MODES:
            raise HTTPException(400, f"mode must be one of {', '.join(MODES)}")
        if mode not in s.allowed_modes:
            raise HTTPException(403, f"mode {mode!r} is switched off on this server (ALLOWED_MODES)")
        case, persona, picked = pick_random(case, persona, avoid)
        try:
            the_case = load_case(s.cases_dir, case or s.default_case)
            the_persona = the_case.persona(persona)
        except KeyError as e:
            raise HTTPException(404, str(e.args[0]))
        except ValueError as e:  # the case file exists but is broken
            raise HTTPException(422, f"case file {case or s.default_case!r} is invalid: {str(e)[:1500]}")
        override: dict[str, Any] = {}
        if traits:  # this session's personality changes from the setup screen (testing)
            if len(traits) > 4000:
                raise HTTPException(413, "traits too long")
            try:
                the_persona, override = persona_with_traits(the_persona, json.loads(traits))
            except ValueError as e:  # also bad JSON (JSONDecodeError) and pydantic's ValidationError
                raise HTTPException(400, f"invalid traits: {str(e)[:500]}")
        snapshot = budget.snapshot()
        if not snapshot["can_start"]:
            raise HTTPException(402, "The budget cannot cover another interview turn")
        sessions.sweep(max_age_s)
        if pipeline == "live":
            return await start_live(request, the_case, the_persona, mode, picked, override)

        sid = new_session_id()
        slog = SessionLog(s.log_dir, sid)
        session = Session(sid, the_case, the_persona, mode, slog, transcribe_model=TRANSCRIBE_MODEL)
        session.info["pipeline"] = "turn"
        slog.write(
            "session_started",
            case=the_case.id,
            persona=the_persona.id,
            mode=mode,
            pipeline="turn",
            random=picked,
            persona_override=override or None,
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
        return {"sessionId": sid, "mode": mode, "pipeline": "turn", "case": the_case.id, "persona": the_persona.id,
                "random": picked, "transcribeModel": TRANSCRIBE_MODEL, "voice": s.voice or the_persona.voice,
                "budget": snapshot}

    async def start_live(request: Request, the_case: Any, the_persona: Any, mode: str, picked: bool,
                         override: dict[str, Any]) -> Response:
        body = await _read_limited(request, MAX_SDP_BYTES)
        sdp_offer = body.decode("utf-8", errors="replace")
        if not sdp_offer.startswith("v="):
            raise HTTPException(400, "expected an SDP offer in the request body")
        instructions = build_instructions(the_case, the_persona, mode)
        try:
            async with httpx.AsyncClient(timeout=20, transport=app.state.http_transport) as client:
                call = await create_call(client, s, the_case, the_persona, mode, instructions, sdp_offer)
        except RealtimeError as e:
            log.error("realtime call failed: %s", e)
            raise HTTPException(502, f"OpenAI rejected the session ({e.status}): {_redact(e.body[:1000])}")
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Could not reach OpenAI: {type(e).__name__}")

        sid = new_session_id()
        slog = SessionLog(s.log_dir, sid)
        session = Session(sid, the_case, the_persona, mode, slog, call.call_id, call.transcribe_model)
        session.info["pipeline"] = "live"
        transport = s.controller_transport if mode == "controller" else ""
        metered = s.controller_transport == "sideband" and bool(call.call_id)
        slog.write(
            "session_started",
            case=the_case.id,
            persona=the_persona.id,
            mode=mode,
            pipeline="live",
            random=picked,
            persona_override=override or None,
            transport=transport,
            delivery=s.unlock_delivery if mode == "controller" else "",
            model=s.realtime_model,
            transcribe_model=call.transcribe_model,
            transcribe_language=call.transcribe_language,
            call_id=call.call_id,
            turn_detection=call.config["audio"]["input"]["turn_detection"],
            voice=call.config["audio"]["output"]["voice"],
            instructions=instructions,
            budget_phase=s.budget_phase,
            metered=metered,
        )
        if mode == "controller":
            session.controller = ControllerSession(
                the_case, the_persona, delivery=s.unlock_delivery, log=lambda kind, **f: slog.write(kind, **f)
            )
        if metered:
            # The sideband books the call's cost (every mode) and runs the controller (controller mode).
            session.sideband_task = asyncio.create_task(live_sideband(session))
            session.sideband_task.add_done_callback(_report_task_error)
        else:
            # relay transport (a dev fallback): the browser feeds the controller, nobody books the cost
            session.info["sideband"] = "off" if call.call_id else "failed"
            slog.write("sideband", state="off" if call.call_id else "no_call_id", metered=False)
        sessions.add(session)
        headers = {
            "X-Session-Id": sid,
            "X-Call-Id": call.call_id or "",
            "X-Mode": mode,
            "X-Transcribe-Model": call.transcribe_model,
            "X-Transport": transport,
            "X-Pipeline": "live",
            "X-Case": the_case.id,
            "X-Persona": the_persona.id,
            "X-Random": "1" if picked else "",
        }
        return Response(content=call.answer_sdp, media_type="application/sdp", headers=headers)

    @app.get("/api/budget")
    def get_budget(response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return budget.snapshot()

    async def answer_from_bank(session: Session, turn: str, turn_id: str, question: str,
                               timing: dict[str, Any]) -> tuple[list[dict], str] | None:
        """Phase 1: the approved answer for this question, spoken with TTS in the persona's voice.
        None means "ask the Realtime model": no bank, a miss, the budget, or any problem."""
        patient_id = bank_patient_id(session.case.id, session.persona.id)
        hit = None
        if engine is not None and engine.has_bank(patient_id):
            t0 = time.perf_counter()
            hit = await asyncio.to_thread(engine.answer, session.id, patient_id, question, list(session.history))
            timing["engine_ms"] = round((time.perf_counter() - t0) * 1000)
            if hit is None:
                session.log.write("engine_miss", item_id=turn_id, question=question)
        if hit is not None:
            return await speak_reply(session, turn, turn_id, question, hit.reply_text, "vector_db", hit.entry_id, hit.confidence, timing)
        if s.fallback == "text":
            return await text_fallback(session, turn, turn_id, question, timing)
        return None

    async def text_fallback(session: Session, turn: str, turn_id: str, question: str,
                            timing: dict[str, Any]) -> tuple[list[dict], str] | None:
        """Phase 5 (FALLBACK=text): a small text model answers in the persona, TTS speaks it. None: use the Realtime model."""
        model = s.fallback_model
        if model not in text_llm.RATES:
            log.warning("FALLBACK_MODEL %r has no price in text_llm.RATES; using the Realtime model", model)
            return None
        charge = turn + ":fallback"
        if budget.reserve_charge(charge, text_llm.reservation_micros(model)) != "accepted":
            return None
        controller = session.controller
        # built after the controller saw the question, so the patient may tell exactly what is unlocked
        instructions = build_instructions(session.case, session.persona, session.mode, controller.unlocked if controller else None)
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=15, transport=app.state.http_transport) as client:
                async with asyncio.timeout(16):
                    text, usage = await text_llm.generate(client, s.openai_base_url, s.budget_api_key, model, instructions,
                                                          question, session.history)
            micros = text_llm.charge_micros(model, usage)
        except (httpx.HTTPError, OSError, TimeoutError, ValueError, text_llm.FallbackError) as e:
            if isinstance(e, text_llm.FallbackError) and "returned 4" in str(e):
                budget.settle(charge, 0)  # refused: nothing was spent; any other failure keeps the hold
            log.warning("Text fallback for turn %s failed: %s: %s", turn, type(e).__name__, str(e)[:300])
            session.log.write("turn_error", item_id=turn_id, step="fallback", error=f"{type(e).__name__}: {str(e)[:300]}")
            return None
<<<<<<< HEAD
        timing["fallback_ms"] = round((time.perf_counter() - t0) * 1000)
        budget.settle(charge, micros, {"type": "fallback", "model": model, **usage})
        session.log.write("reply_usage", response_id=f"fallback_{turn_id[:8]}", usage=usage, usd=micros / MICROS, source="server")
        return await speak_reply(session, turn, turn_id, question, text, "llm_fallback", None, None, timing)

    async def speak_reply(session: Session, turn: str, turn_id: str, question: str, text: str, source: str,
                          entry_id: str | None, confidence: float | None,
                          timing: dict[str, Any]) -> tuple[list[dict], str] | None:
        """Speak `text` with TTS in the persona's voice and shape it like a Realtime reply (events + WAV)."""
=======
        # The controller decides what she may say; the bank only words it (answer_engine.bank_verdict).
        tag = fact_tags.get(session.case.id, {}).get(hit.entry_id)
        verdict = bank_verdict(tag, session.controller)
        if verdict == "skip":
            session.log.write("engine_skip", item_id=turn_id, question=question, entry_id=hit.entry_id,
                              fact=tag.fact if tag else None, tier=tag.tier if tag else None)
            return None
>>>>>>> 9945a1fcc9b2dfe526e466434830f60964efec67
        charge = turn + ":tts"
        if budget.reserve_charge(charge, pricing.tts_reservation(s.tts_model)) != "accepted":
            return None  # the Realtime reply was reserved with the turn
        t1 = time.perf_counter()
        spoken_text = bank_spoken_text(hit.reply_text)
        try:
            async with httpx.AsyncClient(timeout=20, transport=app.state.http_transport) as client:
                async with asyncio.timeout(22):
<<<<<<< HEAD
                    audio, seconds = await speak(client, s, text, s.voice or session.persona.voice,
=======
                    audio, seconds = await speak(client, s, spoken_text, s.voice or session.persona.voice,
>>>>>>> 9945a1fcc9b2dfe526e466434830f60964efec67
                                                 speaking_instructions(session.persona))
        except (httpx.HTTPError, OSError, TimeoutError, ValueError) as e:
            # A send may have reached OpenAI even if its result was lost: keep the hold, unless it was refused.
            if isinstance(e, httpx.HTTPStatusError) and 400 <= e.response.status_code < 500:
                budget.settle(charge, 0)
            log.warning("Speech for turn %s failed: %s: %s", turn, type(e).__name__, str(e)[:300])
            session.log.write("turn_error", item_id=turn_id, step="speech", error=f"{type(e).__name__}: {str(e)[:300]}")
            return None
        micros = pricing.tts_micros(s.tts_model, seconds)
<<<<<<< HEAD
        budget.settle(charge, micros, {"type": "tts", "model": s.tts_model, "tts_seconds": float(seconds), "chars": len(text)})
=======
        budget.settle(charge, micros, {"type": "tts", "model": s.tts_model, "tts_seconds": float(seconds), "chars": len(spoken_text)})
>>>>>>> 9945a1fcc9b2dfe526e466434830f60964efec67
        timing["tts_ms"] = round((time.perf_counter() - t1) * 1000)
        rid, iid = f"resp_bank_{turn_id[:8]}", f"item_bank_{turn_id[:8]}"
        events = [
            {"type": "response.created", "response": {"id": rid, "status": "in_progress"}},
            {"type": "response.output_item.added", "response_id": rid, "item": {"type": "message", "role": "assistant", "id": iid}},
<<<<<<< HEAD
            {"type": "response.output_audio_transcript.done", "response_id": rid, "item_id": iid, "transcript": text},
=======
            {"type": "response.output_audio_transcript.done", "response_id": rid, "item_id": iid, "transcript": spoken_text},
>>>>>>> 9945a1fcc9b2dfe526e466434830f60964efec67
            {"type": "response.done", "response": {"id": rid, "status": "completed"}, "usd": micros / MICROS,
             "source": source, "matched_entry_id": entry_id,
             "timing": {"engine_ms": timing.get("engine_ms"), "fallback_ms": timing.get("fallback_ms"), "tts_ms": timing["tts_ms"], "audio_ms": round(float(seconds) * 1000)}},
        ]
        timing.update(source=source, matched_entry_id=entry_id, confidence=confidence, audio_ms=round(float(seconds) * 1000))
        session.log.write("reply_usage", response_id=rid, usage={"type": "tts", "seconds": float(seconds)}, usd=micros / MICROS, source="server")
<<<<<<< HEAD
        session.log.write("utterance", who="patient", item_id=iid, response_id=rid, text=text, pipeline="turn",
                          source=source, entry_id=entry_id)
        session.history.append((question, text))
=======
        session.log.write("utterance", who="patient", item_id=iid, response_id=rid, text=spoken_text, pipeline="turn",
                          source="vector_db", entry_id=hit.entry_id)
        if verdict == "credit" and tag and session.controller:
            session.controller.credit(tag.fact, f"bank answer '{hit.entry_id}'", turn_id, question)
        session.history.append((question, spoken_text))
>>>>>>> 9945a1fcc9b2dfe526e466434830f60964efec67
        session.history = session.history[-8:]
        if session.controller:
            for event in events:
                session.controller.handle(event)
        return events, audio

    @app.post("/api/session/{session_id}/turn/{turn_id}")
    async def submit_turn(session_id: str, turn_id: str, request: Request) -> dict:
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "unknown session")
        if session.call_id:
            raise HTTPException(409, "this interview is a live call; questions go over WebRTC")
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
        t_received = time.perf_counter()
        timing: dict[str, Any] = {"question_ms": round(float(seconds) * 1000)}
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
            timing["stt_ms"] = round((time.perf_counter() - t_received) * 1000)
            stt_micros, usage = transcription_charge(transcription, seconds)
            budget.settle(turn + ":stt", stt_micros, usage)
            session.log.write("transcription_usage", item_id=turn_id, usage=usage, usd=stt_micros / MICROS, source="server")
            question = transcription["text"].strip()
            ignored = bool(controller and is_noise(question))
            # the conversation, kept by the server too (the browser's turn records can be lost with a closed tab)
            session.log.write("utterance", who="student", item_id=turn_id, text=question, noise=ignored or not question,
                              pipeline="turn")
            transcript_event = {"type": "conversation.item.input_audio_transcription.completed",
                                "item_id": turn_id, "transcript": question, "ignored": ignored,
                                "usage": usage, "usd": stt_micros / MICROS, "timing": {"stt_ms": timing["stt_ms"]}}
            events.append(transcript_event)
            t_search = time.perf_counter()  # "find the answer": which facts the question unlocks
            if controller:
                controller.handle({"type": "input_audio_buffer.committed", "item_id": turn_id})
                controller.handle(transcript_event)
            banked = await answer_from_bank(session, turn, turn_id, question, timing) if question and not ignored and not session.ended else None
            if banked:
                events.extend(banked[0])
                audio = banked[1]
            elif question and not ignored and not session.ended:
                instructions = build_instructions(session.case, session.persona, session.mode,
                                                  controller.unlocked if controller else None)
                timing["search_ms"] = round((time.perf_counter() - t_search) * 1000, 2)
                reply_started = True
                reply_events, audio = await patient_reply(s, instructions, s.voice or session.persona.voice,
                                                          question, session.history)
                events.extend(reply_events)
                response = reply_events[-1]["response"]
                usage = response["usage"]
                reply_timing = reply_events[-1].setdefault("timing", {})
                if reply_timing.get("first_audio_ms") is not None:
                    reply_timing["generate_ms"] = reply_timing["first_audio_ms"] - reply_timing["connect_ms"]
                    reply_timing["tts_ms"] = reply_timing["reply_ms"] - reply_timing["first_audio_ms"]
                timing.update(reply_timing)
                micros = pricing.reply_micros(s.realtime_model, usage)
                budget.settle(turn + ":reply", micros, usage)
                reply_events[-1]["usd"] = micros / MICROS
                session.log.write("reply_usage", response_id=response["id"], usage=usage, usd=micros / MICROS, source="server")
                answer = next((e["transcript"] for e in reversed(reply_events)
                               if e["type"] == "response.output_audio_transcript.done"), "")
                session.log.write("utterance", who="patient", item_id=next((e["item_id"] for e in reply_events if e.get("item_id")), ""),
                                  response_id=response["id"], text=answer, pipeline="turn")
                session.history.append((question, answer))
                session.history = session.history[-8:]
                if controller:
                    for event in reply_events:
                        controller.handle(event)
        except (httpx.HTTPError, OSError, TimeoutError, WebSocketException, ValueError, KeyError, TypeError, ArithmeticError) as e:
            # A send may have reached OpenAI even if its result was lost. Keep that reservation.
            if isinstance(e, httpx.HTTPStatusError) and 400 <= e.response.status_code < 500:
                budget.settle(turn + ":stt", 0)
            log.warning("Paid turn %s failed: %s: %s", turn, type(e).__name__, str(e)[:500])
            session.log.write("turn_error", item_id=turn_id, step="reply" if reply_started else "transcription",
                              error=f"{type(e).__name__}: {str(e)[:500]}")
            error = "The patient reply could not be completed." if reply_started else "The question could not be transcribed."
            if not events:
                events.append({"type": "conversation.item.input_audio_transcription.failed", "item_id": turn_id})
        finally:
            if not reply_started:
                budget.settle(turn + ":reply", 0)
            session.turn_active = False
            timing["server_ms"] = round((time.perf_counter() - t_received) * 1000)
            # The realtime model writes the answer and speaks it in one step, so the split is by
            # the first audio chunk: until then it connects and generates; afterwards it speaks (TTS).
            log.info("Turn %s: STT %s ms | search %s ms | generate %s ms | TTS %s ms | total %s ms",
                     turn, timing.get("stt_ms"), timing.get("search_ms"), timing.get("generate_ms"),
                     timing.get("tts_ms"), timing["server_ms"])
            session.log.write("server_timing", item_id=turn_id, pipeline="turn", **timing)
        snapshot = budget.snapshot()
        if snapshot["cutoff"]:
            for active_session in sessions.all():
                active_session.stop()
        return {"events": events, "audio": audio, "budget": snapshot, "error": error}

    @app.post("/api/session/{session_id}/events")
    async def relay_events(session_id: str, request: Request) -> dict[str, Any]:
        """Live pipeline, relay transport: the browser forwards Realtime events; we answer with client events."""
        session = sessions.get(session_id)
        if session is None or session.controller is None or not session.call_id:
            raise HTTPException(404, "unknown session, or not a live call in controller mode")
        if s.controller_transport != "relay":
            raise HTTPException(409, "this server uses the sideband; the browser must not relay")
        try:
            body = json.loads(await _read_limited(request, MAX_RELAY_BYTES))
            events = body["events"]
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, 'expected {"events": [...]}')
        if not isinstance(events, list) or len(events) > MAX_RELAY_EVENTS:
            raise HTTPException(400, f"events must be a list of at most {MAX_RELAY_EVENTS}")
        out: list[dict[str, Any]] = []
        for e in events:
            if isinstance(e, dict) and isinstance(e.get("type"), str):
                out += session.controller.handle(e)
        return {"client_events": out}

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

    # --- feedback (docs/feedback.md) -------------------------------------------------------

    async def _feedback_input(session_id: str, request: Request) -> tuple[SessionLog, list[dict[str, Any]], Any, Any, list[str]]:
        """Session log, its records, case, persona and the student's guesses."""
        slog = existing_log(s.log_dir, session_id)
        if slog is None:
            raise HTTPException(404, "unknown session")
        raw = await _read_limited(request, MAX_FEEDBACK_BYTES)
        try:
            body = json.loads(raw) if raw.strip() else {}
        except ValueError:
            raise HTTPException(400, 'expected {"diagnosis": ["...", "...", "..."]}')
        if not isinstance(body, dict):
            raise HTTPException(400, 'expected {"diagnosis": ["...", "...", "..."]}')
        guesses = clean_guesses(body.get("diagnosis", []))
        records = read_records(slog.path)
        start = next((r for r in records if r.get("kind") == "session_started"), None)
        if start is None:
            raise HTTPException(404, "the session log has no session_started record")
        try:
            the_case = load_case(s.cases_dir, str(start.get("case", "")))
            the_persona = the_case.persona(start.get("persona"))
        except KeyError as e:
            raise HTTPException(404, str(e.args[0]))
        except ValueError as e:
            raise HTTPException(422, f"case file is invalid: {str(e)[:1500]}")
        return slog, records, the_case, the_persona, guesses

    @app.post("/api/session/{session_id}/feedback")
    async def feedback(session_id: str, request: Request) -> dict[str, Any]:
        slog, records, the_case, the_persona, guesses = await _feedback_input(session_id, request)
        report = build_feedback(the_case, the_persona, records, guesses)
        slog.write(
            "feedback",
            guesses=guesses,
            score=report["score"],
            facts_found=[f["id"] for f in report["facts"] if f["found"] and not f["volunteered"]],
            facts_source=report["facts_source"],
        )
        report["llm_available"] = s.feedback_llm and bool(s.budget_api_key) and coach_limit is not None
        return report

    @app.post("/api/session/{session_id}/feedback/llm")
    async def feedback_llm(session_id: str, request: Request) -> dict[str, Any]:
        if not s.feedback_llm:
            return {"enabled": False, "reason": "The AI coach is switched off on this server (FEEDBACK_LLM=0)."}
        if not s.budget_api_key:
            return {"enabled": False, "reason": "No OpenAI key on the server."}
        if coach_limit is None:
            return {"enabled": False, "reason": "The configured AI coach model has no verified budget limit."}
        if s.require_access_code and not s.access_code:
            raise HTTPException(503, "The server needs ACCESS_CODE before the AI coach can run")
        # it spends the key, so the public server asks for the same code as /api/session
        if s.access_code and not secrets.compare_digest(request.headers.get("x-access-code", ""), s.access_code):
            raise HTTPException(401, "access code required")
        slog, records, the_case, the_persona, guesses = await _feedback_input(session_id, request)
        cached = next(
            (r for r in reversed(records) if r.get("kind") == "feedback_llm" and r.get("guesses") == guesses and isinstance(r.get("result"), dict)),
            None,
        )
        if cached is not None:
            return {"enabled": True, "cached": True, "model": cached.get("model", ""), **cached["result"]}
        digest = hashlib.sha256(json.dumps(guesses).encode()).hexdigest()
        charge = f"{session_id}:coach:{digest}"
        admission = budget.reserve_charge(charge, coach_limit)
        if admission == "cutoff":
            return {"enabled": False, "reason": "The budget cannot cover an AI coach request."}
        if admission == "duplicate":
            raise HTTPException(409, "An AI coach request for these diagnoses already used a budget reservation")
        try:
            async with httpx.AsyncClient(timeout=60, transport=app.state.http_transport) as client:
                result, usage = await coach(client, s, the_case, the_persona, records, guesses)
        except LlmError as e:
            raise HTTPException(502, "AI coach failed to return feedback") from e
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Could not reach OpenAI: {type(e).__name__}")
        if usage is not None:
            try:
                coach_micros = coach_charge(s.feedback_model, usage)
                budget.settle(charge, coach_micros, usage)
                slog.write("coach_usage", model=s.feedback_model, usage=usage, usd=coach_micros / MICROS)
            except (KeyError, TypeError, ValueError):
                log.warning("Invalid AI coach usage for %s; keeping the budget reservation", session_id)
        if budget.snapshot()["cutoff"]:
            for active_session in sessions.all():
                active_session.stop()
        slog.write("feedback_llm", model=s.feedback_model, guesses=guesses, result=result)
        return {"enabled": True, "cached": False, "model": s.feedback_model, **result}

    return app


app = create_app()
