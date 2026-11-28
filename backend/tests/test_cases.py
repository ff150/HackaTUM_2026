import json

import pytest
from pydantic import ValidationError

from app.cases import Case, list_cases, load_case
from app.config import REPO_DIR


def test_every_case_file_validates():
    cases = list_cases(REPO_DIR / "cases")
    assert [c.id for c in cases] == sorted(c.id for c in cases)
    assert "chest_pain_driver" in [c.id for c in cases]


def test_case1_matches_the_slides(case):
    p = case.persona("downplayer")
    assert p.opening_line == "Honestly, it's probably nothing. My wife made me come."
    assert case.fact("smoking").vague == "Now and then."
    assert case.fact("bp_tablets").vague == "Nothing special."
    assert "left arm" in case.fact("radiation").full
    assert "sweating" in case.negatives


def _ngrams(text, n=4):  # 4 words: catches "maybe Monday if I'm", ignores "to be honest"
    words = "".join(c.lower() if c.isalnum() or c == "'" else " " for c in text).split()
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def test_persona_lines_do_not_leak_hidden_facts():
    """Opening and example lines are always in the prompt, so they must not carry a full answer."""
    for case in list_cases(REPO_DIR / "cases"):
        hidden = set()
        for f in case.facts:
            hidden |= _ngrams(f.full) | _ngrams(f.truth)
            for v in f.variants.values():
                hidden |= _ngrams(v)
        for p in case.personas:
            for line in p.example_lines:
                leaked = _ngrams(line.text) & hidden
                assert not leaked, f"{case.id}/{p.id} example line {line.text!r} repeats {leaked}"


def _raw():
    return json.loads((REPO_DIR / "cases" / "chest_pain_driver.json").read_text(encoding="utf-8"))


def test_comment_keys_are_ignored():
    raw = _raw()
    raw["_note"] = "anything"
    raw["facts"][0]["_note"] = "anything"
    Case.model_validate(raw)


def test_typo_in_a_key_fails_loudly():
    raw = _raw()
    raw["facts"][0]["trigers"] = ["x"]
    with pytest.raises(ValidationError, match="trigers"):
        Case.model_validate(raw)


def test_persona_must_reference_real_facts_and_variants():
    raw = _raw()
    raw["personas"][0]["volunteers"] = ["no_such_fact"]
    with pytest.raises(ValidationError, match="no_such_fact"):
        Case.model_validate(raw)
    raw = _raw()
    raw["personas"][0]["fact_variants"] = {"smoking": "no_such_variant"}
    with pytest.raises(ValidationError, match="no_such_variant"):
        Case.model_validate(raw)


def test_every_fact_must_say_where_it_comes_from():
    raw = _raw()
    raw["facts"][0]["sources"] = []
    with pytest.raises(ValidationError, match="sources"):
        Case.model_validate(raw)
    raw = _raw()
    del raw["facts"][0]["sources"]
    with pytest.raises(ValidationError, match="sources"):
        Case.model_validate(raw)


def test_sources_must_be_declared():
    raw = _raw()
    raw["facts"][0]["sources"] = ["wikipedia"]
    with pytest.raises(ValidationError, match="unknown source"):
        Case.model_validate(raw)
    raw = _raw()
    raw["personas"][0]["example_lines"][0]["source"] = "somewhere:file1"
    with pytest.raises(ValidationError, match="unknown source"):
        Case.model_validate(raw)


def test_case_level_provenance_is_required():
    raw = _raw()
    del raw["provenance"]["life_story"]
    with pytest.raises(ValidationError, match="life_story"):
        Case.model_validate(raw)


def test_every_case_cites_sources_with_licences():
    for case in list_cases(REPO_DIR / "cases"):
        assert case.sources, case.id
        for s in case.sources:
            assert s.licence.strip() and s.used_for.strip(), f"{case.id}: source {s.id} needs a licence and what it was used for"


def test_duplicate_fact_ids_fail():
    raw = _raw()
    raw["facts"].append(dict(raw["facts"][0]))
    with pytest.raises(ValidationError, match="duplicate fact"):
        Case.model_validate(raw)


def test_load_case_rejects_path_tricks():
    with pytest.raises(KeyError):
        load_case(REPO_DIR / "cases", "../backend/requirements")
    with pytest.raises(KeyError):
        load_case(REPO_DIR / "cases", "missing_case")


def test_unknown_persona():
    case = load_case(REPO_DIR / "cases", "chest_pain_driver")
    assert case.persona(None).id == "downplayer"
    with pytest.raises(KeyError):
        case.persona("nobody")
