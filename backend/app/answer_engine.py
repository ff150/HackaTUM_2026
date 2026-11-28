"""Adapter between the interview backend and the cache-first answer engine (backend/vector-retrival).

The engine matches a transcribed question against a bank of educator-approved answers
(data/cases/<case>_<persona>.json there). On a hit the server speaks that answer with TTS; on a miss
(or any problem) the caller falls back to the Realtime model, exactly as before. Nothing here
writes a patient answer: replies come from the bank or from the Realtime fallback.

Kept behind a small Protocol so tests inject a fake and the heavy dependencies (qdrant, fastembed,
onnxruntime, a 315 MB gate model) are only imported when ANSWER_ENGINE=1.
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .config import BACKEND_DIR, Settings

log = logging.getLogger("vip")

ENGINE_DIR = BACKEND_DIR / "vector-retrival"
if str(ENGINE_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR / "src"))
from patient_sim.phase5_fallback import text_llm  # noqa: E402  (httpx only: no engine packages needed)


@dataclass(frozen=True)
class EngineAnswer:
    reply_text: str
    entry_id: str
    confidence: float | None
    timings: dict[str, float]


class AnswerEngine(Protocol):
    def has_bank(self, patient_id: str) -> bool: ...

    def answer(self, session_id: str, patient_id: str, question: str,
               history: list[tuple[str, str]]) -> EngineAnswer | None:
        """The approved answer, or None when the engine is not confident (a miss). Never raises."""


def bank_patient_id(case_id: str, persona_id: str) -> str:
    """One bank per persona: a hit is spoken as written, so the wording must already be the persona's."""
    return f"{case_id}_{persona_id}"


def conversation(history: list[tuple[str, str]]) -> list[dict[str, str]]:
    """session.history (question, answer) pairs -> the engine's previous_conversation, oldest first."""
    turns: list[dict[str, str]] = []
    for question, answer in history:
        turns.append({"role": "student", "text": question})
        if answer:
            turns.append({"role": "patient", "text": answer})
    return turns


def bank_ids(cases_dir: Path) -> set[str]:
    ids: set[str] = set()
    for f in sorted(cases_dir.glob("*.json")):
        try:
            ids.add(json.loads(f.read_text(encoding="utf-8"))["patient_id"])
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("answer engine: unreadable case bank %s", f.name)
    return ids


class PatientSimEngine:
    """The real engine: patient_sim's Pipeline (phases 1-4). Its LLM fallback is not used here."""

    def __init__(self, pipeline, match_request, banks: set[str]):
        self._pipeline = pipeline
        self._match_request = match_request
        self._banks = banks

    @classmethod
    def load(cls, s: Settings) -> "PatientSimEngine":
        src = str(ENGINE_DIR / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from patient_sim.config import Settings as PsimSettings  # heavy imports: only when enabled
        from patient_sim.contracts import MatchRequest
        from patient_sim.startup import build_pipeline

        qdrant = s.engine_qdrant_path or str(ENGINE_DIR / ".qdrant_data")
        pipeline = build_pipeline(PsimSettings(qdrant_path=qdrant))  # loads and warms every model once
        return cls(pipeline, MatchRequest, bank_ids(ENGINE_DIR / "data" / "cases"))

    def has_bank(self, patient_id: str) -> bool:
        return patient_id in self._banks

    def answer(self, session_id: str, patient_id: str, question: str,
               history: list[tuple[str, str]]) -> EngineAnswer | None:
        try:
            request = self._match_request.model_validate({
                "session_id": session_id, "patient_id": patient_id, "current_question": question,
                "previous_conversation": conversation(history),
            })
            result = self._pipeline.match(request)
        except Exception:  # any trouble is a miss: never a guess
            log.exception("answer engine failed; falling back to the Realtime model")
            return None
        if not result.hit or not result.reply_text:
            log.info("answer engine miss (%s): %r", result.route_reason, question)
            return None
        return EngineAnswer(result.reply_text, result.entry_id or "", result.confidence, dict(result.timings))


def build_engine(s: Settings) -> AnswerEngine | None:
    """None when the engine is off or cannot start: the interview then runs on the Realtime model alone."""
    if not s.answer_engine:
        return None
    try:
        engine = PatientSimEngine.load(s)
    except Exception:
        log.exception("ANSWER_ENGINE=1, but the engine could not start; every question goes to the Realtime model")
        return None
    log.info("answer engine ready")
    return engine


def speaking_instructions(persona) -> str:
    """Steers the TTS voice so a spoken bank answer sounds like the same person as the Realtime replies."""
    return (f"You are {persona.name}, a {persona.age}-year-old {persona.sex} patient at a GP appointment, "
            f"answering the doctor's question. {persona.speaking_style} Speak naturally and briefly, "
            "like a real patient in conversation, never like an assistant.")
