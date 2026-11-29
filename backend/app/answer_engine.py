"""Adapter between the interview backend and the cache-first answer engine (backend/vector-retrival).

The engine matches a transcribed question against a bank of educator-approved answers
(data/cases/<case>_<persona>.json there). On a hit the server speaks that answer with TTS; on a miss
(or any problem) the turn pipeline asks its text model instead. The engine can also store a
fallback answer after the turn pipeline checks it against the case.

Kept behind a small Protocol so tests inject a fake and the heavy dependencies (qdrant, fastembed,
onnxruntime, a 315 MB gate model) are only imported when ANSWER_ENGINE=1.

One authority for disclosure: the case file, through the controller, decides what the patient may say;
a bank only supplies the words. Each bank entry is tagged with the case fact it tells (vague line or
full answer, data/fact_maps/<case>.json) and every hit is checked against the controller (bank_verdict),
so she never holds back what the case allows, and the feedback scores exactly what she said.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Protocol

from .config import BACKEND_DIR, Settings

log = logging.getLogger("vip")

ENGINE_DIR = BACKEND_DIR / "vector-retrival"
if str(ENGINE_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR / "src"))
from patient_sim.phase5_fallback import text_llm  # noqa: E402  (httpx only: no engine packages needed)
FACT_MAP_DIR = ENGINE_DIR / "data" / "fact_maps"
TIERS = ("vague", "full")
_LEADING_HESITATIONS = re.compile(r"^(?:(?:hm+|um+|uh+|er+|well|let me (?:think|see))(?:,\s*dear)?[,.…]+\s*)+", re.IGNORECASE)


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

    def generated_answer(self, point_id: str) -> str | None: ...

    def remember_generated(self, patient_id: str, point_id: str, question: str, answer: str) -> bool: ...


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


def bank_texts(patient_id: str, cases_dir: Path | None = None) -> list[str]:
    """Every answer the bank can speak (as spoken: bank_spoken_text), once each, in file order."""
    texts: dict[str, None] = {}
    for f in sorted((cases_dir or ENGINE_DIR / "data" / "cases").glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if data["patient_id"] == patient_id:
                for entry in data["entries"]:
                    texts[bank_spoken_text(entry["pre_generated_answer"]).strip()] = None
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("answer engine: unreadable case bank %s", f.name)
    return [t for t in texts if t]


@dataclass(frozen=True)
class FactTag:
    """What a bank answer tells: one case fact, as its vague line or as (part of) the full answer."""
    fact: str
    tier: str  # "vague" | "full"


def load_fact_tags(folder: Path = FACT_MAP_DIR) -> dict[str, dict[str, FactTag | None]]:
    """case id -> bank entry id -> FactTag, or None for an answer that tells no case fact (name, a negative).
    A case without a readable map keeps the old behaviour: its hits are spoken unchecked."""
    maps: dict[str, dict[str, FactTag | None]] = {}
    for f in sorted(folder.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            tags = {eid: None if t is None else FactTag(t["fact"], t["tier"]) for eid, t in data["entries"].items()}
            if any(t is not None and t.tier not in TIERS for t in tags.values()):
                raise ValueError(f"tier must be one of {TIERS}")
            maps[data["case_id"]] = tags
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("answer engine: unreadable fact map %s (%s); its hits are spoken unchecked", f.name, e)
    return maps


def bank_verdict(tag: FactTag | None, controller) -> str:
    """'speak', 'credit' (speak it and count the fact as found) or 'skip' (the Realtime model answers).

    - a vague answer for a fact the controller has unlocked would hold back what she may say: skip
    - a vague opening story from a persona who volunteers facts would leave them out: skip
    - a full answer for a fact the controller hasn't unlocked: speak it and count it, so the feedback
      scores what she said (unless the fact needs an empathic remark first: skip)
    """
    if tag is None or controller is None:
        return "speak"
    try:
        fact = controller.case.fact(tag.fact)
    except KeyError:
        return "speak"
    unlocked = tag.fact in controller.unlocked
    if tag.tier == "vague":
        if unlocked:
            return "skip"
        if fact.category == "presenting_complaint" and controller.persona.volunteers:
            return "skip"
        return "speak"
    if unlocked:
        return "speak"
    if fact.needs_empathy and not controller.disclosure.empathy_shown:
        return "skip"
    return "credit"


class PatientSimEngine:
    """The real engine: patient_sim's Pipeline (phases 1-4). Its LLM fallback is not used here."""

    def __init__(self, pipeline, match_request, banks: set[str]):
        self._pipeline = pipeline
        self._match_request = match_request
        self._banks = banks
        self._store_lock = Lock()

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
        return cls(pipeline, MatchRequest, ingested(pipeline.client, bank_ids(ENGINE_DIR / "data" / "cases")))

    def has_bank(self, patient_id: str) -> bool:
        return patient_id in self._banks

    def generated_answer(self, point_id: str) -> str | None:
        from patient_sim.phase3_retrieval.qdrant_store import COLLECTION

        try:
            with self._store_lock:
                client = self._pipeline.client
                if not client.collection_exists(COLLECTION):
                    return None
                points = client.retrieve(COLLECTION, [point_id], with_payload=True)
            return (points[0].payload or {}).get("pre_generated_answer") if points else None
        except Exception:
            log.exception("answer engine: generated answer lookup failed")
            return None

    def remember_generated(self, patient_id: str, point_id: str, question: str, answer: str) -> bool:
        from patient_sim.phase3_retrieval.qdrant_store import store_generated

        try:
            with self._store_lock:
                store_generated(self._pipeline.client, self._pipeline.enc, patient_id, point_id, question, answer)
            return True
        except Exception:
            log.exception("answer engine: generated answer could not be saved")
            return False

    def answer(self, session_id: str, patient_id: str, question: str,
               history: list[tuple[str, str]]) -> EngineAnswer | None:
        try:
            request = self._match_request.model_validate({
                "session_id": session_id, "patient_id": patient_id, "current_question": question,
                "previous_conversation": conversation(history),
            })
            result = self._pipeline.match(request)
        except Exception:  # any trouble is a miss: never a guess
            log.exception("answer engine failed; falling back to the text model")
            return None
        if not result.hit or not result.reply_text:
            log.info("answer engine miss (%s): %r", result.route_reason, question)
            return None
        return EngineAnswer(result.reply_text, result.entry_id or "", result.confidence, dict(result.timings))


INGEST_HINT = "run scripts/ingest_cases.py --path .qdrant_data in backend/vector-retrival, with the server stopped"


def ingested(client, banks: set[str]) -> set[str]:
    """The banks that are really in the vector store. A bank file that was never ingested, or an ingest that
    stopped half way, would make every question a silent miss: say so at startup and don't ask the engine."""
    from qdrant_client import models
    from patient_sim.phase3_retrieval.qdrant_store import COLLECTION

    if not client.collection_exists(COLLECTION):
        log.error("answer engine: the vector store has no %r collection; %s", COLLECTION, INGEST_HINT)
        return set()
    ready = set()
    for bank in sorted(banks):
        only_this = models.Filter(must=[models.FieldCondition(key="patient_id", match=models.MatchValue(value=bank))])
        if client.count(COLLECTION, exact=True, count_filter=only_this).count:
            ready.add(bank)
    if banks - ready:
        log.error("answer engine: banks not ingested, so those patients answer from the Realtime model only: %s; %s",
                  ", ".join(sorted(banks - ready)), INGEST_HINT)
    return ready


def build_engine(s: Settings) -> AnswerEngine | None:
    """None when the engine is off or cannot start: the interview then runs on the Realtime model alone."""
    if not s.answer_engine:
        return None
    try:
        engine = PatientSimEngine.load(s)
    except Exception:
        log.exception("ANSWER_ENGINE=1, but the engine could not start; every question goes to the Realtime model")
        return None
    log.info("answer engine ready: %d bank(s) ingested (%s)", len(engine._banks), ", ".join(sorted(engine._banks)) or "none")
    return engine


def speaking_instructions(persona) -> str:
    """Steers the TTS voice so a spoken bank answer sounds like the same person as the Realtime replies."""
    return (f"You are {persona.name}, a {persona.age}-year-old {persona.sex} patient at a GP appointment, "
            f"answering the doctor's question. {persona.speaking_style} Speak naturally and briefly, "
            "like a real patient in conversation, never like an assistant.")


def bank_spoken_text(text: str) -> str:
    """A separate clip may have already supplied the hesitation while this answer was pending."""
    answer = _LEADING_HESITATIONS.sub("", text)
    if answer and answer != text:
        return answer[0].upper() + answer[1:]
    return text
