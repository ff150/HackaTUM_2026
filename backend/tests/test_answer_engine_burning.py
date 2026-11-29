"""The real engine against Daniel Reyes's shipped banks (burning_chest_after_meals_*): what must hit, what must miss.

Skipped unless the engine's packages and models are installed (same as test_answer_engine_real.py). No OpenAI call.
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

CASE = "burning_chest_after_meals"
PERSONAS = ("joker", "irritable", "worrier")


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


# (question, entry id) the way students really phrase it: each must hit the right entry
COMMON = [
    ("What brings you in today?", "qa_opening"),
    ("What's the problem?", "qa_opening"),
    ("Do you have any chest pain?", "qa_pain"),
    ("Can you describe the pain?", "qa_burn_feel"),
    ("Where exactly is the pain?", "qa_burn_where"),
    ("When did the pain start?", "qa_burn_onset"),
    ("How long have you had the burning?", "qa_burn_duration"),
    ("How often do you get the pain?", "qa_burn_frequency"),
    ("Does the pain spread to your left arm?", "qa_neg_arm_left"),
    ("Does the pain spread to your right arm?", "qa_neg_arm_right"),
    ("Does the pain go to your jaw?", "qa_neg_jaw"),
    ("Does the burning rise up into your throat?", "qa_rising"),
    ("Do you get a sour taste in your mouth?", "qa_taste_sour"),
    ("What brings the pain on?", "qa_trigger"),
    ("Is the pain worse after meals?", "qa_after_meals"),
    ("Is the pain worse when you lie down?", "qa_lying"),
    ("Is the pain worse when you bend over?", "qa_bending"),
    ("Does sitting up help?", "qa_sitting_up"),
    ("Have you tried any antacids?", "qa_antacid"),
    ("Do stairs make the pain worse?", "qa_stairs"),
    ("Do you have any trouble swallowing?", "qa_swallow"),
    ("Have you been vomiting?", "qa_vomiting"),
    ("Have you had any black stools?", "qa_black_stools"),
    ("Do you feel sick?", "qa_neg_nausea"),
    ("Have you lost any weight?", "qa_weight_loss"),
    ("Have you put on weight?", "qa_weight_gain"),
    ("Do you take ibuprofen?", "qa_ibuprofen"),
    ("Do you drink coffee?", "qa_coffee"),
    ("Do you drink alcohol?", "qa_alcohol"),
    ("Do you have any allergies?", "qa_allergies"),
    ("Are you allergic to any medicines?", "qa_allergy_drugs"),
    ("Do you smoke?", "qa_smoking_status"),
    ("When did you stop smoking?", "qa_smoking_quit"),
    ("Do you have a cough?", "qa_cough_vague"),
    ("Is the cough worse at night?", "qa_cough_night"),
    ("What are you worried about?", "qa_concern"),
    ("Have you had a fever?", "qa_neg_fever"),
    ("Are you short of breath?", "qa_neg_breathless"),
    ("Have you passed out?", "qa_neg_passing_out"),
    ("Have your legs been swollen?", "qa_neg_legs"),
    ("What is your name?", "qa_name"),
    ("How old are you?", "qa_age"),
    ("What do you do for a living?", "qa_occupation"),
    ("Which day do you have off?", "qa_day_off"),
    ("Do you have any children?", "qa_children"),
]


@pytest.mark.parametrize("persona", PERSONAS)
@pytest.mark.parametrize("question,entry", COMMON)
def test_common_questions_hit_the_right_entry(engine, persona, question, entry):
    answer = ask(engine, persona, question)
    assert answer is not None and answer.entry_id == entry and answer.reply_text.strip()


def test_a_broad_question_gets_the_vague_line_not_the_story(engine):
    for persona in PERSONAS:
        said = ask(engine, persona, "Do you have any chest pain?").reply_text.lower()
        assert "burning" in said and not any(w in said for w in ("breastbone", "six weeks", "eat", "espresso"))


def test_each_persona_opens_in_his_own_words(engine):
    got = {p: ask(engine, p, "What brings you in today?").reply_text for p in PERSONAS}
    assert got["joker"].startswith("My chest keeps trying to cook itself")
    assert got["irritable"].startswith("This burning in my chest")
    assert got["worrier"].endswith("scared it's my heart.")


def test_irritable_plays_the_drinking_down_but_the_joker_does_not(engine):
    assert "bottles" in ask(engine, "joker", "How much do you drink?").reply_text.lower()
    said = ask(engine, "irritable", "How much do you drink?").reply_text.lower()
    assert said == "a beer after work, that's it." and "bottles" not in said


# near-misses and questions the bank must not answer: a wrong cached answer is worse than a miss
MUST_MISS = [
    "Does your father smoke?",  # someone else
    "Does the pain spread to your leg?",  # not in the case
    "Does heart disease run in your family?",  # family history: not in the case file
    "What is the capital of France?",  # nothing to do with the case
    "Tell me what is really worrying you about your heart.",  # needs empathy first: the controller's job
    "Where is the pain and when did it start?",  # two intents
    "Do you have diabetes?",  # past history: not in the case file
    "Have you had a heart attack?",  # past history
]


@pytest.mark.parametrize("persona", PERSONAS)
@pytest.mark.parametrize("question", MUST_MISS)
def test_these_questions_are_never_answered_from_the_bank(engine, persona, question):
    assert ask(engine, persona, question) is None


# pairs the bank must keep apart: each is a miss or the right entry, never the neighbour's answer
TRAPS = [
    ("Does the pain spread to your left arm?", "qa_neg_arm_right"),
    ("Does the pain spread to your right arm?", "qa_neg_arm_left"),
    ("Have you been sick?", "qa_neg_nausea"),  # vomiting is not nausea
    ("Do you feel sick?", "qa_vomiting"),
    ("Is the pain worse when you lie down?", "qa_stairs"),  # lying down is not exertion
    ("Do stairs make the pain worse?", "qa_lying"),
    ("Do you drink coffee?", "qa_alcohol"),
    ("Do you drink alcohol?", "qa_coffee"),
    ("Are you allergic to any medicines?", "qa_allergy_food"),
    ("Do you have any food allergies?", "qa_allergy_drugs"),
    ("Have you ever smoked?", "qa_smoking_quit"),
    ("Have you lost any weight?", "qa_weight_gain"),
]


@pytest.mark.parametrize("persona", PERSONAS)
@pytest.mark.parametrize("question,wrong", TRAPS)
def test_neighbouring_questions_are_not_confused(engine, persona, question, wrong):
    answer = ask(engine, persona, question)
    assert answer is None or answer.entry_id != wrong


# "it" and "this" need a referent: with the pain just mentioned, the resolver makes them standalone questions
AFTER_PAIN = [("Do you have any chest pain?", "I keep getting this burning in my chest.")]


@pytest.mark.parametrize("question,entry", [("Where does it hurt?", "qa_burn_where"), ("Does it get worse when you bend over?", "qa_bending"),
                                            ("Does it come on when you climb stairs?", "qa_stairs")])
def test_a_follow_up_with_a_pronoun_resolves_from_the_previous_turn(engine, question, entry):
    answer = ask(engine, "joker", question, AFTER_PAIN)
    assert answer is None or answer.entry_id == entry  # a miss is fine; a wrong hit is not
