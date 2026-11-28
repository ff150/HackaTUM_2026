"""The real engine (Qdrant in memory, real embeddings, real gate model) against the shipped cough_and_fever banks.

Skipped unless the engine's packages and models are installed (requirements-engine.txt, scripts/fetch_models.py
in backend/vector-retrival). No OpenAI call: everything runs locally.
"""

import shutil
import sys

import pytest

from app import answer_engine
from app.answer_engine import PatientSimEngine, bank_patient_id

SRC = answer_engine.ENGINE_DIR / "src"
GATE = answer_engine.ENGINE_DIR / "models" / "quora-distilroberta-base" / "onnx" / "model.onnx"
CACHE = answer_engine.ENGINE_DIR / "models" / "fastembed"
pytest.importorskip("qdrant_client")
pytest.importorskip("fastembed")
pytest.importorskip("onnxruntime")
if not GATE.exists() or not CACHE.exists():
    pytest.skip("gate model or embedding cache missing (run scripts/fetch_models.py and the ingest once)", allow_module_level=True)

CASE = "cough_and_fever"
PERSONAS = ("stoic", "chatty", "brave_face")


@pytest.fixture(scope="module")
def engine(tmp_path_factory):
    sys.path.insert(0, str(SRC))
    from qdrant_client import QdrantClient
    from patient_sim.config import Settings
    from patient_sim.contracts import MatchRequest
    from patient_sim.startup import build_pipeline

    banks = tmp_path_factory.mktemp("banks")
    for persona in PERSONAS:
        name = f"{CASE}_{persona}.json"
        shutil.copy(answer_engine.ENGINE_DIR / "data" / "cases" / name, banks / name)
    pipeline = build_pipeline(Settings(), client=QdrantClient(":memory:"), cases_dir=banks)
    return PatientSimEngine(pipeline, MatchRequest, answer_engine.bank_ids(banks))


def ask(engine, persona, question, history=()):
    return engine.answer("test", bank_patient_id(CASE, persona), question, list(history))


# (question, entry id) that students really say: each must hit the right entry
COMMON = [
    ("What brings you in today?", "qa_opening"),
    ("How long have you had the cough?", "qa_cough_duration"),
    ("When did the cough start?", "qa_cough_onset"),
    ("Is the cough getting worse?", "qa_cough_course"),
    ("What colour is the phlegm?", "qa_phlegm_detail"),
    ("Have you coughed up any blood?", "qa_blood"),
    ("Do you have a fever?", "qa_fever"),
    ("Did you take your temperature?", "qa_fever_measured"),
    ("Do you have any chest pain?", "qa_chest_pain"),
    ("Are you short of breath?", "qa_breathless"),
    ("Do you smoke?", "qa_smoking_status"),
    ("Did you ever smoke?", "qa_smoking_ever"),
    ("What are you allergic to?", "qa_allergy_detail"),
    ("Are you on any medication?", "qa_medication"),
    ("Do you drink alcohol?", "qa_alcohol"),
    ("Who do you live with?", "qa_lives_with"),
    ("What is your name?", "qa_name"),
    ("How old are you?", "qa_age"),
]


@pytest.mark.parametrize("persona", PERSONAS)
@pytest.mark.parametrize("question,entry", COMMON)
def test_common_questions_hit_the_right_entry(engine, persona, question, entry):
    answer = ask(engine, persona, question)
    assert answer is not None and answer.entry_id == entry and answer.reply_text.strip()


def test_each_persona_answers_in_its_own_words(engine):
    got = {p: ask(engine, p, "What brings you in today?").reply_text for p in PERSONAS}
    assert got["stoic"].startswith("I've had a cough") and got["chatty"].startswith("Oh, hello dear") and got["brave_face"].startswith("It's only a cold")


def test_brave_face_plays_the_fever_down_but_the_others_do_not(engine):
    assert "thirty-eight point six" in ask(engine, "stoic", "What did the thermometer say?").reply_text.lower()
    assert "thirty-eight" not in ask(engine, "brave_face", "What did the thermometer say?").reply_text.lower()


# near-misses and questions the bank must not answer: a wrong cached answer is worse than a miss
MUST_MISS = [
    "Does your husband smoke?",  # someone else
    "Is the pain on the left side?",  # wrong side
    "Do you not have a cough?",  # negation
    "Does anyone in your family have a cough?",  # family history
    "What is the capital of France?",  # nothing to do with the case
    "Tell me what is really worrying you.",  # needs empathy first: belongs to the controller
    "When did the cough start and does anything make it better?",  # two intents
]


@pytest.mark.parametrize("persona", PERSONAS)
@pytest.mark.parametrize("question", MUST_MISS)
def test_these_questions_are_never_answered_from_the_bank(engine, persona, question):
    assert ask(engine, persona, question) is None


def test_an_unknown_patient_is_a_miss_not_an_error(engine):
    assert not engine.has_bank("nobody_stoic")
    assert engine.answer("test", "nobody_stoic", "Do you have a cough?", []) is None


# --- the whole turn route: HTTP -> (mocked) STT -> real engine -> (mocked) TTS ------------------------------


def test_http_turns_run_the_real_engine_between_stt_and_tts(engine, settings, monkeypatch):
    from .test_answer_engine import setup, SPEECH
    from .test_budget import turn, wav

    client, sid, provider, speech = setup(settings, monkeypatch, engine, persona="chatty")
    sent = []
    # "Do you smoke?": smoking is still locked, so the bank's vague line is spoken. (Not "Do you have a fever?":
    # fever opens up on the topic, so the bank's vague "a bit hot and cold" is skipped by bank_verdict.)
    for question in ["Do you smoke?", "What did the thermometer say?", "What is the capital of France?"]:
        provider.question = question
        result = turn(client, sid, wav(2.5)).json()
        sent.append((question, result))
    (_, smoke), (_, thermometer), (_, miss) = sent
    done = lambda r: next(e for e in r["events"] if e["type"] == "response.done")
    assert done(smoke)["matched_entry_id"] == "qa_smoking_status" and done(thermometer)["source"] == "vector_db"
    assert [r["input"] for r in speech.requests][:2] == [  # TTS spoke exactly the approved answers
        next(e["transcript"] for e in r["events"] if e["type"] == "response.output_audio_transcript.done") for _, r in sent[:2]]
    assert len(provider.replies) == 1 and done(miss).get("source") != "vector_db"  # the miss went to the fallback model
    assert "fever" in client.app.state.sessions.get(sid).controller.unlocked  # the thermometer answer told it: counted
