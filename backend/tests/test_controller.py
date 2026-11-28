import json

import pytest

from app.cases import load_case
from app.config import REPO_DIR
from app.controller import ControllerSession, Disclosure, PhraseSet, is_noise, normalize
from app.prompt import full_answer

from .conftest import without_mood_notes

QUESTIONS = json.loads((REPO_DIR / "eval" / "questions.json").read_text(encoding="utf-8"))


SCRIPTS = [pytest.param(script, id=script["id"]) for script in QUESTIONS["scripts"]]


def test_every_case_has_questions():
    """A case without a question bank has untested triggers."""
    from app.cases import list_cases

    covered = {s.get("case", QUESTIONS["case"]) for s in QUESTIONS["scripts"]}
    missing = [c.id for c in list_cases(REPO_DIR / "cases") if c.id not in covered]
    assert not missing, f"no questions in eval/questions.json for: {missing}"


@pytest.mark.parametrize("script", SCRIPTS)
def test_question_bank_unlocks_exactly_the_expected_facts(script):
    """eval/questions.json is the contract: each turn unlocks exactly the listed facts.
    A script names its case with "case"; the file's "case" is the default."""
    case = load_case(REPO_DIR / "cases", script.get("case", QUESTIONS["case"]))
    persona = case.persona(script["persona"])
    d = Disclosure(case, persona)
    previous = ""
    failures = []
    for n, turn in enumerate(script["turns"], start=1):
        if script.get("independent"):
            d, previous = Disclosure(case, persona), turn.get("after", "")
        decision = d.process(turn["q"], n, previous_question=previous, last_patient_reply=turn.get("reply", ""))
        got = sorted(u.fact for u in decision.unlocked_now)
        if got != sorted(turn["unlocks"]):
            failures.append(f"{turn['q']!r}: expected {sorted(turn['unlocks'])}, got {[(u.fact, u.via) for u in decision.unlocked_now]}")
        previous = turn["q"]
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize(
    "phrase,text,hit",
    [
        ("smok*", "Do you smoke?", True),
        ("smok*", "Are you a smoker", True),
        ("cigarette", "how many cigarettes", True),
        ("arm", "any pain in your army days", False),
        ("arm", "in your arms", True),
        ("rest", "is it worse at restaurants", False),
        ("spread*", "does it spread", True),
        ("blood pressure", "Blood-pressure tablets?", True),
        ("i'm sorry", "I’m sorry to hear that", True),
        ("son", "does it get worse with the season", False),
    ],
)
def test_phrase_matching(phrase, text, hit):
    assert (PhraseSet([phrase]).first_match(normalize(text)) is not None) is hit


def test_unlock_is_permanent_and_logged_with_a_reason(case):
    d = Disclosure(case, case.persona("downplayer"))
    first = d.process("Does it spread anywhere?", 1)
    assert [(u.fact, u.via) for u in first.unlocked_now] == [("radiation", "trigger 'spread*'")]
    assert d.process("Does it spread anywhere?", 2).unlocked_now == []
    assert "radiation" in d.unlocked


def test_follow_up_without_context_unlocks_nothing(case):
    d = Disclosure(case, case.persona("downplayer"))
    assert d.process("How many a day?", 1).unlocked_now == []


def test_follow_up_uses_patients_last_reply_as_context(case):
    d = Disclosure(case, case.persona("downplayer"))
    decision = d.process("Since when?", 2, previous_question="What brings you in?", last_patient_reply="My chest's been a bit tight.")
    assert [u.fact for u in decision.unlocked_now] == ["chest_tightness"]
    assert decision.context == "previous question / patient's reply"


def test_a_bare_follow_up_continues_the_patients_reply(case):
    d = Disclosure(case, case.persona("downplayer"))
    decision = d.process("How many?", 2, previous_question="Any medication?", last_patient_reply="Nothing special. Linda says I drink too much, though.")
    # Both are what "How many?" can mean here: the tablets (previous question) and the
    # drinking he just mentioned. The note's wording lets the model use only the one asked.
    assert {u.fact for u in decision.unlocked_now} == {"alcohol", "bp_tablets"}


def test_possessive_and_quotes_are_normalised():
    assert normalize("What about your dad's health?") == " what about your dad health "
    assert normalize("What does ‘nothing’ feel like?") == " what does nothing feel like "
    assert normalize("I'm sure it's fine") == " i'm sure it fine "


def test_gap_phrases():
    ps = PhraseSet(["make* ... worse"])
    assert ps.first_match(normalize("What makes the pain worse?"))
    assert ps.first_match(normalize("Does anything make it worse"))
    assert not ps.first_match(normalize("What makes you think it could get any worse than this"))


def test_empathy_hold_is_reported(case):
    d = Disclosure(case, case.persona("downplayer"))
    decision = d.process("What are you worried this might be?", 1)
    assert decision.unlocked_now == []
    assert decision.held[0]["fact"] == "concern"


# --- ControllerSession: turn-taking over Realtime events ---------------------------------

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def session(case, persona="downplayer", delivery="item"):
    logs = []
    clock = Clock()
    cs = ControllerSession(case, case.persona(persona), delivery=delivery, log=lambda kind, **f: logs.append((kind, f)), clock=clock)
    return cs, logs, clock


def ask(cs, item, text, clock=None, stt_ms=300):
    out = []
    out += cs.handle({"type": "input_audio_buffer.speech_started", "item_id": item})
    out += cs.handle({"type": "input_audio_buffer.speech_stopped", "item_id": item})
    out += cs.handle({"type": "input_audio_buffer.committed", "item_id": item})
    if clock:
        clock.t += stt_ms / 1000
    out += cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": item, "transcript": text})
    return out


def test_responds_only_after_the_transcript(case):
    cs, logs, clock = session(case)
    assert cs.handle({"type": "input_audio_buffer.speech_started"}) == []
    assert cs.handle({"type": "input_audio_buffer.speech_stopped"}) == []
    assert cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"}) == []
    clock.t = 0.4
    out = cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Do you smoke?"})
    assert [e["type"] for e in without_mood_notes(out)] == ["response.create"]  # nothing unlocked: no note
    kind, rec = logs[-1]
    assert kind == "controller" and rec["stt_ms"] == 400 and rec["turn"] == 1


def test_unlock_adds_a_private_note_then_responds(case):
    cs, _, _ = session(case)
    ask(cs, "u1", "Do you smoke?")
    cs.handle({"type": "response.created", "response": {"id": "r1"}})
    cs.handle({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    out = ask(cs, "u2", "How many a day?")
    assert [e["type"] for e in out] == ["conversation.item.create", "response.create"]
    note = out[0]["item"]
    assert note["role"] == "system"
    assert "Twenty a day" in note["content"][0]["text"]
    assert "instructions" not in out[1]["response"]  # keeps the prompt cache warm


def test_instructions_delivery_resends_only_unlocked_facts(case):
    cs, _, _ = session(case, delivery="instructions")
    out = ask(cs, "u1", "Does it spread anywhere?")
    assert [e["type"] for e in out] == ["response.create"]
    instr = out[0]["response"]["instructions"]
    assert case.fact("radiation").full in instr
    persona = case.persona("downplayer")
    for f in case.facts:
        if f.id != "radiation":
            assert full_answer(f, persona) not in instr, f.id


def test_waits_while_the_student_keeps_talking(case):
    cs, _, _ = session(case)
    cs.handle({"type": "input_audio_buffer.speech_started"})
    cs.handle({"type": "input_audio_buffer.speech_stopped"})
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"})
    cs.handle({"type": "input_audio_buffer.speech_started"})  # "Do you smoke..." pause "...and how many?"
    assert cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Do you smoke?"}) == []
    cs.handle({"type": "input_audio_buffer.speech_stopped"})
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u2"})
    out = cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u2", "transcript": "How many a day?"})
    assert [e["type"] for e in out] == ["conversation.item.create", "response.create"]  # both parts read together


def test_empty_transcript_is_noise(case):
    cs, logs, _ = session(case)
    assert ask(cs, "u1", "  ") == [{"type": "conversation.item.delete", "event_id": "noise_u1", "item_id": "u1"}]
    assert logs[-1][0] == "controller_skip"
    assert cs.pending == []


@pytest.mark.parametrize(
    "text,noise",
    [
        ("", True),
        ("...", True),
        ("Thank you.", True),
        ("you", True),
        ("Okay.", True),
        ("Yeah, okay.", True),
        ("Uh-huh", True),
        ("Mm-hmm.", True),
        ("The", True),
        ("Yes", False),
        ("No.", False),
        ("Hello", False),
        ("Sorry?", False),
        ("Okay, and do you smoke?", False),
        ("Thank you, Mr Holt.", False),
        ("Kids", False),
    ],
)
def test_noise_rule(text, noise):
    """What transcription writes for room noise and back-channel sounds; the same cases are in
    frontend/src/noise.test.ts."""
    assert is_noise(text) is noise


def test_noise_words_get_no_reply_and_are_forgotten(case):
    """In a noisy room the transcript of nobody speaking reads "Thank you." or "Okay."."""
    cs, logs, _ = session(case)
    out = ask(cs, "u1", "Thank you.")
    assert out == [{"type": "conversation.item.delete", "event_id": "noise_u1", "item_id": "u1"}]
    assert logs[-1] == ("controller_skip", {"item_ids": ["u1"], "texts": ["Thank you."], "reason": "noise"})
    assert cs.turn == 0 and cs.previous_question == ""


def test_noise_next_to_a_real_question(case):
    cs, logs, _ = session(case)
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"})
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u2"})
    cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Okay."})
    out = cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u2", "transcript": "Do you smoke?"})
    assert [e["type"] for e in without_mood_notes(out)] == ["conversation.item.delete", "response.create"]
    assert logs[-1][0] == "controller" and logs[-1][1]["question"] == "Do you smoke?"


def answered(cs, item="u1", cut="truncated"):
    """The patient answered a question, then voice activity stopped his reply."""
    ask(cs, item, "Hello")
    cs.handle({"type": "response.created", "response": {"id": f"r_{item}", "metadata": {"source": "controller"}}})
    if cut == "truncated":  # stopped while playing (generation had finished)
        cs.handle({"type": "response.done", "response": {"id": f"r_{item}", "status": "completed"}})
        cs.handle({"type": "conversation.item.truncated", "item_id": f"a_{item}", "audio_end_ms": 900})
    else:  # stopped while still being generated
        cs.handle({"type": "response.done", "response": {"id": f"r_{item}", "status": "cancelled"}})


@pytest.mark.parametrize("cut", ["truncated", "cancelled"])
def test_noise_that_cut_the_patient_off_lets_him_finish(case, cut):
    """The greeting loop: noise stopped him, he only remembered "Hello there." and greeted
    again. Now the noise is forgotten and he finishes his sentence."""
    cs, logs, _ = session(case)
    answered(cs, cut=cut)
    out = ask(cs, "u2", "Thank you.")
    assert [e["type"] for e in out] == ["conversation.item.delete", "conversation.item.create", "response.create"]
    assert "cut you off" in out[1]["item"]["content"][0]["text"]
    assert out[1]["item"]["role"] == "system"
    assert out[2]["response"]["metadata"] == {"source": "controller", "turn": "1", "reason": "resume"}
    assert logs[-1][0] == "controller_resume"


def test_finishing_is_not_repeated_when_noise_keeps_cutting_him_off(case):
    cs, _, _ = session(case)
    answered(cs)
    ask(cs, "u2", "Okay.")  # he finishes his sentence ...
    cs.handle({"type": "response.created", "response": {"id": "r2", "metadata": {"source": "controller", "reason": "resume"}}})
    cs.handle({"type": "response.done", "response": {"id": "r2", "status": "completed"}})
    cs.handle({"type": "conversation.item.truncated", "item_id": "a2", "audio_end_ms": 300})  # ... and is cut off again
    assert [e["type"] for e in ask(cs, "u3", "Okay.")] == ["conversation.item.delete"]
    out = ask(cs, "u4", "Does it spread anywhere?")  # a real question resets the limit
    assert out[-1]["type"] == "response.create"
    assert cs.resumes_in_a_row == 0


def test_noise_after_a_finished_reply_gets_no_reply(case):
    cs, _, _ = session(case)
    ask(cs, "u1", "Hello")
    cs.handle({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}})
    cs.handle({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    assert [e["type"] for e in ask(cs, "u2", "Yeah.")] == ["conversation.item.delete"]


def test_resume_waits_for_the_cancelled_reply_to_finish(case):
    cs, _, _ = session(case)
    ask(cs, "u1", "Hello")
    cs.handle({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}})
    cs.handle({"type": "conversation.item.truncated", "item_id": "a1", "audio_end_ms": 500})
    assert [e["type"] for e in ask(cs, "u2", "Thank you.")] == ["conversation.item.delete"]  # reply still active
    out = cs.handle({"type": "response.done", "response": {"id": "r1", "status": "cancelled"}})
    assert [e["type"] for e in out] == ["conversation.item.create", "response.create"]


def test_a_failed_noise_delete_does_not_count_as_a_rejected_reply(case):
    cs, _, _ = session(case)
    ask(cs, "u1", "Hello")
    assert cs.awaiting_created == 1
    cs.handle({"type": "error", "error": {"code": "item_not_found", "event_id": "noise_u0"}})
    assert cs.awaiting_created == 1


def test_failed_transcription_still_gets_an_answer(case):
    cs, logs, _ = session(case)
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"})
    out = cs.handle({"type": "conversation.item.input_audio_transcription.failed", "item_id": "u1", "error": {}})
    assert [e["type"] for e in without_mood_notes(out)] == ["response.create"]
    assert logs[-1][1]["transcription_failed"] is True


def test_browser_watchdog_answer_is_not_doubled(case):
    cs, logs, _ = session(case)
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"})
    # The browser gave up waiting and created a response itself before the transcript arrived.
    cs.handle({"type": "response.created", "response": {"id": "r_browser"}})
    assert logs[-1][0] == "controller_bypassed"
    assert cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Hello"}) == []


def test_holds_the_reply_until_the_previous_one_is_done(case):
    """No response.cancel race: if the old reply hasn't reported done, wait for it."""
    cs, _, _ = session(case)
    ask(cs, "u1", "Hello")
    cs.handle({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}})
    assert ask(cs, "u2", "Does it spread anywhere?") == []  # held
    out = cs.handle({"type": "response.done", "response": {"id": "r1", "status": "cancelled"}})
    assert [e["type"] for e in out] == ["conversation.item.create", "response.create"]
    assert "response.cancel" not in [e["type"] for e in out]


def test_watchdog_reply_still_unlocks_what_was_asked(case):
    """The browser answered first (metadata source=watchdog): no second reply, but the fact
    the student asked for is still unlocked and its note added for the next turns."""
    cs, logs, _ = session(case)
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"})
    cs.pending[0].text = "How many cigarettes a day?"  # transcript known, controller slow
    cs.speaking = True  # (pretend we were still waiting)
    out = cs.handle({"type": "response.created", "response": {"id": "w1", "metadata": {"source": "watchdog"}}})
    assert [e["type"] for e in without_mood_notes(out)] == ["conversation.item.create"]
    assert "smoking" in cs.unlocked
    assert logs[-1][0] == "controller_bypassed" and logs[-1][1]["source"] == "watchdog"


def test_late_transcript_of_a_bypassed_turn_still_unlocks(case):
    cs, logs, _ = session(case)
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"})
    cs.handle({"type": "response.created", "response": {"id": "w1", "metadata": {"source": "watchdog"}}})
    out = cs.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Does it spread anywhere?"})
    assert [e["type"] for e in without_mood_notes(out)] == ["conversation.item.create"]
    assert logs[-1][0] == "controller_late_transcript"


def test_our_own_reply_is_recognised_by_metadata(case):
    cs, _, _ = session(case)
    out = ask(cs, "u1", "Hello")
    assert out[-1]["response"]["metadata"]["source"] == "controller"
    cs.awaiting_created = 0  # even if the counter drifted
    assert cs.handle({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller", "turn": "1"}}}) == []


def test_a_rejected_create_does_not_swallow_the_watchdogs_reply(case):
    cs, logs, _ = session(case)
    ask(cs, "u1", "Hello")  # our response.create ...
    cs.handle({"type": "error", "error": {"code": "conversation_already_has_active_response"}})  # ... was rejected
    assert cs.awaiting_created == 0
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u2"})
    cs.handle({"type": "response.created", "response": {"id": "w1"}})  # no metadata echoed: counter decides
    assert logs[-1][0] == "controller_bypassed"


def test_lost_transcript_times_out(case):
    cs, logs, clock = session(case)
    cs.handle({"type": "input_audio_buffer.committed", "item_id": "u1"})
    clock.t = 1.0
    assert cs.tick() == []
    clock.t = 3.0
    out = cs.tick()
    assert [e["type"] for e in without_mood_notes(out)] == ["response.create"]
    assert ("transcript_timeout", {"item_id": "u1"}) in logs


def test_after_reconnect_releases_held_events(case):
    cs, _, _ = session(case)
    cs.handle({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}})
    ask(cs, "u2", "Does it spread anywhere?")  # held behind r1
    assert [e["type"] for e in without_mood_notes(cs.after_reconnect())] == ["conversation.item.create", "response.create"]
    assert cs.response_active is False


def test_patient_reply_feeds_the_context(case):
    cs, _, _ = session(case)
    ask(cs, "u1", "What brings you in today?")
    cs.handle({"type": "response.created", "response": {"id": "r1"}})
    cs.handle({"type": "response.output_audio_transcript.done", "item_id": "a1", "transcript": "Honestly, my chest's a bit tight."})
    cs.handle({"type": "response.done", "response": {"id": "r1"}})
    out = ask(cs, "u2", "Since when?")
    assert any(e["type"] == "conversation.item.create" and "Four days or so" in e["item"]["content"][0]["text"] for e in out)


def test_anxious_persona_starts_with_concern_unlocked(case):
    cs, _, _ = session(case, persona="anxious")
    assert cs.unlocked == ["concern"]
