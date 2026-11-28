import pytest

from patient_sim.phase2_nlu import analyze, normalize

# different wordings must collapse to the SAME normalized string as the bank phrasing
SAME = [
    ("sorry to ask but do you smoke", "Do you smoke?"),
    ("okay and are you taking any medication at the moment", "Are you taking any medication?"),
    ("I need to ask, do you drink any alcohol?", "Do you drink alcohol?"),
    ("Have you got a temperature?", "Do you have a fever?"),
    ("Do you suffer from asthma?", "Do you have asthma?"),
    ("and have you noticed any wheezing", "Do you have wheezing?"),
    ("Are your ankles swollen?", "Do you have swollen ankles?"),
    ("What did you do for a living?", "What do you do for work?"),
    ("What was your job?", "What is your occupation?"),
    ("Have you been on holiday recently?", "Have you travelled recently?"),
    ("Have you been in contact with anyone who is ill?", "Have you been around anyone who is sick?"),
    ("Have you ever stayed in hospital overnight?", "Have you ever been admitted to hospital?"),
    ("Do you use a reliever inhaler?", "Do you use an inhaler?"),
    ("Do you react badly to penicillin?", "Are you allergic to penicillin?"),
    ("Do you feel wiped out all the time?", "Do you feel tired all the time?"),
    ("Do you get breathless when you are resting?", "Are you short of breath at rest?"),
    ("could you tell me when the shortness of breath started", "When did the shortness of breath start?"),
    ("Have you lost any weight without trying?", "Have you lost weight?"),
]


@pytest.mark.parametrize("a,b", SAME)
def test_converges(a, b):
    assert normalize(a) == normalize(b), (normalize(a), normalize(b))


# rewrites must never erase what the safety checks depend on
def test_meaning_preserved():
    assert analyze("Do you not have any fever?").negated == ["fever"]
    assert analyze("Does the pain go to your left arm?").laterality == "left"
    assert analyze("Does your dad have lung problems?").temporal == "family"
    assert analyze("When did the cough stop?").temporal == "offset"
    assert normalize("Is the chest pain worse when you take a deep breath?").endswith("deep breath?")
    assert normalize("okay, so") != "?"  # never reduced to nothing


def test_adjective_frames():
    assert normalize("Are you exhausted most of the time?") == normalize("Do you feel tired most of the time?")
    assert normalize("Have you been sick?") != normalize("Do you feel sick?")  # vomiting is not nausea
