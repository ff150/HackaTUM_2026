import hashlib
import json
import uuid
from pathlib import Path

from qdrant_client import QdrantClient, models as m

from patient_sim.contracts import CaseFile, QuerySlots
from patient_sim.phase2_nlu import VOCAB_PATH, analyze, normalize
from patient_sim.phase3_retrieval.encoders import Encoders

COLLECTION = "patient_qa"
INDEXED_KEYS = ["patient_id", "symptom", "anatomy", "drug", "condition", "laterality", "temporal", "character", "intents"]


def vocab_version() -> str:
    rewrites = (Path(__file__).parents[1] / "phase2_nlu" / "rewrites.py").read_bytes()
    return hashlib.sha256(VOCAB_PATH.read_bytes() + rewrites).hexdigest()[:12]


def ensure_collection(client: QdrantClient) -> None:
    if client.collection_exists(COLLECTION):
        return
    client.create_collection(
        COLLECTION,
        vectors_config={"dense": m.VectorParams(size=384, distance=m.Distance.COSINE)},
        sparse_vectors_config={"bm25": m.SparseVectorParams(modifier=m.Modifier.IDF)},
    )
    for key in INDEXED_KEYS:
        client.create_payload_index(COLLECTION, key, m.PayloadSchemaType.KEYWORD)


def load_case_file(path: Path) -> CaseFile:
    """Parse and validate a case file; raises ValueError listing every problem (empty fields, duplicate ids, colliding phrasings)."""
    case = CaseFile.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
    seen: dict[str, str] = {}
    problems = []
    for e in case.entries:
        for q in [e.canonical_question, *e.alt_questions]:
            key = normalize(q)
            if key in seen and seen[key] != e.entry_id:
                problems.append(f"phrasing {q!r} of {e.entry_id!r} normalizes the same as a phrasing of {seen[key]!r}: they would be indistinguishable")
            seen.setdefault(key, e.entry_id)
    if problems:
        raise ValueError(f"{path}: " + "; ".join(problems))
    return case


def ingest(client: QdrantClient, enc: Encoders, patient_id: str, entries: list[dict]) -> None:
    """Replace the patient's bank: delete their existing points, then insert one point per phrasing
    (canonical + alt_questions), all sharing the entry's answer. Re-running is idempotent and removed entries disappear.

    Slots are derived from each phrasing with the same analyzer used on queries; the phase 4 gate compares the
    query with the phrasing that matched, so every variant must pass the safety checks on its own text.
    """
    ensure_collection(client)
    rows = [(e, i, text) for e in entries for i, text in enumerate([e["canonical_question"], *e.get("alt_questions", [])])]
    vecs = enc.encode_docs([text for _, _, text in rows])
    points = []
    for (e, i, text), (dense, sparse) in zip(rows, vecs):
        slots = analyze(text).model_dump(exclude={"strict_filter", "multi_intent"})
        payload = {"entry_id": e["entry_id"], "pre_generated_answer": e["pre_generated_answer"], "canonical_question": text,
                   **slots, "patient_id": patient_id, "vocab_version": vocab_version()}
        pid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{patient_id}/{e['entry_id']}/{i}"))
        points.append(m.PointStruct(id=pid, vector={"dense": dense, "bm25": sparse}, payload=payload))
    # delete only after encoding succeeded, so a model failure cannot leave the patient with an empty bank
    client.delete(COLLECTION, points_selector=m.FilterSelector(filter=m.Filter(must=[
        m.FieldCondition(key="patient_id", match=m.MatchValue(value=patient_id))])))
    client.upsert(COLLECTION, points)


def store_generated(client: QdrantClient, enc: Encoders, patient_id: str, point_id: str,
                    question: str, answer: str) -> None:
    """Keep generated entries outside the authored bank so ingest cannot replace them."""
    ensure_collection(client)
    (dense, sparse), = enc.encode_docs([question])
    client.upsert(COLLECTION, [m.PointStruct(
        id=point_id,
        vector={"dense": dense, "bm25": sparse},
        payload={"patient_id": f"generated/{patient_id}", "entry_id": point_id,
                 "canonical_question": question, "pre_generated_answer": answer},
    )], wait=True)


def slots_from_payload(p: dict) -> QuerySlots:
    return QuerySlots(**{k: p[k] for k in QuerySlots.model_fields if k in p})
