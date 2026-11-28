"""In-process mirror of the Qdrant collection for the request path.

Qdrant's embedded mode scans every point in Python for each filtered branch (~10 ms per branch at ~1k points), so
the bank is read once at startup and searched with numpy instead. Semantics mirror the Qdrant query in
query_builder.search: per-branch filter, dense cosine top-8k, BM25 (global IDF) top-8k, RRF with k=2, limit 6k.
Qdrant stays the source of truth; a bank ingested after startup needs a new index (build_pipeline order handles it).
"""
import math
from collections import defaultdict

import numpy as np
from qdrant_client import QdrantClient

from patient_sim.contracts import Candidate, QuerySlots
from patient_sim.phase3_retrieval.encoders import Encoders
from patient_sim.phase3_retrieval.qdrant_store import COLLECTION, slots_from_payload

_RRF_K = 2  # qdrant's default ranking constant


class MemIndex:
    def __init__(self, client: QdrantClient):
        pts, off = [], None
        while True:
            batch, off = client.scroll(COLLECTION, limit=512, offset=off, with_payload=True, with_vectors=True)
            pts += batch
            if off is None:
                break
        self.payloads = [p.payload for p in pts]
        dense = np.array([p.vector["dense"] for p in pts], dtype=np.float32).reshape(len(pts), -1)
        self.dense = dense / np.maximum(np.linalg.norm(dense, axis=1, keepdims=True), 1e-12)  # cosine
        self.n = len(pts)
        post: dict[int, list[tuple[int, float]]] = defaultdict(list)
        for i, p in enumerate(pts):
            sv = p.vector["bm25"]
            for t, v in zip(sv.indices, sv.values):
                post[t].append((i, v))
        self.post = {t: (np.array([i for i, _ in x]), np.array([v for _, v in x], dtype=np.float32)) for t, x in post.items()}
        tmp: dict[tuple[str, str], list[int]] = defaultdict(list)
        for i, pl in enumerate(self.payloads):
            for key in ("patient_id", "symptom", "drug", "condition"):
                for v in ([pl.get(key)] if key == "patient_id" else pl.get(key) or []):
                    tmp[(key, v)].append(i)
        self.by = {k: np.array(v) for k, v in tmp.items()}

    def _mask(self, patient_id: str, slots: QuerySlots) -> np.ndarray:
        mask = np.zeros(self.n, bool)
        mask[self.by.get(("patient_id", patient_id), [])] = True
        if slots.strict_filter:  # same rule as build_filter: generic "pain" never filters
            for key in ("symptom", "drug", "condition"):
                vals = [v for v in getattr(slots, key) if v != "pain"]
                if vals:
                    ok = np.zeros(self.n, bool)
                    for v in vals:
                        ok[self.by.get((key, v), [])] = True
                    mask &= ok
        return mask

    def search(self, enc: Encoders, patient_id: str, question: str, slots: QuerySlots, k: int = 5) -> list[Candidate]:
        dense_q, sparse_q = enc.encode_query(question)
        mask = self._mask(patient_id, slots)
        ids = np.flatnonzero(mask)
        if not len(ids):
            return []
        ds = self.dense[ids] @ (np.array(dense_q, dtype=np.float32) / max(np.linalg.norm(dense_q), 1e-12))
        sp = np.zeros(self.n, np.float32)
        hit = np.zeros(self.n, bool)
        for t, qv in zip(sparse_q.indices, sparse_q.values):
            if t in self.post:
                docs, vals = self.post[t]
                sp[docs] += qv * math.log((self.n - len(docs) + 0.5) / (len(docs) + 0.5) + 1) * vals
                hit[docs] = True
        ss = sp[ids]
        branches = [ids[np.argsort(-ds, kind="stable")[:k * 8]]]
        sel = hit[ids]  # qdrant sparse search only returns points sharing a term
        branches.append(ids[sel][np.argsort(-ss[sel], kind="stable")[:k * 8]])
        fused: dict[int, float] = {}
        for br in branches:
            for r, i in enumerate(br):
                fused[int(i)] = fused.get(int(i), 0.0) + 1 / (r + 1 + _RRF_K - 1)
        top = sorted(fused.items(), key=lambda x: -x[1])[:k * 6]
        return [Candidate(entry_id=(p := self.payloads[i])["entry_id"], canonical_question=p["canonical_question"],
                          pre_generated_answer=p["pre_generated_answer"], hybrid_score=s, slots=slots_from_payload(p))
                for i, s in top]
