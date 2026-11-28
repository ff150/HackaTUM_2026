"""Matching regression gate on the edge-case sets (see scripts/match_review.py).

Hard rule: ZERO bad hits (wrong entry or false hit). The correct-match floors are a ratchet: raise them when
matching improves, never lower them to make a failing run pass.
"""
import os
import importlib.util
from collections import Counter
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest
from patient_sim.startup import build_pipeline

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("match_review", ROOT / "scripts/match_review.py")
mr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mr)

# (file, minimum correct matches among the clear cases at the default gate)
SETS = [("match_edge_cases.json", 30), ("match_heldout_cases.json", 12)]


@pytest.fixture(scope="module")
def pipe():
    return build_pipeline(Settings(gate_threshold=0.0), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")


@pytest.mark.parametrize("name,floor", SETS)
def test_no_bad_hits_and_floor(pipe, name, floor):
    thr = Settings().gate_threshold
    spec_, _ = mr.load(ROOT / "data/eval" / name)
    outcomes = Counter()
    for i, c in enumerate(spec_["cases"]):
        if c.get("strict") is False:
            continue
        res = pipe.match(MatchRequest(session_id=f"t{i}", patient_id=spec_["patient_id"], current_question=c["query"]))
        outcomes[mr.judge(c, res, thr, {})[0]] += 1
    assert outcomes["wrong_entry"] + outcomes["false_hit"] == 0, dict(outcomes)
    assert outcomes["ok"] >= floor, dict(outcomes)
