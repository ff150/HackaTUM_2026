import os
import json
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from patient_sim.phase2_nlu import analyze
from patient_sim.phase3_retrieval.encoders import Encoders
from patient_sim.phase3_retrieval.qdrant_store import ingest
from patient_sim.phase3_retrieval.query_builder import search

CASE = json.loads((Path(__file__).parents[2] / "data/cases/case_chest_pain_04.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def store():
    enc, client = Encoders(), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:")
    ingest(client, enc, CASE["patient_id"], CASE["entries"])
    return enc, client


def test_ingest_and_search(store):
    enc, client = store
    q = "When did the chest pain begin?"
    cands = search(client, enc, CASE["patient_id"], q, analyze(q))
    assert cands[0].entry_id == "qa_onset"
    assert cands[0].slots.temporal == "onset"


def test_patient_isolation(store):
    enc, client = store
    assert search(client, enc, "other_patient", "Do you smoke?", analyze("Do you smoke?")) == []
