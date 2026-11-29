import pytest

from app.prompt import HEXACO_LINES, build_instructions, full_answer, initially_unlocked, unlock_note


def test_prompt_mode_holds_every_fact_with_both_tiers(case):
    text = build_instructions(case, case.persona("downplayer"), "prompt")
    for f in case.facts:
        assert f.vague in text
        assert f.full in text
    assert "Honestly, it's probably nothing. My wife made me come." in text
    assert "sweating" in text


def test_controller_mode_never_contains_a_locked_full_answer(case):
    """Non-oversharing by construction: the model can't say what it was never given."""
    persona = case.persona("downplayer")
    text = build_instructions(case, persona, "controller")
    assert initially_unlocked(case, persona) == []
    for f in case.facts:
        assert f.vague in text
        assert full_answer(f, persona) not in text, f.id
    assert f"{case.fact('smoking').truth}" not in text


def test_controller_mode_includes_unlocked_facts(case):
    persona = case.persona("downplayer")
    text = build_instructions(case, persona, "controller", unlocked=["smoking"])
    assert case.fact("smoking").full in text
    assert case.fact("bp_tablets").full not in text


def test_persona_volunteers_are_unlocked_from_the_start(case):
    anxious = case.persona("anxious")
    assert initially_unlocked(case, anxious) == ["concern"]
    text = build_instructions(case, anxious, "controller")
    assert case.fact("concern").full in text


def test_fact_variant_replaces_full_answer(case):
    persona = case.persona("downplayer").model_copy(update={"fact_variants": {"smoking": "downplayed"}})
    assert full_answer(case.fact("smoking"), persona) == "Maybe five a day."
    assert "Maybe five a day." in unlock_note(case.fact("smoking"), persona)


def test_all_six_hexaco_axes_have_lines():
    assert set(HEXACO_LINES) == {"honesty", "emotionality", "extraversion", "agreeableness", "conscientiousness", "openness"}


@pytest.mark.parametrize("mode", ["prompt", "controller"])
@pytest.mark.parametrize("persona", ["downplayer", "anxious"])
def test_prompt_stays_short(case, mode, persona):
    text = build_instructions(case, case.persona(persona), mode)
    assert len(text) / 4 < 2000, f"~{len(text) // 4} tokens"  # prompt mode holds every fact; tuned personas need room


def test_unknown_mode(case):
    with pytest.raises(ValueError):
        build_instructions(case, case.persona(None), "magic")


def test_an_allowed_fact_is_never_denied():
    """Call of 28 Nov: the leg fact was unlocked, the patient still said "no pain in my legs that I
    know of" (her fact says "sore"). Unlocked facts must be told in any wording, never denied."""
    from app.cases import load_case
    from app.config import REPO_DIR
    from app.prompt import build_instructions, unlock_note

    case = load_case(REPO_DIR / "cases", "breathless_after_flight")
    p = case.persona("planner")
    text = build_instructions(case, p, "controller", ["calf"])
    assert "My left calf's been sore" in text and "never deny it" in text
    assert "Only for things that aren't described anywhere here" in text  # "not that I know of" only for those
    note = unlock_note(case.fact("calf"), p)
    assert "in any words" in note and "never deny it" in note and "only as much as was asked" not in note


def test_a_vague_topic_is_never_answered_with_a_made_up_no():
    """Call of 29 Nov: vaccines still locked (the transcription heard "flu jab" as "future"), the patient only
    had "I usually have my jabs"; asked "did you miss any?" she invented "I don't think I've missed any"."""
    from app.cases import load_case
    from app.config import REPO_DIR

    case = load_case(REPO_DIR / "cases", "cough_and_fever")
    text = build_instructions(case, case.persona("stoic"), "controller", [])
    assert '"I usually have my jabs."' in text  # still only the vague line
    assert "give the vague answer again in other words" in text and "Never deny anything about these topics" in text


def test_the_transcription_hint_names_the_patient_and_the_cases_words():
    from app.cases import load_case
    from app.config import REPO_DIR
    from app.prompt import transcription_hint

    case = load_case(REPO_DIR / "cases", "cough_and_fever")
    hint = transcription_hint(case, case.persona("stoic"))
    assert "Margaret Ellis" in hint and "Mrs Ellis" in hint and "flu jab" in hint and "phlegm" in hint
    assert "*" not in hint and len(hint) <= 900  # stems like "vaccin*" are not words to listen for
