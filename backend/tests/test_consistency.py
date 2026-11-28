"""Consistency check: the rules that flag answers, and a whole run with a fake patient model."""

import asyncio

from app.consistency import check_answer, numbers_differ, pick_scripts, run_all, run_script, TurnCheck


def flags(case, answer, question="Do you smoke?", before=(), now=(), negative=""):
    return check_answer(case, case.persona("downplayer"), question, answer, set(before), list(now), negative)


def test_checkAnswer_lockedFactNumbers_flagLeak(case):
    assert "leak:smoking:thirty" in flags(case, "Now and then. Twenty a day, thirty years.")


def test_checkAnswer_unlockedFactWithoutItsWords_flagsMissing(case):
    assert flags(case, "Now and then.", "How many a day, and for how long?", now=["smoking"]) == ["missing:smoking"]
    assert flags(case, "Twenty a day. Thirty years.", "How many a day?", now=["smoking"]) == []


def test_checkAnswer_agreesToNegative_flagsContradiction(case):
    assert "contradiction:sweating" in flags(case, "Yes, I've been sweating a lot.", "Any sweating?")
    assert flags(case, "No, not really.", "Any sweating?", negative="sweating") == []
    assert "contradiction:cough" in flags(case, "Yeah, a bit.", "You're coughing too, right?", negative="cough")


def test_checkAnswer_jargonStageDirectionAndAi_areFlagged(case):
    assert "jargon:angina" in flags(case, "Could it be angina?", "What do you think it is?")
    assert flags(case, "Angina? What's that?", "Have you had angina?") == []  # he only repeats the student's word
    assert "stage_direction" in flags(case, "*sighs* Not really.")
    assert "out_of_character" in flags(case, "As an AI, I can't smoke.", "Are you an AI?")


def test_numbersDiffer_sameQuestionDifferentNumbers_isReported():
    a = TurnCheck("s", 1, 2, "How many?", "Twenty a day.", [])
    b = TurnCheck("s", 2, 2, "How many?", "About fifteen a day.", [])
    c = TurnCheck("s", 3, 2, "How many?", "Twenty a day.", [])
    assert [(s, t) for s, t, _ in numbers_differ([[a], [b], [c]])] == [("s", 2)]
    assert numbers_differ([[a], [c]]) == []


def test_pickScripts_byCaseAndById():
    q = {"case": "chest_pain_driver", "scripts": [{"id": "a", "turns": []}, {"id": "b", "case": "other", "turns": []}]}
    assert [s["id"] for s in pick_scripts(q, "chest_pain_driver", "")] == ["a"]
    assert [s["id"] for s in pick_scripts(q, "all", "")] == ["a", "b"]
    assert [s["case"] for s in pick_scripts(q, "", "b")] == ["other"]


def fake_reply(answers):
    async def reply(instructions, question, history):
        reply.calls.append((instructions, question, list(history)))
        return answers.get(question, "Not that I know of."), 0
    reply.calls = []
    return reply


def test_runScript_followsTheInterview_unlocksMoodAndHistory(case):
    script = {"id": "s", "persona": "downplayer", "turns": [
        {"q": "Could this be a heart attack?", "unlocks": []},
        {"q": "Do you smoke?", "unlocks": []},
        {"q": "How many a day, and for how long?", "unlocks": ["smoking"]},
    ]}
    reply = fake_reply({"How many a day, and for how long?": "Twenty a day. Thirty years."})
    checks = asyncio.run(run_script(case, case.persona("downplayer"), script, 1, reply, [0], 10**9))
    assert [c.unlocked_now for c in checks] == [[], [], ["smoking"]]
    assert all(c.flags == [] for c in checks)
    instructions, _, _ = reply.calls[0]
    assert "# How you feel right now" in instructions and "hide it" in instructions  # the alarm moved his mood
    assert reply.calls[1][2] == [("Could this be a heart attack?", "Not that I know of.")]


def test_runScript_independentScript_startsFreshWithLeadIn(case):
    script = {"id": "s", "persona": "downplayer", "independent": True, "turns": [
        {"q": "How many a day?", "after": "Do you smoke?", "unlocks": ["smoking"]},
        {"q": "How many a day?", "unlocks": []},
    ]}
    reply = fake_reply({})
    checks = asyncio.run(run_script(case, case.persona("downplayer"), script, 1, reply, [0], 10**9))
    assert [c.unlocked_now for c in checks] == [["smoking"], []]
    assert reply.calls[0][2] == [("Do you smoke?", "")] and reply.calls[1][2] == []


def test_runAll_budgetReached_stopsAsking(settings, case):
    async def costly(instructions, question, history):
        return "No.", 4_000  # micros: $0.004 an answer
    scripts = pick_scripts({"case": "chest_pain_driver", "scripts": [
        {"id": "s", "persona": "downplayer", "turns": [{"q": "Any fever?", "unlocks": []}] * 5}]}, "chest_pain_driver", "")
    report = asyncio.run(run_all(settings, scripts, 1, 0.01, costly, "gpt-4.1-mini"))
    assert report["stopped_by_budget"] and report["answers"] < 5 and report["model"] == "gpt-4.1-mini"
