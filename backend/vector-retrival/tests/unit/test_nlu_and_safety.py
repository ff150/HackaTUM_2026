import pytest

from patient_sim.contracts import Candidate
from patient_sim.phase2_nlu import analyze, is_multi_intent, normalize
from patient_sim.phase4_gate.safety_checks import contradiction, filter_safe


def safe(query: str, canonical: str) -> bool:
    cand = Candidate(entry_id="x", canonical_question=canonical, pre_generated_answer="a", slots=analyze(canonical))
    return bool(filter_safe(analyze(query), [cand]))


def test_reasons():
    r = lambda q, c: contradiction(analyze(q), analyze(c))  # noqa: E731
    assert r("You don't have any fever, right?", "Do you have a fever?") == "negation:fever"
    assert r("Is the pain on the left?", "Is the pain on the right?") == "laterality"
    assert r("Is the pain sharp?", "Is the pain dull?") == "character"
    assert r("Does your father have diabetes?", "Do you have diabetes?") == "temporal"
    assert r("Are you allergic to aspirin?", "Are you taking aspirin?") == "intent"


def test_laterality_parsing():
    assert analyze("Does it hurt right now?").laterality is None
    assert analyze("It hurts, right?").laterality is None
    assert analyze("Is it your left or right arm?").laterality == "ambiguous"
    assert analyze("Does it hurt on the left?").laterality == "left"


# (query, canonical) pairs that must NOT survive the safety checks
NEAR_MISS = [
    ("Do you have chest pain?", "Do you not have chest pain?"),
    ("You don't have any fever, right?", "Do you have a fever?"),
    ("Does the pain go to your left arm?", "Does the pain go to your right arm?"),
    ("Does the pain go to your arm?", "Does the pain go to your left arm?"),
    ("Does your father have diabetes?", "Do you have diabetes?"),
    ("Have you ever had asthma?", "Do you have asthma?"),
    ("When did the chest pain start?", "How long has the chest pain lasted?"),
    ("Is the pain sharp?", "Is the pain dull?"),
    ("Is the pain in your jaw?", "Is the pain in your arm?"),
    ("Are you taking aspirin?", "Are you taking ibuprofen?"),
    ("When did it start?", "When did the cough start?"),
    ("Do you have chest pain and nausea?", "Do you have chest pain?"),
    ("Are you allergic to aspirin?", "Are you taking aspirin?"),
    ("Is it your left or right arm?", "Is the pain in your left arm?"),
    ("Is the pain sharp?", "Is the chest pain sharp?"),  # conservative: unresolved "the pain" misses
]

PARAPHRASE = [
    ("When did the chest pain begin?", "When did the chest pain start?"),
    ("Is your chest pain sharp?", "Is the chest pain sharp?"),
    ("Do you feel short of breath?", "Do you have dyspnea?"),
    ("Does the pain spread to your left arm?", "Does the pain go to your left arm?"),
]


@pytest.mark.parametrize("q,c", NEAR_MISS)
def test_near_miss_pruned(q, c):
    assert not safe(q, c)


@pytest.mark.parametrize("q,c", PARAPHRASE)
def test_paraphrase_survives(q, c):
    assert safe(q, c)


def test_negation_scope():
    s = analyze("Do you have no fever but chest pain?")
    assert s.negated == ["fever"] and "chest_pain" in s.symptom


def test_acronyms_not_expanded():
    assert normalize("Any history of PE or MS?") == "history of pe or ms?"  # no expansion of the acronyms


def test_multi_intent():
    assert is_multi_intent(analyze("When did it start and does anything make it better?"))
    assert not is_multi_intent(analyze("When did the chest pain start?"))


def test_joined_intents_only():
    assert not is_multi_intent(analyze("Where does the chest pain spread?"))
    assert not is_multi_intent(analyze("Does your father smoke?"))
    assert is_multi_intent(analyze("Do you smoke and do you take any medication?"))


def test_question_level_negation_and_generic_pain():
    assert contradiction(analyze("Do you not smoke?"), analyze("Do you smoke?")) == "negation:question"
    assert analyze("How much does the chest pain hurt?").symptom == ["chest_pain"]


def test_antonym_traps():
    r = lambda q, c: contradiction(analyze(q), analyze(c))  # noqa: E731
    assert r("What makes the chest pain worse?", "What makes the chest pain better?") == "intent"
    assert r("When did the chest pain stop?", "When did the chest pain start?") == "temporal"
    assert r("Does anything help the chest pain?", "Does anything relieve the chest pain?") is None
