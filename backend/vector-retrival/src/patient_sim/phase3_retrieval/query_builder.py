from qdrant_client import QdrantClient, models as m

from patient_sim.contracts import Candidate, QuerySlots
from patient_sim.phase2_nlu import normalize
from patient_sim.phase3_retrieval.encoders import Encoders
from patient_sim.phase3_retrieval.qdrant_store import COLLECTION, slots_from_payload


def build_filter(patient_id: str, slots: QuerySlots) -> m.Filter:
    must = [m.FieldCondition(key="patient_id", match=m.MatchValue(value=patient_id))]
    if slots.strict_filter:
        # generic "pain" is excluded: it must not filter out specific entries such as chest_pain
        for key in ("symptom", "drug", "condition"):
            vals = [v for v in getattr(slots, key) if v != "pain"]
            if vals:
                must.append(m.FieldCondition(key=key, match=m.MatchAny(any=vals)))
    return m.Filter(must=must)


def search(client: QdrantClient, enc: Encoders, patient_id: str, question: str,
           slots: QuerySlots, k: int = 5) -> list[Candidate]:
    """One query_points call: dense + BM25 prefetch fused with server-side RRF. Scores are never thresholded."""
    dense, sparse = enc.encode_query(question)
    flt = build_filter(patient_id, slots)
    res = client.query_points(
        COLLECTION,
        prefetch=[m.Prefetch(query=dense, using="dense", limit=k * 8, filter=flt),
                  m.Prefetch(query=sparse, using="bm25", limit=k * 8, filter=flt)],
        query=m.FusionQuery(fusion=m.Fusion.RRF), query_filter=flt, limit=k * 6, with_payload=True,
    )
    return [Candidate(entry_id=p.payload["entry_id"], canonical_question=p.payload["canonical_question"],
                      pre_generated_answer=p.payload["pre_generated_answer"], hybrid_score=p.score,
                      slots=slots_from_payload(p.payload)) for p in res.points]


def _overlap(a: str, b: str) -> float:
    wa, wb = set(normalize(a).split()), set(normalize(b).split())
    return len(wa & wb) / len(wa | wb) if wa | wb else 0.0


def best_per_entry(cands: list[Candidate], question: str) -> list[Candidate]:
    """Several phrasings per entry: keep the one whose normalized wording is closest to the question (ties: best
    retrieval rank), so the gate compares against the phrasing the student most nearly used. Call AFTER the safety checks."""
    best: dict[str, tuple[float, Candidate]] = {}
    for c in cands:
        o = _overlap(question, c.canonical_question)
        if c.entry_id not in best or o > best[c.entry_id][0]:
            best[c.entry_id] = (o, c)
    return [c for _, c in best.values()]
