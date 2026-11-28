"""Runs the retrieval path against a real Qdrant server (payload indexes, filters).

  Any Qdrant server works: Docker, or the plain binary (see docs/ENGINE_HANDOFF.md "Bare server")
  PSIM_TEST_QDRANT_URL=http://localhost:6333 uv run pytest tests/integration/test_qdrant_server.py
"""
import json
import os
from pathlib import Path

import pytest
from qdrant_client import QdrantClient, models as m

from patient_sim.phase2_nlu import analyze
from patient_sim.phase3_retrieval.encoders import Encoders
from patient_sim.phase3_retrieval.qdrant_store import COLLECTION, ingest
from patient_sim.phase3_retrieval.query_builder import search

URL = os.environ.get("PSIM_TEST_QDRANT_URL")
pytestmark = pytest.mark.skipif(not URL, reason="set PSIM_TEST_QDRANT_URL to run against a Qdrant server")
CASE = json.loads((Path(__file__).parents[2] / "data/cases/case_chest_pain_04.json").read_text(encoding="utf-8"))


def test_server_ingest_filter_and_isolation():
    client, enc = QdrantClient(url=URL), Encoders()
    pid = "pytest_tmp_patient"  # never drop the shared collection: it may hold real banks
    ingest(client, enc, pid, CASE["entries"])
    try:
        q = "Does the chest pain spread to your left arm?"
        assert search(client, enc, pid, q, analyze(q))[0].entry_id == "qa_rad_left"
        assert search(client, enc, "someone_else", q, analyze(q)) == []
    finally:
        client.delete(COLLECTION, points_selector=m.FilterSelector(filter=m.Filter(must=[
            m.FieldCondition(key="patient_id", match=m.MatchValue(value=pid))])))
