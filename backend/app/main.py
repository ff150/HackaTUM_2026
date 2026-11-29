"""FastAPI app. Run from backend/:  uvicorn app.main:app --reload --port 8000

Routes (all under /api, proxied by Vite in dev and nginx in production):
  GET  /api/health                 key present? which model and mode?
  GET  /api/config                 cases + personas for the picker, modes, prices
  GET  /api/budget                 Shared spend and cutoff status
  POST /api/session                Start an interview. Two voice pipelines (VOICE_PIPELINE, ALLOWED_PIPELINES),
                                   kept apart: they share only the case, the persona and the controller.
                                     live: SDP offer in (application/sdp), SDP answer out; one WebRTC call with the
                                       Realtime model (headers X-Session-Id, X-Call-Id, ...), cost booked by the sideband
                                     turn: JSON in, no billable call yet; each question goes to /turn (turn_pipeline.py)
  POST /api/session/{id}/turn/{turn_id}   turn: WAV question in; STT, then the bank or a text model, then TTS: transcript and reply out
  POST /api/session/{id}/events    live + relay transport only: Realtime events in, client events out
  POST /api/session/{id}/nonverbal optional camera: gaze and head movement during one patient answer
  POST /api/session/{id}/end       browser hung up
  POST /api/log                    browser records (turns, latency, usage) -> logs/<id>.jsonl
  POST /api/session/{id}/feedback      {"diagnosis": [up to 3, most likely first]} -> rule-based report
  POST /api/session/{id}/feedback/llm  same body -> LLM coach panel (or {"enabled": false})

Run a single worker: live interviews (controller state, sideband) are kept in this process.
Budget state persists in SQLite.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import hashlib
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

from . import pricing
from .answer_engine import AnswerEngine, build_engine, load_fact_tags
from .budget import Budget, MICROS
from .cases import load_case, persona_options, persona_with_traits, scan_cases
from .config import MODES, Settings
from .controller import NOISE_PHRASES, NOISE_WORDS, ControllerSession, is_noise
from .feedback import build_feedback, clean_guesses, read_records
from .feedback_llm import LlmError, coach, coach_charge, coach_reservation
from .live_budget import make_accountant
from .logs import SessionLog, existing_log, new_session_id
from .mood import MoodEngine, Nonverbal
from .paid_voice import MAX_STT_RESERVATION, MAX_WAV_BYTES, TRANSCRIBE_MODEL, wav_seconds
from .prompt import build_instructions
from .realtime import RealtimeError, create_call, hangup_call
from .sessions import Session, SessionStore
from .sideband import run_sideband
from .turn_pipeline import TurnPipeline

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
MAX_NONVERBAL_BYTES = 1024
MAX_ANSWER_SECONDS = 600.0
NONVERBAL_SHAPE = 'expected {"seconds": s, "looking": 0-1, "turned_away_s": s, "nods": n, "leaning": 0-1}'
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


def _nonverbal_report(body: Any) -> Nonverbal:
    """Check the camera's report on one answer; raise ValueError when a number is missing or out of range."""
    seconds = float(body["seconds"])
    looking, leaning, turned = float(body["looking"]), float(body["leaning"]), float(body["turned_away_s"])
    nods = body["nods"]
    if not (0 <= seconds <= MAX_ANSWER_SECONDS and 0 <= looking <= 1 and 0 <= leaning <= 1 and 0 <= turned <= seconds):
        raise ValueError("out of range")
    if not isinstance(nods, int) or isinstance(nods, bool) or not 0 <= nods <= 100:
        raise ValueError("nods must be a small whole number")
    return Nonverbal(seconds, looking, turned, nods, leaning)


def _face_start(case: Any, persona: Any) -> dict[str, Any]:
    """Return the persona's starting mood and how it shows it, for the face on the setup screen."""
    engine = MoodEngine(case, persona)
    styles = engine.snapshot()["styles"]
    return {"mood_start": {"anxiety": engine.baseline.anxiety, "irritation": engine.baseline.irritation}, "styles": styles}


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
    turns = TurnPipeline(s, budget, engine, fact_tags, http_transport)  # the turn voice pipeline, apart from the live one
    background_turns: set[asyncio.Task] = set()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        warmup = None
        if s.tts_warmup and s.tts_cache and "turn" in s.allowed_pipelines and engine is not None and s.budget_api_key:
            async def warm() -> None:  # in the background: the server answers while the clips are made
                try:
                    case = await asyncio.to_thread(load_case, s.cases_dir, "cough_and_fever")
                    done = await turns.warm_up([case])
                    log.info("tts warm-up finished: %s", done)
                except Exception:
                    log.exception("tts warm-up failed")
            warmup = asyncio.create_task(warm())
        yield
        if warmup and not warmup.done():
            warmup.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await warmup
        # Server shutting down (or --reload): close the sidebands and let them log it.
        tasks = [t for t in (x.sideband_task for x in sessions.all()) if t and not t.done()]
        for session in sessions.all():
            session.stop()
        if tasks:
            await asyncio.wait(tasks, timeout=2)
        await turns.aclose()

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
        valid = [c for c in valid if not s.shown_cases or c.id in s.shown_cases]
        cases = []
        for c in valid:
            cases.append({
                "id": c.id,
                "title": c.title,
                # attribution (CC BY / OGL require it): names, links and licences only, never case facts
                "sources": [{"name": src.name, "url": src.url, "licence": src.licence} for src in c.sources],
                "personas": [
                    {"id": p.id, "name": p.name, "age": p.age, "sex": p.sex, "style": p.style, "voice": s.voice or p.voice,
                     # the editable traits, for the personality editor (no case facts in these)
                     "hexaco": p.hexaco, "humour": p.humour, "cefr": p.cefr,
                     "speaking_style": p.speaking_style, "opening_line": p.opening_line,
                     # how the face looks before the call: the persona's own mood, shown its own way (mood.py)
                     **_face_start(c, p)}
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
        valid = [c for c in scan_cases(s.cases_dir)[0] if not s.shown_cases or c.id in s.shown_cases]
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
        if pipeline == "live" and s.realtime_model not in pricing.REALTIME:
            raise HTTPException(503, "The configured voice model has no verified budget limit")
        if pipeline == "turn":
            if TRANSCRIBE_MODEL not in s.transcribe_models:
                raise HTTPException(503, "TRANSCRIBE_MODELS must include gpt-transcribe for budgeted audio uploads")
            if (problem := turns.ready()) is not None:
                raise HTTPException(503, problem)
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
        session.info["custom_wording"] = bool(set(override) - {"voice"})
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
            model=s.fallback_model,  # the turn pipeline never calls the Realtime model
            tts_model=s.tts_model,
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
        # Controller mode starts at the persona's baseline mood; later changes arrive as private notes.
        mood_section = MoodEngine(the_case, the_persona).mood_section() if mode == "controller" else ""
        instructions = build_instructions(the_case, the_persona, mode, mood_section=mood_section)
        try:
            async with httpx.AsyncClient(timeout=20, transport=app.state.http_transport) as client:
                call = await create_call(client, s, the_case, the_persona, mode, instructions, sdp_offer)
        except RealtimeError as e:
            log.error("realtime call failed: %s", e)
            if e.status >= 500 or "<html" in e.body[:500].lower():  # OpenAI's own outage page: no use showing it
                raise HTTPException(502, f"OpenAI's voice service didn't answer ({e.status}), even on a second try. That's on "
                                         "OpenAI's side: try again in a moment, or switch to the turn-by-turn voice.")
            raise HTTPException(502, f"OpenAI rejected the session ({e.status}): {_redact(e.body[:1000])}")
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Could not reach OpenAI ({type(e).__name__}), even on a second try: try again in a "
                                     "moment, or switch to the turn-by-turn voice.")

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

    @app.post("/api/session/{session_id}/warm", status_code=204)
    async def warm_turn(session_id: str) -> None:
        """Turn pipeline: the browser heard the student start talking; open the connection to OpenAI now."""
        if sessions.get(session_id) is None:
            raise HTTPException(404, "unknown session")
        await turns.warm()

    @app.post("/api/session/{session_id}/turn/{turn_id}")
    async def submit_turn(session_id: str, turn_id: str, request: Request) -> dict:
        """Turn pipeline (turn_pipeline.py): STT, then the bank or the text model, then TTS."""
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
            # How much of her last reply the browser had played when the student cut in (0: not cut off).
            heard_ms = min(max(int(request.headers.get("x-heard-ms", "0")), 0), 600_000)
        except ValueError:
            heard_ms = 0
        try:
            seconds = wav_seconds(body)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        if session.ended:
            raise HTTPException(409, "This interview has ended")
        if session.turn_active:
            raise HTTPException(409, "This interview is already processing a question")
        turn = turns.reserve(session, turn_id, seconds)

        def finish(result: dict[str, Any]) -> dict[str, Any]:
            snapshot = budget.snapshot()
            if snapshot["cutoff"]:
                for active_session in sessions.all():
                    active_session.stop()
            return {**result, "budget": snapshot}

        if "application/x-ndjson" not in request.headers.get("accept", ""):
            return finish(await turns.run(session, turn_id, turn, body, seconds, heard_ms=heard_ms))

        # Streaming: one JSON per line, {"events": [...]} as soon as they exist, {"a": base64 PCM}
        # while the patient is being spoken, then {"done": <the usual reply, without the events already sent>}.
        queue: asyncio.Queue[dict | None] = asyncio.Queue()

        async def on_audio(pcm: bytes) -> None:
            queue.put_nowait({"a": base64.b64encode(pcm).decode("ascii")})

        def on_events(events: list[dict]) -> None:
            queue.put_nowait({"events": events})

        async def work() -> None:
            try:
                queue.put_nowait({"done": finish(await turns.run(session, turn_id, turn, body, seconds, on_audio, on_events, heard_ms))})
            finally:
                queue.put_nowait(None)

        session.turn_active = True  # now, not when the task first runs: a second POST must not slip into the gap
        # Its own task, so a closed tab cannot cancel the turn between a paid call and its settling.
        task = asyncio.create_task(work())
        background_turns.add(task)
        task.add_done_callback(background_turns.discard)

        async def lines() -> AsyncIterator[bytes]:
            while (item := await queue.get()) is not None:
                yield json.dumps(item).encode() + b"\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})  # no: nginx must not hold the stream back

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

    @app.get("/api/session/{session_id}/mood")
    def get_mood(session_id: str, response: Response) -> dict[str, Any]:
        """Patient mood for the optional mood view (off by default: in an exam the student only hears it)."""
        response.headers["Cache-Control"] = "no-store"
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "unknown session")
        if session.controller is None:
            return {"available": False}  # baseline mode has no controller, so no mood
        return {"available": True, **session.controller.mood.snapshot()}

    @app.post("/api/session/{session_id}/nonverbal")
    async def nonverbal(session_id: str, request: Request) -> dict[str, Any]:
        """Optional camera: what the browser saw during one patient answer (gaze and head movement, no video)."""
        session = sessions.get(session_id)
        if session is None:
            raise HTTPException(404, "unknown session")
        try:
            seen = _nonverbal_report(json.loads(await _read_limited(request, MAX_NONVERBAL_BYTES)))
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, NONVERBAL_SHAPE)
        if session.controller is None:
            return {"available": False}  # baseline mode has no mood to move
        mattered = session.controller.mood.observe(seen)
        session.log.write("nonverbal", turn=session.controller.turn, mattered=mattered, **dataclasses.asdict(seen))
        return {"available": True}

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
