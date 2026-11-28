import time

import structlog
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest, MatchResult
from patient_sim.phase2_nlu import analyze, is_multi_intent
from patient_sim.phase3_retrieval.encoders import Encoders
from patient_sim.phase3_retrieval.mem_index import MemIndex
from patient_sim.phase3_retrieval.qdrant_store import COLLECTION
from patient_sim.phase3_retrieval.query_builder import best_per_entry
from patient_sim.phase4_gate.calibration import Calibrator
from patient_sim.phase4_gate.cross_encoder import CrossEncoder
from patient_sim.phase4_gate.safety_checks import filter_safe

log = structlog.get_logger()


class Pipeline:
    """Cache-first matcher (Phases 1-4). Any error or missing model degrades to a miss, never to a guess."""

    def __init__(self, settings: Settings, client: QdrantClient, enc: Encoders,
                 gate: CrossEncoder | None, calibrator: Calibrator | None = None, resolver=None):
        self.s, self.client, self.enc, self.gate = settings, client, enc, gate
        self.index = MemIndex(client) if client.collection_exists(COLLECTION) else None  # request-path search, see mem_index
        self.calibrate = calibrator or Calibrator()
        self.resolver = resolver  # Phase 1 hook: (MatchRequest) -> resolved question | None (needs clarification)

    def match(self, req: MatchRequest) -> MatchResult:
        t: dict[str, float] = {}
        trace: dict[str, object] = {}
        resolved = req.current_question

        def miss(reason: str, near=None, score=None) -> MatchResult:
            log.info("match", hit=False, reason=reason, timings=t)
            return MatchResult(hit=False, resolved_question=resolved, route_reason=reason, timings=t,
                               matched_question=near, best_score=score, trace=trace)

        def tick(name: str, t0: float) -> None:
            t[name] = round((time.perf_counter() - t0) * 1000, 2)

        try:
            if self.resolver:
                t0 = time.perf_counter()
                try:
                    r = self.resolver(req)
                except Exception:  # Phase 1 failure passes the unresolved question onward
                    log.exception("phase1_failed"); r = resolved
                tick("phase1", t0)
                if r is None:
                    return miss("needs_clarification")
                resolved = r
            t0 = time.perf_counter(); slots = analyze(resolved); tick("phase2", t0)
            if is_multi_intent(slots):
                return miss("multi_intent")
            t0 = time.perf_counter()
            cands = self.index.search(self.enc, req.patient_id, resolved, slots, self.s.top_k) if self.index else []; tick("phase3", t0)
            t0 = time.perf_counter()
            trace["retrieved"] = list(dict.fromkeys(c.entry_id for c in cands))
            safe = best_per_entry(filter_safe(slots, cands), resolved)[:self.s.max_scored]
            trace["safe"] = [c.entry_id for c in safe]
            if not safe:
                tick("phase4", t0); return miss("no_safe_candidates")
            if self.gate is None:
                return miss("gate_unavailable")
            scores = self.calibrate(self.gate.score(resolved, [c.canonical_question for c in safe])); tick("phase4", t0)
            trace["scores"] = {c.entry_id: round(s, 3) for c, s in zip(safe, scores)}
            best = max(range(len(safe)), key=scores.__getitem__)
            if scores[best] < self.s.gate_threshold:
                return miss("below_threshold", safe[best].canonical_question, scores[best])
            c = safe[best]
            log.info("match", hit=True, entry=c.entry_id, confidence=scores[best], timings=t)
            return MatchResult(hit=True, entry_id=c.entry_id, reply_text=c.pre_generated_answer,
                               confidence=scores[best], resolved_question=resolved, route_reason="cache_hit",
                               matched_question=c.canonical_question, best_score=scores[best], timings=t, trace=trace)
        except Exception:
            log.exception("pipeline_error")
            return miss("error")
