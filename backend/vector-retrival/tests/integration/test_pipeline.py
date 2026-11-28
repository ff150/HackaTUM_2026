import os
import importlib.util
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest, Turn
from patient_sim.startup import build_pipeline

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("eval_script", ROOT / "scripts/eval.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)

PID = "case_chest_pain_04"


@pytest.fixture(scope="module")
def pipe():
    return build_pipeline(Settings(), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")


def ask(pipe, q, hist=()):
    return pipe.match(MatchRequest(session_id="t", patient_id=PID, current_question=q, previous_conversation=list(hist)))


def test_eval_precision_is_perfect(pipe):
    rep = ev.report(ev.run(pipe))
    assert rep["wrong"] == [], rep["wrong"]
    assert rep["hit_rate"] >= 0.5  # regression floor; raise as the gate improves


def test_coreference_end_to_end(pipe):
    hist = [Turn(role="student", text="What brings you in today?"), Turn(role="patient", text="I've had a sharp pain in my chest.")]
    r = ask(pipe, "When did it start?", hist)
    assert r.hit and r.entry_id == "qa_onset" and r.resolved_question == "When did the chest pain start?"


def test_unresolvable_pronoun_is_miss(pipe):
    r = ask(pipe, "When did it start?")
    assert not r.hit and r.route_reason == "needs_clarification"


def test_no_gate_means_miss(pipe):
    pipe.gate, saved = None, pipe.gate
    try:
        r = ask(pipe, "When did the chest pain start?")
    finally:
        pipe.gate = saved
    assert not r.hit and r.route_reason == "gate_unavailable"


def test_error_degrades_to_miss(pipe):
    pipe.index, saved = object(), pipe.index  # request path searches the in-memory index (mem_index.py)
    try:
        r = ask(pipe, "Do you smoke?")
    finally:
        pipe.index = saved
    assert not r.hit and r.route_reason == "error"
