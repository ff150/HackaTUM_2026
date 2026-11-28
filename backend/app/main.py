"""FastAPI app. Run from backend/:  uvicorn app.main:app --reload --port 8000

Routes (all under /api, proxied by Vite in dev and nginx in production):
  GET  /api/health                 key present? which model and mode?
  GET  /api/config                 cases + personas for the picker, modes, prices
  POST /api/session                SDP offer in, SDP answer out (headers: X-Session-Id, X-Call-Id, ...)
  POST /api/session/{id}/events    relay transport only: Realtime events in, client events out
  POST /api/session/{id}/end       browser hung up
  POST /api/log                    browser records (turns, latency, usage) -> logs/<id>.jsonl
  POST /api/session/{id}/feedback      {"diagnosis": [up to 3, most likely first]} -> rule-based report
  POST /api/session/{id}/feedback/llm  same body -> LLM coach panel (or {"enabled": false})

Run a single worker: live sessions (controller state, sideband) are kept in this process.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from . import pricing
from .cases import load_case, scan_cases
from .config import MODES, Settings
from .controller import NOISE_PHRASES, NOISE_WORDS, ControllerSession
from .feedback import build_feedback, clean_guesses, read_records
from .feedback_llm import LlmError, coach
from .logs import SessionLog, existing_log, new_session_id
from .prompt import build_instructions
from .realtime import RealtimeError, create_call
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
MAX_SDP_BYTES = 64 * 1024
MAX_RELAY_BYTES = 64 * 1024
MAX_RELAY_EVENTS = 20
MAX_FEEDBACK_BYTES = 4 * 1024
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


def create_app(settings: Settings | None = None, http_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    s = settings or Settings.from_env()
    sessions = SessionStore()
    max_age_s = (s.max_session_minutes + 10) * 60  # the browser hangs up at max_session_minutes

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
            expose_headers=["X-Session-Id", "X-Call-Id", "X-Mode", "X-Transcribe-Model", "X-Transport"],
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "has_key": bool(s.openai_api_key),
            "model": s.realtime_model,
            "mode": s.disclosure_mode,
            "transport": s.controller_transport,
            "delivery": s.unlock_delivery,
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
            "has_key": bool(s.openai_api_key),  # only whether one is set, never the key
            "access_code_required": bool(s.access_code),
            "transport": s.controller_transport,
            "watchdog_ms": s.watchdog_ms,
            # the controller's noise rule, so the browser's watchdog skips the same turns
            "noise": {"words": sorted(NOISE_WORDS), "phrases": sorted(NOISE_PHRASES)},
            "vad_silence_ms": s.vad_silence_ms,
            "max_session_minutes": s.max_session_minutes,
            "idle_stop_minutes": s.idle_stop_minutes,
            "feedback_llm": s.feedback_llm and bool(s.openai_api_key),
            "pricing": {
                "realtime_model": s.realtime_model,
                "realtime": pricing.REALTIME.get(s.realtime_model),
                "transcribe": pricing.TRANSCRIBE,
            },
        }

    @app.post("/api/session")
    async def create_session(request: Request, case: str | None = None, persona: str | None = None, mode: str | None = None) -> Response:
        if s.require_access_code and not s.access_code:
            # public server: never let anyone on the internet spend the key
            raise HTTPException(503, "this server needs ACCESS_CODE in /etc/avelios/secrets.env before sessions can start")
        if s.access_code and not secrets.compare_digest(request.headers.get("x-access-code", ""), s.access_code):
            raise HTTPException(401, "access code required")
        if not s.openai_api_key:
            raise HTTPException(503, "OPENAI_API_KEY is not set in backend/.env")
        # application/sdp is not a "simple" content type, so another website can't make a
        # visitor's browser open calls on our key without a CORS preflight (which we refuse).
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/sdp":
            raise HTTPException(415, "expected Content-Type: application/sdp")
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
        body = await _read_limited(request, MAX_SDP_BYTES)
        sdp_offer = body.decode("utf-8", errors="replace")
        if not sdp_offer.startswith("v="):
            raise HTTPException(400, "expected an SDP offer in the request body")

        sessions.sweep(max_age_s)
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
        transport = s.controller_transport if mode == "controller" else ""
        slog.write(
            "session_started",
            case=the_case.id,
            persona=the_persona.id,
            mode=mode,
            transport=transport,
            delivery=s.unlock_delivery if mode == "controller" else "",
            model=s.realtime_model,
            transcribe_model=call.transcribe_model,
            transcribe_language=call.transcribe_language,
            call_id=call.call_id,
            turn_detection=call.config["audio"]["input"]["turn_detection"],
            voice=call.config["audio"]["output"]["voice"],
            instructions=instructions,
        )
        if mode == "controller":
            session.controller = ControllerSession(
                the_case, the_persona, delivery=s.unlock_delivery, log=lambda kind, **f: slog.write(kind, **f)
            )
            if transport == "sideband":
                if call.call_id:
                    session.sideband_task = asyncio.create_task(run_sideband(session, s))
                    session.sideband_task.add_done_callback(_report_task_error)
                else:
                    session.info["sideband"] = "failed"
                    slog.write("sideband", state="no_call_id")
        sessions.add(session)
        headers = {
            "X-Session-Id": sid,
            "X-Call-Id": call.call_id or "",
            "X-Mode": mode,
            "X-Transcribe-Model": call.transcribe_model,
            "X-Transport": transport,
        }
        return Response(content=call.answer_sdp, media_type="application/sdp", headers=headers)

    @app.post("/api/session/{session_id}/events")
    async def relay_events(session_id: str, request: Request) -> dict[str, Any]:
        """Relay transport: the browser forwards Realtime events; we answer with client events."""
        session = sessions.get(session_id)
        if session is None or session.controller is None:
            raise HTTPException(404, "unknown session, or not in controller mode")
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
        report["llm_available"] = s.feedback_llm and bool(s.openai_api_key)
        return report

    @app.post("/api/session/{session_id}/feedback/llm")
    async def feedback_llm(session_id: str, request: Request) -> dict[str, Any]:
        if not s.feedback_llm:
            return {"enabled": False, "reason": "The AI coach is switched off on this server (FEEDBACK_LLM=0)."}
        if not s.openai_api_key:
            return {"enabled": False, "reason": "No OpenAI key on the server."}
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
        try:
            async with httpx.AsyncClient(timeout=60, transport=app.state.http_transport) as client:
                result = await coach(client, s, the_case, the_persona, records, guesses)
        except LlmError as e:
            log.error("feedback coach failed: %s", e)
            raise HTTPException(502, f"AI coach failed: {_redact(str(e))[:1000]}")
        except httpx.HTTPError as e:
            raise HTTPException(502, f"Could not reach OpenAI: {type(e).__name__}")
        slog.write("feedback_llm", model=s.feedback_model, guesses=guesses, result=result)
        return {"enabled": True, "cached": False, "model": s.feedback_model, **result}

    return app


app = create_app()
