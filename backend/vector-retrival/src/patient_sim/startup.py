from pathlib import Path

import structlog
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.phase3_retrieval.encoders import Encoders
from patient_sim.phase3_retrieval.qdrant_store import COLLECTION, ingest, load_case_file
from patient_sim.phase4_gate.calibration import Calibrator
from patient_sim.phase4_gate.cross_encoder import CrossEncoder
from patient_sim.phase1_context import ContextResolver
from patient_sim.pipeline import Pipeline

log = structlog.get_logger()


def build_pipeline(settings: Settings | None = None, client: QdrantClient | None = None,
                   cases_dir: Path | None = None, **kw) -> Pipeline:
    """Load + warm every model once. With cases_dir, ingest the case bank (used for in-memory runs/tests)."""
    s = settings or Settings()
    client = client or (QdrantClient(path=s.qdrant_path) if s.qdrant_path else QdrantClient(url=s.qdrant_url))
    enc = Encoders(cache_dir=s.model_cache_dir)
    gate = CrossEncoder(s.cross_encoder_dir) if Path(s.cross_encoder_dir).exists() else None
    if gate is None:  # fail loudly: without the gate every question is a miss (never a guess)
        log.error("gate_model_missing", path=s.cross_encoder_dir, hint="run scripts/fetch_models.py; all requests will miss")
    if cases_dir:
        for f in sorted(Path(cases_dir).glob("*.json")):
            case = load_case_file(f)
            ingest(client, enc, case.patient_id, [e.model_dump() for e in case.entries])
    elif not client.collection_exists(COLLECTION):
        log.error("collection_missing", collection=COLLECTION, hint="run scripts/ingest_cases.py; all requests will miss")
    kw.setdefault("resolver", ContextResolver())
    return Pipeline(s, client, enc, gate, Calibrator.load(s.calibrator_path), **kw)
