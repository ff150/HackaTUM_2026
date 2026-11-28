"""The whole engine: question in -> patient reply out (CLAUDE.md §2).

Phases 1-4 live in Pipeline. This adds Phase 5 (external LLM fallback, with timeout/retry) and Phase 6
(output assembly + async miss queue). answer() never raises for a valid request: every failure degrades to the
LLM fallback, and if that is down too, to a neutral configured reply. It never invents a patient answer locally.
"""
import time
from concurrent.futures import ThreadPoolExecutor

import structlog

from patient_sim.config import Settings
from patient_sim.contracts import (EngineOutput, FallbackClient, FallbackRequest, MatchRequest, MissLogger, Turn)
from patient_sim.pipeline import Pipeline
from patient_sim.startup import build_pipeline

log = structlog.get_logger()


class Engine:
    def __init__(self, pipeline: Pipeline, fallback: FallbackClient, miss_logger: MissLogger | None = None,
                 settings: Settings | None = None):
        self.pipeline, self.fallback, self.miss_logger = pipeline, fallback, miss_logger
        self.s = settings or pipeline.s
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="fallback")  # a hung call must not block the rest

    @classmethod
    def from_settings(cls, fallback: FallbackClient, miss_logger: MissLogger | None = None,
                      settings: Settings | None = None, **kw) -> "Engine":
        """Load and warm every model once (call at process start, never per request)."""
        s = settings or Settings()
        return cls(build_pipeline(s, **kw), fallback, miss_logger, s)

    def answer(self, req: MatchRequest) -> EngineOutput:
        res = self.pipeline.match(req)
        if res.hit:
            reply, source, entry_id, confidence = res.reply_text, "vector_db", res.entry_id, res.confidence
        else:
            reply, source, entry_id, confidence = self._fallback(req, res.resolved_question), "llm_fallback", None, None
        student = Turn(role="student", text=req.current_question)  # the original question, not the resolved one
        return EngineOutput(reply_text=reply, source=source, matched_entry_id=entry_id, confidence=confidence,
                            updated_conversation=[*req.previous_conversation, student, Turn(role="patient", text=reply)])

    def _fallback(self, req: MatchRequest, resolved: str) -> str:
        freq = FallbackRequest(patient_id=req.patient_id, current_question=req.current_question, resolved_question=resolved,
                               recent_history=req.previous_conversation[-self.s.fallback_history_turns:])
        for attempt in range(1 + self.s.fallback_retries):
            t0 = time.perf_counter()
            try:
                text = self._pool.submit(self.fallback.generate_patient_fallback, freq).result(timeout=self.s.fallback_timeout_s).reply_text
                if not text.strip():
                    raise ValueError("empty reply_text")
            except Exception as e:  # timeout, transport error, bad payload: all handled the same way
                log.warning("fallback_failed", attempt=attempt, error=repr(e), ms=round((time.perf_counter() - t0) * 1000))
                continue
            self._log_miss(req.patient_id, resolved, text)
            return text
        return self.s.fallback_error_reply  # not logged: there is no generated answer to review

    def _log_miss(self, patient_id: str, resolved: str, reply: str) -> None:
        if self.miss_logger is None:
            return
        try:
            self.miss_logger.log(patient_id, resolved, reply)
        except Exception:  # logging must never block or fail the response
            log.exception("miss_log_failed")
