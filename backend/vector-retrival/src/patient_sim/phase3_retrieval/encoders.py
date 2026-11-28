from fastembed import SparseTextEmbedding, TextEmbedding
from qdrant_client import models as m

from patient_sim.config import ROOT
from patient_sim.phase2_nlu import normalize


class Encoders:
    """Loads dense + BM25 models once and warms them (no lazy loading on the request path)."""

    def __init__(self, dense_model: str = "BAAI/bge-small-en-v1.5", sparse_model: str = "Qdrant/bm25",
                 cache_dir: str | None = None):
        cache_dir = cache_dir or str(ROOT / "models/fastembed")
        self.dense = TextEmbedding(dense_model, cache_dir=cache_dir)
        self.sparse = SparseTextEmbedding(sparse_model, cache_dir=cache_dir)
        self.encode_query("warm up the chest pain model")

    @staticmethod
    def _sv(e) -> m.SparseVector:
        return m.SparseVector(indices=e.indices.tolist(), values=e.values.tolist())

    def encode_query(self, text: str) -> tuple[list[float], m.SparseVector]:
        d = next(iter(self.dense.embed([text])))
        s = next(iter(self.sparse.query_embed(normalize(text))))
        return d.tolist(), self._sv(s)

    def encode_docs(self, texts: list[str]) -> list[tuple[list[float], m.SparseVector]]:
        dense = list(self.dense.embed(texts))
        sparse = list(self.sparse.embed([normalize(t) for t in texts]))
        return [(d.tolist(), self._sv(s)) for d, s in zip(dense, sparse)]
