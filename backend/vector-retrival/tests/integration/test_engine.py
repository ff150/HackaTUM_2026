import os
import json
import time
from pathlib import Path

import pytest
from pydantic import ValidationError
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import FallbackRequest, FallbackResponse, MatchRequest, Turn
from patient_sim.engine import Engine
from patient_sim.phase3_retrieval.qdrant_store import COLLECTION, ingest, load_case_file
from patient_sim.phase6_output.miss_logger import JsonlMissLogger
from patient_sim.startup import build_pipeline

ROOT = Path(__file__).parents[2]
PID = "case_chest_pain_04"
HIST = [Turn(role="student", text="What brings you in today?"), Turn(role="patient", text="I've had a sharp pain in my chest.")]


class Recorder:
    """Fallback double: records requests, replies with a fixed text (or misbehaves on demand)."""

    def __init__(self, behaviour=None):
        self.requests: list[FallbackRequest] = []
        self.behaviour = behaviour or (lambda n: FallbackResponse(reply_text="LLM says hello."))

    def generate_patient_fallback(self, request: FallbackRequest) -> FallbackResponse:
        self.requests.append(request)
        return self.behaviour(len(self.requests))


class ListLogger:
    def __init__(self, boom=False):
        self.rows, self.boom = [], boom

    def log(self, patient_id, resolved_question, reply_text):
        if self.boom:
            raise RuntimeError("disk full")
        self.rows.append((patient_id, resolved_question, reply_text))


@pytest.fixture(scope="module")
def pipe():
    return build_pipeline(Settings(), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")


def req(q, hist=()):
    return MatchRequest(session_id="s1", patient_id=PID, current_question=q, previous_conversation=list(hist))


def engine(pipe, fb=None, lg=None, **settings):
    return Engine(pipe, fb or Recorder(), lg, Settings(**settings))


def test_hit_output_contract(pipe):
    fb, lg = Recorder(), ListLogger()
    out = engine(pipe, fb, lg).answer(req("When did the chest pain start?", HIST))
    assert out.source == "vector_db" and out.matched_entry_id == "qa_onset" and 0.6 <= out.confidence <= 1
    assert out.reply_text == "It started about two hours ago while I was mowing the lawn."
    assert out.updated_conversation == [*HIST, Turn(role="student", text="When did the chest pain start?"),
                                        Turn(role="patient", text=out.reply_text)]
    assert fb.requests == [] and lg.rows == []  # a hit never calls the LLM and is never queued for review


def test_miss_goes_to_fallback_with_original_and_resolved_question(pipe):
    fb, lg = Recorder(), ListLogger()
    out = engine(pipe, fb, lg).answer(req("Is it burning?", HIST))  # resolves to chest pain, but the bank has no such entry
    assert out.source == "llm_fallback" and out.matched_entry_id is None and out.confidence is None
    assert out.reply_text == "LLM says hello."
    [fr] = fb.requests
    assert fr.patient_id == PID and fr.current_question == "Is it burning?"
    assert fr.resolved_question == "Is the chest pain burning?" and fr.recent_history == HIST
    # updated_conversation carries the ORIGINAL student question, not the resolved one
    assert out.updated_conversation[-2] == Turn(role="student", text="Is it burning?")
    assert lg.rows == [(PID, "Is the chest pain burning?", "LLM says hello.")]


def test_recent_history_is_capped(pipe):
    long = [Turn(role="student" if i % 2 == 0 else "patient", text=f"turn {i}") for i in range(20)]
    fb = Recorder()
    engine(pipe, fb).answer(req("Do you have a headache?", long))
    assert fb.requests[0].recent_history == long[-6:]


def test_fallback_error_degrades_to_neutral_reply_and_is_not_logged(pipe):
    def boom(n):
        raise ConnectionError("llm down")
    lg = ListLogger()
    out = engine(pipe, Recorder(boom), lg, fallback_retries=1).answer(req("Do you have a headache?"))
    assert out.source == "llm_fallback" and out.reply_text == Settings().fallback_error_reply
    assert lg.rows == []


def test_fallback_timeout(pipe):
    def slow(n):
        time.sleep(0.5)
        return FallbackResponse(reply_text="too late")
    fb = Recorder(slow)
    t0 = time.perf_counter()
    out = engine(pipe, fb, None, fallback_timeout_s=0.05, fallback_retries=1).answer(req("Do you have a headache?"))
    assert out.reply_text == Settings().fallback_error_reply and len(fb.requests) == 2
    assert time.perf_counter() - t0 < 0.4


def test_retry_then_success_logs_once(pipe):
    def flaky(n):
        if n == 1:
            raise TimeoutError
        return FallbackResponse(reply_text="second try")
    lg = ListLogger()
    out = engine(pipe, Recorder(flaky), lg, fallback_retries=1).answer(req("Do you have a headache?"))
    assert out.reply_text == "second try" and len(lg.rows) == 1


def test_empty_fallback_reply_is_a_failure(pipe):
    out = engine(pipe, Recorder(lambda n: FallbackResponse(reply_text="  ")), None, fallback_retries=0).answer(req("Do you have a headache?"))
    assert out.reply_text == Settings().fallback_error_reply


def test_miss_logger_failure_never_breaks_the_response(pipe):
    out = engine(pipe, Recorder(), ListLogger(boom=True)).answer(req("Do you have a headache?"))
    assert out.reply_text == "LLM says hello."


def test_jsonl_miss_log_format(pipe, tmp_path):
    lg = JsonlMissLogger(str(tmp_path / "sub" / "misses.jsonl"))
    engine(pipe, Recorder(), lg).answer(req("Do you have a headache?"))
    lg.flush()
    [row] = [json.loads(line) for line in (tmp_path / "sub" / "misses.jsonl").read_text(encoding="utf-8").splitlines()]
    assert set(row) == {"ts", "patient_id", "resolved_question", "reply_text"}
    assert row["patient_id"] == PID and row["resolved_question"] == "Do you have a headache?"


def test_unknown_patient_is_a_clean_miss(pipe):
    out = engine(pipe).answer(MatchRequest(session_id="s", patient_id="nobody", current_question="Do you smoke?"))
    assert out.source == "llm_fallback"


def test_boundary_validation():
    for bad in ({"session_id": "s", "patient_id": "p", "current_question": "   "},
                {"session_id": "", "patient_id": "p", "current_question": "hi"},
                {"session_id": "s", "patient_id": "p", "current_question": "hi",
                 "previous_conversation": [{"role": "doctor", "text": "x"}]}):
        with pytest.raises(ValidationError):
            MatchRequest.model_validate(bad)


def test_ingest_replaces_the_patient_bank(tmp_path):
    from patient_sim.phase3_retrieval.encoders import Encoders
    enc, client = Encoders(), QdrantClient(":memory:")  # needs an empty collection, so never the shared server
    a = {"entry_id": "a", "canonical_question": "Do you smoke?", "pre_generated_answer": "yes"}
    b = {"entry_id": "b", "canonical_question": "Do you drink alcohol?", "pre_generated_answer": "some"}
    ingest(client, enc, "p1", [a, b])
    ingest(client, enc, "p2", [a])
    ingest(client, enc, "p1", [a])  # b removed from p1's file
    ingest(client, enc, "p1", [a])  # idempotent
    assert client.count(COLLECTION).count == 2  # p1: a, p2: a. No stale b, p2 untouched.


def test_case_file_validation(tmp_path):
    def write(entries):
        f = tmp_path / "c.json"
        f.write_text(json.dumps({"patient_id": "p", "entries": entries}), encoding="utf-8")
        return f
    ok = {"entry_id": "a", "canonical_question": "Do you smoke?", "pre_generated_answer": "yes"}
    assert load_case_file(write([ok])).entries[0].entry_id == "a"
    with pytest.raises(ValidationError):  # duplicate ids
        load_case_file(write([ok, {**ok, "canonical_question": "Do you drink?"}]))
    with pytest.raises(ValidationError):  # empty answer
        load_case_file(write([{**ok, "pre_generated_answer": ""}]))
    with pytest.raises(ValueError, match="indistinguishable"):  # two entries with the same phrasing
        load_case_file(write([ok, {**ok, "entry_id": "b", "canonical_question": "do you smoke"}]))


def test_multi_turn_session_through_the_engine(pipe):
    """The real usage loop: each turn's updated_conversation becomes the next turn's previous_conversation."""
    fb, lg = Recorder(), ListLogger()
    eng = engine(pipe, fb, lg)
    conv: list[Turn] = []
    script = [  # (what the student says, expected source, expected entry)
        ("What brings you in today?", "vector_db", "qa_chief"),
        ("When did it start?", "vector_db", "qa_onset"),                       # "it" -> chest pain, from turn 1
        ("Does it feel worse when you take a deep breath?", "vector_db", "qa_breath_pain"),  # CLAUDE.md's own example
        ("Is it burning?", "llm_fallback", None),                              # not in the bank
    ]
    for n, (q, source, entry) in enumerate(script, 1):
        before = list(conv)
        out = eng.answer(MatchRequest(session_id="loop", patient_id=PID, current_question=q, previous_conversation=before))
        assert (out.source, out.matched_entry_id) == (source, entry), (q, out.source, out.matched_entry_id)
        assert len(out.updated_conversation) == len(before) + 2                 # exactly one student + one patient turn
        assert out.updated_conversation[:len(before)] == before                  # history is never rewritten
        assert out.updated_conversation[-2] == Turn(role="student", text=q)      # original wording, not the resolved question
        assert out.updated_conversation[-1] == Turn(role="patient", text=out.reply_text)
        conv = out.updated_conversation
    [fr] = fb.requests                                                           # only the last turn missed
    assert fr.current_question == "Is it burning?" and fr.resolved_question == "Is the chest pain burning?"
    assert fr.recent_history == conv[:-2]                                        # the conversation before the current question
    assert lg.rows == [(PID, "Is the chest pain burning?", "LLM says hello.")]
