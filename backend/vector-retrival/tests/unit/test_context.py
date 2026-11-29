from patient_sim.contracts import MatchRequest, Turn
from patient_sim.phase1_context import ContextResolver

HIST = [Turn(role="student", text="What brings you in today?"),
        Turn(role="patient", text="I've had a sharp pain in my chest.")]


def resolve(q, hist=HIST, r=None, sid="s"):
    return (r or ContextResolver())(MatchRequest(session_id=sid, patient_id="p", current_question=q, previous_conversation=hist))


def test_pronoun_resolved():
    assert resolve("How long has that been going on?") == "How long has the chest pain been going on?"
    assert resolve("When did it start?") == "When did the chest pain start?"


def test_no_pronoun_untouched_and_determiner_not_pronoun():
    assert resolve("Have you had this chest pain before?") == "Have you had this chest pain before?"
    assert resolve("Do you smoke?") == "Do you smoke?"


def test_ambiguous_or_missing_referent_is_clarification():
    two = HIST + [Turn(role="student", text="Are you taking aspirin or ibuprofen?")]
    assert resolve("Does it help?", two) is None
    assert resolve("When did it start?", []) is None
    assert resolve("What about the other one?") is None


def test_recency_when_history_changes():
    r = ContextResolver()
    resolve("When did it start?", HIST, r)
    more = HIST + [Turn(role="student", text="Are you taking aspirin?"), Turn(role="patient", text="No.")]
    assert resolve("Why not?", more, r) == "Why not?"  # no pronoun
    assert resolve("Is it helping?", more[:-1], r) == "Is the aspirin helping?"


def test_sliding_history_uses_the_newest_pain_location():
    r = ContextResolver()
    assert resolve("Does it spread?", HIST, r) == "Does the chest pain spread?"
    current = [Turn(role="student", text="Do you have any pain?"),
               Turn(role="patient", text="Yeah, in the back.")]
    assert resolve("Does it spread?", current, r) == "Does the back pain spread?"
    assert resolve("Your chest pain, does it spread?", current, r) == "Your chest pain, does it spread?"
    current[-1] = Turn(role="patient", text="I have pain in the back and chest.")
    assert resolve("Does it spread?", current, r) is None


def test_relative_that_and_ellipsis_with_intent():
    assert resolve("Is there anything that has helped?") == "Is there anything that has helped?"
    assert resolve("Is there anything that is making it worse?") == "Is there anything that is making the chest pain worse?"
    assert resolve("And do you smoke?") == "And do you smoke?"
    assert resolve("Have you had this before?") == "Have you had the chest pain before?"


def test_generic_pain_inherits_specific_pain():
    hist = HIST + [Turn(role="student", text="Is it sharp?"), Turn(role="patient", text="It is a dull ache.")]
    assert resolve("Does it get worse when you move?", hist) == "Does the chest pain get worse when you move?"


def test_dummy_it_is_not_a_pronoun():
    q = "What is it that brought you to see us today?"
    assert resolve(q, []) == q
    assert resolve("Is your breathing worse than it used to be?", []) == "Is your breathing worse than it used to be?"
