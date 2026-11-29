"""Mood engine: the way the student talks moves the patient's anxiety and irritation."""

from app.controller import ControllerSession
from app.mood import LEVEL_MAX, Mood, MoodEngine, with_rhythm
from app.prompt import build_instructions


def engine(case, persona="downplayer", greeted=True):
    """A mood engine past the opening: the student said hello, so later rules are tested on their own."""
    e = MoodEngine(case, case.persona(persona))
    if greeted:
        e.update("Hello.", 0)
        e.history.clear()
    return e


def kinds(change):
    return [s.kind for s in change.signals]


def test_baseline_downplayerAndAnxious_followHexaco(case):
    assert engine(case, "downplayer").mood == Mood(0, 0)
    assert engine(case, "anxious").mood == Mood(2, 0)


def test_update_alarmPhrase_raisesAnxiety(case):
    e = engine(case)
    change = e.update("Could this be a heart attack?", 1)
    assert kinds(change) == ["alarm"] and e.mood.anxiety == 1 and change.changed


def test_update_negatedAlarm_keepsAnxiety(case):
    e = engine(case)
    change = e.update("I don't think it's anything serious.", 1)
    assert "alarm" not in kinds(change) and e.mood.anxiety == 0


def test_update_heartburn_isNoAlarm(case):
    e = engine(case)
    assert "alarm" not in kinds(e.update("Do you get heartburn after meals?", 1))


def test_update_empathy_lowersAnxietyAndIrritation(case):
    e = engine(case, "anxious")
    e.mood = Mood(3, 2)
    change = e.update("That sounds really worrying for you.", 1)
    assert kinds(change) == ["empathy"] and e.mood == Mood(2, 1)


def test_update_jargon_raisesIrritation(case):
    e = engine(case)
    change = e.update("Have you had angina before?", 1)
    assert kinds(change) == ["jargon"] and e.mood.irritation == 1


def test_update_repeatedQuestion_raisesIrritation(case):
    e = engine(case)
    e.update("Can you tell me more about the tightness?", 1)
    change = e.update("Can you tell me more about the tightness?", 2)
    assert "repeat" in kinds(change) and e.mood.irritation == 1


def test_update_repeatLeadIn_raisesIrritationForMargaret():
    from pathlib import Path
    from app.cases import load_case

    case = load_case(Path(__file__).resolve().parents[2] / "cases", "cough_and_fever")
    e = engine(case, "stoic")
    question = "What temperature did you measure?"
    e.update(question, 1)
    e.update(question, 2)
    change = e.update("Asking again, what temperature did you measure?", 3)

    assert kinds(change) == ["repeat"]
    assert (change.before.irritation, change.after.irritation) == (1, 2)


def test_update_repeatMatching_stripsPriorLeadInButKeepsAgainInsideQuestion(case):
    e = engine(case)
    e.update("Let me ask again: has it returned?", 1)

    assert "repeat" not in kinds(e.update("Has it returned again?", 2))
    assert "repeat" in kinds(e.update("Has it returned?", 3))


def test_update_repeatFillerLeadIns_stillCountAsRepeat(case):
    e = engine(case)
    e.update("Have you had a temperature?", 1)

    assert "repeat" in kinds(e.update("So, sorry, have you had a temperature?", 2))
    assert "repeat" in kinds(e.update("Wait, what did you say? Have you had a temperature?", 3))


def test_confusion_hardMedicalTerm_makesPatientAskWhatItMeans(case):
    e = engine(case)
    e.update("Any dyspnoea or pleuritic pain?", 1)

    assert e.confusing_term() == "dyspnoea"
    assert "dyspnoea" in e.mood_section() and "confused" in e.mood_note()
    e.update("Do you get short of breath?", 2)
    assert e.confusing_term() == "" and "confused" not in e.mood_section()


def test_confusion_wordPatientKnows_staysCalm(case):
    e = engine(case)
    e.update("Is it a chronic cough?", 1)

    assert e.confusing_term() == ""


def test_update_manySignals_moveOneStepAtMost(case):
    e = engine(case)
    e.update("Is it your heart? Have you had angina?", 1)
    change = e.update("Is it your heart? Have you had angina?", 2)
    assert set(kinds(change)) == {"alarm", "jargon", "repeat"}
    assert change.after.anxiety - change.before.anxiety == 1
    assert change.after.irritation - change.before.irritation == 1


def test_update_manyAlarms_stayAtMaximum(case):
    e = engine(case)
    for turn in range(1, 8):
        e.update(f"This could be serious, maybe a heart attack, turn {turn}.", turn)
    assert e.mood.anxiety == LEVEL_MAX


def test_update_calmTurns_driftBackToBaseline(case):
    e = engine(case, "anxious")  # high emotionality: worry settles after three calm questions
    e.update("Could this be a heart attack?", 1)
    e.update("Do you smoke?", 2)
    e.update("How many a day?", 3)
    assert e.mood.anxiety == 3
    change = e.update("Since when?", 4)
    assert e.mood.anxiety == 2 and change.signals == []


def test_update_temperament_stoicSettlesFastGrudgeHolderSlowly():
    from pathlib import Path
    from app.cases import load_case

    c = load_case(Path(__file__).resolve().parents[2] / "cases", "cough_and_fever")
    stoic, brave_face = engine(c, "stoic"), engine(c, "brave_face")
    assert (stoic.settle_turns.anxiety, stoic.settle_turns.irritation) == (1, 1)  # low emotionality, high agreeableness
    assert brave_face.settle_turns.irritation == 3  # low agreeableness: holds a grudge
    for e in (stoic, brave_face):
        e.mood = Mood(2, 2)
        e.update("Do you smoke?", 1)
    assert stoic.mood == Mood(1, 1)  # one calm question is enough
    assert brave_face.mood.irritation == 2
    brave_face.update("How many a day?", 2)
    brave_face.update("Since when?", 3)
    assert brave_face.mood.irritation == 1


def test_update_empathyFactUnlocked_opensPatient(case):
    e = engine(case)
    change = e.update("That sounds worrying. What are you most concerned about?", 1, [case.fact("concern")])
    assert "opened" in kinds(change) and e.mood.opened
    assert "speak slowly and quietly" in e.delivery_line()


def test_deliveryLine_sameMood_differsByPersona(case):
    downplayer, anxious = engine(case, "downplayer"), engine(case, "anxious")
    downplayer.mood = anxious.mood = Mood(2, 0)
    assert "hide" in downplayer.delivery_line()
    assert "hide" not in anxious.delivery_line()
    assert "never read these notes out" in anxious.delivery_line()


def test_buildInstructions_moodSection_comesLast(case):
    e = engine(case)
    text = build_instructions(case, case.persona("downplayer"), "controller", mood_section=e.mood_section())
    assert text.rstrip().split("\n\n")[-1].startswith("# How you feel right now")
    assert "# How you feel right now" not in build_instructions(case, case.persona("downplayer"), "controller")


def ask(cs, item, text):
    out = cs.handle({"type": "input_audio_buffer.committed", "item_id": item})
    return out + cs.handle({"type": "conversation.item.input_audio_transcription.completed",
                            "item_id": item, "transcript": text})


def test_controller_moodChange_sendsPrivateNoteAndLogsIt(case):
    logs = []
    cs = ControllerSession(case, case.persona("downplayer"), log=lambda kind, **f: logs.append((kind, f)))
    out = ask(cs, "u1", "Could this be a heart attack?")
    notes = [e for e in out if e["type"] == "conversation.item.create"]
    assert [e["type"] for e in out][-1] == "response.create"
    assert any("How you feel now" in n["item"]["content"][0]["text"] for n in notes)
    kind, rec = logs[-1]
    assert kind == "controller" and rec["mood"]["after"]["anxiety"] == 1
    assert rec["mood"]["signals"][0]["quote"] == "heart attack"


def test_controller_noMoodChange_sendsNoMoodNote(case):
    cs = ControllerSession(case, case.persona("downplayer"))
    out = ask(cs, "u1", "Hello, do you smoke?")
    assert [e["type"] for e in out] == ["response.create"]


def test_controller_instructionsDelivery_carriesMoodSection(case):
    cs = ControllerSession(case, case.persona("downplayer"), delivery="instructions")
    out = ask(cs, "u1", "Could this be a heart attack?")
    instructions = out[-1]["response"]["instructions"]
    assert "# How you feel right now" in instructions and "you hide it" in instructions


def test_update_ignoredCounterQuestion_anxiousGetsMoreAnxious(case):
    e = engine(case, "anxious")
    change = e.update("Do you drink alcohol?", 1, last_patient_reply="Is it bad, doctor?")
    assert kinds(change) == ["ignored"] and change.signals[0].quote == "Is it bad, doctor?"
    assert e.mood.anxiety == 3 and e.mood.irritation == 0


def test_update_ignoredCounterQuestion_downplayerGetsIrritated(case):
    e = engine(case)
    change = e.update("Do you drink alcohol?", 1, last_patient_reply="Angina? What's angina?")
    assert kinds(change) == ["ignored"] and e.mood == Mood(0, 1)


def test_update_counterQuestionAnswered_noIgnoredSignal(case):
    e = engine(case)
    for answer in ("Angina is chest pain when you exert yourself.", "Good question, we'll find out together."):
        assert "ignored" not in kinds(e.update(answer, 1, last_patient_reply="What's angina?"))


def test_update_empathyAfterCounterQuestion_noIgnoredSignal(case):
    e = engine(case, "anxious")
    change = e.update("That sounds worrying for you.", 1, last_patient_reply="Is it bad?")
    assert kinds(change) == ["empathy"]


def test_update_tagQuestion_isNoCounterQuestion(case):
    e = engine(case)
    assert "ignored" not in kinds(e.update("Do you smoke?", 1, last_patient_reply="It's the stairs, you know?"))


def test_controller_patientReplyTranscript_feedsIgnoredSignal(case):
    logs = []
    cs = ControllerSession(case, case.persona("downplayer"), log=lambda kind, **f: logs.append((kind, f)))
    ask(cs, "u1", "Have you had angina before?")
    cs.handle({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}})
    cs.handle({"type": "response.output_audio_transcript.done", "transcript": "Angina? What's that?"})
    cs.handle({"type": "response.done", "response": {"id": "r1", "status": "completed"}})
    ask(cs, "u2", "Do you drink alcohol?")
    signals = [s["kind"] for s in logs[-1][1]["mood"]["signals"]]
    assert "ignored" in signals and logs[-1][1]["mood"]["after"]["irritation"] == 2


def test_snapshot_afterAlarm_showsLevelAndTrigger(case):
    e = engine(case, "anxious")
    e.update("Could this be a heart attack?", 1)
    e.update("Do you smoke?", 2)  # no signal: the view keeps showing what last moved the mood
    snap = e.snapshot()
    assert (snap["anxiety"], snap["irritation"], snap["max"], snap["turn"]) == (3, 0, LEVEL_MAX, 1)
    assert snap["signals"] == [{"kind": "alarm", "quote": "heart attack"}]


def test_config_personas_carryTheirStartingMoodForTheSetupFace(settings, fake_openai):
    from fastapi.testclient import TestClient
    from app.main import create_app

    c = TestClient(create_app(settings, http_transport=fake_openai.transport()))
    case = next(x for x in c.get("/api/config").json()["cases"] if x["id"] == "chest_pain_driver")
    faces = {p["id"]: (p["mood_start"], p["styles"]) for p in case["personas"]}
    assert faces["anxious"] == ({"anxiety": 2, "irritation": 0}, {"anxiety": "open", "irritation": "polite"})
    assert faces["downplayer"][0] == {"anxiety": 0, "irritation": 0}


def test_snapshot_styles_tellTheFaceHowThePatientShowsIt(case):
    assert engine(case, "downplayer").snapshot()["styles"] == {"anxiety": "masking", "irritation": "sarcastic"}
    assert engine(case, "anxious").snapshot()["styles"] == {"anxiety": "open", "irritation": "polite"}


def test_moodEndpoint_controllerAndBaselineSessions_reportAvailability(settings, fake_openai):
    from fastapi.testclient import TestClient
    from app.main import create_app

    c = TestClient(create_app(settings, http_transport=fake_openai.transport()))
    sid = c.post("/api/session", params={"mode": "controller", "persona": "anxious"}, json={}).json()["sessionId"]
    r = c.get(f"/api/session/{sid}/mood")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["available"] is True and r.json()["anxiety"] == 2 and r.json()["signals"] == []
    base = c.post("/api/session", params={"mode": "prompt"}, json={}).json()["sessionId"]
    assert c.get(f"/api/session/{base}/mood").json() == {"available": False}
    assert c.get("/api/session/nope/mood").status_code == 404


SENTENCE = "Can you tell me when the pain in your chest started?"  # 11 words


def test_update_fasterThanOwnPace_countsAsRushed(case):
    e = engine(case, "anxious")
    e.update(SENTENCE, 1, speech_seconds=5.0)  # 2.2 words/s: sets his own pace
    e.update("And does anything make the tightness better or worse?", 2, speech_seconds=4.5)
    change = e.update("Does it spread to your arm or your jaw at all?", 3, speech_seconds=3.0)  # 3.7 words/s
    assert kinds(change) == ["rushed"] and change.signals[0].source == "voice"
    assert e.mood.anxiety == 3  # the worrier feels rushed


def test_update_rushedDownplayer_getsIrritatedNotAnxious(case):
    e = engine(case)
    change = e.update(SENTENCE, 1, speech_seconds=2.5)  # 4.4 words/s: fast even without his own pace
    assert kinds(change) == ["rushed"] and e.mood == Mood(0, 1)


def test_update_ownPaceOrUnknownDuration_noRushed(case):
    e = engine(case)
    for turn in range(1, 4):
        assert "rushed" not in kinds(e.update(SENTENCE, turn, speech_seconds=4.5))
    assert "rushed" not in kinds(e.update(SENTENCE, 4))  # no duration known
    assert "rushed" not in kinds(e.update("Do you smoke?", 5, speech_seconds=0.5))  # too short to judge


def test_update_shortQuestionSpokenFast_noRushed(case):
    e = engine(case)
    change = e.update("You mean you know what this is?", 1, speech_seconds=1.5)  # 7 words, 4.7 words/s
    assert "rushed" not in kinds(change)


def test_controller_audioOffsets_measureSpeechSeconds(case):
    logs = []
    cs = ControllerSession(case, case.persona("downplayer"), log=lambda kind, **f: logs.append((kind, f)))
    cs.handle({"type": "input_audio_buffer.speech_started", "item_id": "u1", "audio_start_ms": 1000})
    cs.handle({"type": "input_audio_buffer.speech_stopped", "item_id": "u1", "audio_end_ms": 3500})
    ask(cs, "u1", "Hello, " + SENTENCE)  # 12 words in 2.5 s
    signals = logs[-1][1]["mood"]["signals"]
    assert signals == [{"kind": "rushed", "source": "voice", "anxiety": 0, "irritation": 1,
                        "quote": "4.8 words/s", "criterion": "verbal expression"}]


def test_update_twoFillers_countsAsHesitant(case):
    e = engine(case, "anxious")
    change = e.update("Um, so, uh, does the pain spread anywhere?", 1)
    assert kinds(change) == ["hesitant"] and change.signals[0].quote == "um x2"
    assert e.mood.anxiety == 3  # an unsure doctor worries the worrier


def test_update_stutter_countsAsHesitant(case):
    e = engine(case)
    change = e.update("When did the the pain start?", 1)
    assert kinds(change) == ["hesitant"] and change.signals[0].quote == "the the" and e.mood == Mood(0, 1)


def test_update_oneFillerOrDoubledOnPurpose_noHesitant(case):
    e = engine(case)
    assert "hesitant" not in kinds(e.update("Um, when did it start?", 1))
    assert "hesitant" not in kinds(e.update("Is it very very painful on the stairs?", 2))


def test_update_muchSlowerThanOwnPace_countsAsHesitant(case):
    e = engine(case)
    e.update(SENTENCE, 1, speech_seconds=4.0)  # 2.75 words/s
    e.update(SENTENCE, 2, speech_seconds=4.0)
    change = e.update("Does anything make the tightness better or worse for you?", 3, speech_seconds=7.0)
    assert "hesitant" in kinds(change) and change.signals[-1].quote == "1.4 words/s"


def test_expressionOf_traits_pickHowFeelingsShow():
    from pathlib import Path
    from app.cases import load_case
    from app.mood import expression_of

    cases = Path(__file__).resolve().parents[2] / "cases"
    picks = {(c, p): expression_of(load_case(cases, c).persona(p)) for c, p in [
        ("chest_pain_driver", "downplayer"), ("chest_pain_driver", "anxious"), ("panic_episodes", "embarrassed"),
        ("panic_episodes", "jokey"), ("recurring_headaches", "organised"), ("burning_chest_after_meals", "irritable"),
    ]}
    assert picks == {
        ("chest_pain_driver", "downplayer"): ("masking", "sarcastic"),
        ("chest_pain_driver", "anxious"): ("open", "polite"),
        ("panic_episodes", "embarrassed"): ("withdrawn", "polite"),
        ("panic_episodes", "jokey"): ("joking", "guarded"),
        ("recurring_headaches", "organised"): ("composed", "polite"),
        ("burning_chest_after_meals", "irritable"): ("composed", "curt"),
    }


def test_deliveryLine_samePersonasSameMood_soundDifferentInEveryCase():
    from pathlib import Path
    from app.cases import list_cases

    for c in list_cases(Path(__file__).resolve().parents[2] / "cases"):
        lines = set()
        for p in c.personas:
            e = MoodEngine(c, p)
            e.mood = Mood(2, 2)
            lines.add(e.delivery_line())
        assert len(lines) == len(c.personas), c.id


def test_update_jokerIgnored_getsPutOffNotScared():
    from pathlib import Path
    from app.cases import load_case

    c = load_case(Path(__file__).resolve().parents[2] / "cases", "panic_episodes")
    e = MoodEngine(c, c.persona("jokey"))
    before = e.mood
    e.update("Do you drink coffee?", 1, last_patient_reply="Is it my heart, doctor?")
    assert e.mood.irritation == before.irritation + 1 and e.mood.anxiety == before.anxiety
    e.mood = Mood(2, 0)
    assert "jokes" in e.delivery_line()


def test_snapshot_expression_namesHowThePatientShowsIt(case):
    assert engine(case).snapshot()["expression"] == ["hides the worry and plays it down", "gets dry and sarcastic when put off"]


def test_update_firstQuestionWithoutGreeting_feelsNotTakenSeriously(case):
    downplayer, anxious = engine(case, greeted=False), engine(case, "anxious", greeted=False)
    change = downplayer.update("Do you smoke?", 1)
    assert kinds(change) == ["no_greeting"] and downplayer.mood == Mood(0, 1)
    anxious.update("Do you smoke?", 1)
    assert anxious.mood == Mood(3, 0)  # the worrier gets more worried instead


def test_update_greetingAloneFirst_thenIntroduction_givesRapportOnce(case):
    e = engine(case, "anxious", greeted=False)
    assert kinds(e.update("Hello.", 1)) == []
    change = e.update("I'm the student doctor today. What brings you in?", 2)
    assert kinds(change) == ["greeted"] and e.mood.anxiety == 1
    assert "greeted" not in kinds(e.update("Hi again, I'm still here.", 3))


def test_update_greetingInSecondQuestion_noPenalty(case):
    e = engine(case, greeted=False)
    e.update("Hello there.", 1)
    assert "no_greeting" not in kinds(e.update("Do you smoke?", 2))


def test_update_patientNameAndSummary_calmButCountLimited(case):
    e = engine(case, "anxious")
    e.mood = Mood(4, 4)
    assert kinds(e.update("Mr Holt, when did it start?", 1)) == ["name"]
    assert kinds(e.update("Gary, does it spread?", 2)) == []  # the name counts once
    assert kinds(e.update("So, to summarise, it's on the stairs.", 3)) == ["summary"]
    assert kinds(e.update("Let me recap what you said.", 4)) == ["summary"]
    assert kinds(e.update("To sum up again then.", 5)) == []  # the third summary no longer reassures
    assert e.mood == Mood(1, 0)  # high agreeableness: the irritation also settled in the calm turn


def test_turnPipeline_textModel_getsMoodSection(settings, monkeypatch):
    from tests.test_answer_engine import text_setup, turn, wav

    client, sid, _, _, texts = text_setup(settings, monkeypatch)
    turn(client, sid, wav(2.5))
    assert texts[0]["instructions"].rstrip().split("\n\n")[-1].startswith("# How you feel right now")


def test_update_cutInAfterSeconds_countsAsInterrupted(case):
    downplayer, anxious = engine(case), engine(case, "anxious")
    change = downplayer.update("Do you smoke?", 1, heard_ms=2400)
    assert kinds(change) == ["interrupted"] and change.signals[0].quote == "after 2.4 s"
    assert downplayer.mood == Mood(0, 1)  # cut off after three words: she gets angry
    start = anxious.mood
    anxious.update("Do you smoke?", 1, heard_ms=2400)
    assert anxious.mood == Mood(start.anxiety, start.irritation + 1)  # the worrier too


def test_update_bothStartAtOnceOrNotCutOff_noInterrupted(case):
    e = engine(case)
    assert "interrupted" not in kinds(e.update("Do you smoke?", 1, heard_ms=1100))  # fewer than three words said
    assert "interrupted" in kinds(engine(case).update("Do you smoke?", 1, heard_ms=1200))  # three words
    assert "interrupted" not in kinds(e.update("Do you drink?", 2))


def interrupted_after(cs, heard_ms, cut="truncated"):
    """The patient answers the greeting, then the student speaks while the reply plays."""
    ask(cs, "u1", "Hello, I'm the student doctor today.")
    cs.handle({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}})
    cs.handle({"type": "response.done", "response": {"id": "r1", "status": "completed" if cut == "truncated" else "cancelled"}})
    if cut == "truncated":
        cs.handle({"type": "conversation.item.truncated", "item_id": "a1", "audio_end_ms": heard_ms})


def test_controller_studentCutsIn_logsInterrupted(case):
    logs = []
    cs = ControllerSession(case, case.persona("downplayer"), log=lambda kind, **f: logs.append((kind, f)))
    interrupted_after(cs, 3000)
    ask(cs, "u2", "Does the pain spread anywhere?")
    kind, rec = logs[-1]
    assert kind == "controller" and [s["kind"] for s in rec["mood"]["signals"]] == ["interrupted"]
    ask(cs, "u3", "Do you smoke?")  # the next question did not cut in
    assert "interrupted" not in [s["kind"] for s in logs[-1][1]["mood"]["signals"]]


def test_controller_cancelledBeforePlayingOrNoiseCutIn_noInterrupted(case):
    logs = []
    cs = ControllerSession(case, case.persona("downplayer"), log=lambda kind, **f: logs.append((kind, f)))
    interrupted_after(cs, 0, cut="cancelled")  # he hadn't started speaking: the student only went on
    ask(cs, "u2", "Does the pain spread anywhere?")
    assert "interrupted" not in [s["kind"] for s in logs[-1][1]["mood"]["signals"]]

    cs = ControllerSession(case, case.persona("downplayer"), log=lambda kind, **f: logs.append((kind, f)))
    interrupted_after(cs, 3000)
    ask(cs, "u2", "Mhm.")  # a back-channel sound: he finishes his sentence, nobody cut in
    cs.handle({"type": "response.created", "response": {"id": "r2", "metadata": {"source": "controller", "reason": "resume"}}})
    cs.handle({"type": "response.done", "response": {"id": "r2", "status": "completed"}})
    ask(cs, "u3", "Does the pain spread anywhere?")
    assert "interrupted" not in [s["kind"] for s in logs[-1][1]["mood"]["signals"]]


def test_voiceLine_calmAnxiousAndIrritated_soundDifferent(case):
    calm = engine(case, "anxious")
    calm.mood = Mood(0, 0)
    assert "Relaxed and natural" in calm.voice_line()
    calm.mood = Mood(3, 0)
    assert "breathy" in calm.voice_line()  # the worrier shows it
    downplayer = engine(case)
    downplayer.mood = Mood(0, 2)
    line = downplayer.voice_line()
    assert "sarcastic" in line and "Relaxed" not in line  # calm would contradict the irritation
    assert "Nooo?" in line and line.endswith("a raised voice are fine when annoyed.")


def test_voiceLine_everyStyleAndLevel_hasWording():
    from app.mood import VOICE_ANXIETY, VOICE_IRRITATION

    assert all(len(levels) == LEVEL_MAX + 1 and all(levels) for levels in VOICE_ANXIETY.values())
    assert all(len(levels) == LEVEL_MAX + 1 and all(levels[1:]) for levels in VOICE_IRRITATION.values())


def test_voiceLine_irritatedPersonas_soundAnnoyedInTheirOwnWay(case):
    downplayer, anxious = engine(case), engine(case, "anxious")
    downplayer.mood = anxious.mood = Mood(0, 3)
    assert "sigh" in downplayer.voice_line() and "drawn-out" in downplayer.voice_line()  # sarcastic
    assert "sigh" in anxious.voice_line() and "polite" in anxious.voice_line().lower()  # polite


def test_turnPipeline_speech_soundsLikeTheMoodAfterTheQuestion(settings, monkeypatch):
    from tests.test_answer_engine import text_setup, turn, wav

    client, sid, provider, speech, _ = text_setup(settings, monkeypatch)
    provider.question = "Could this be a heart attack?"  # an alarm without a greeting moves the mood
    turn(client, sid, wav(2.5))
    style = speech.requests[0]["instructions"]
    assert "Margaret Ellis" in style and "Right now you sound:" in style
    mood = client.get(f"/api/session/{sid}/mood").json()
    assert mood["anxiety"] > mood["baseline"]["anxiety"]


def test_update_sensitiveTopicOutOfTheBlue_putsPatientOff(case):
    downplayer, anxious = engine(case), engine(case, "anxious")
    change = downplayer.update("Are you sexually active?", 1)
    assert kinds(change) == ["abrupt_topic"] and change.signals[0].quote == "sexual health"
    assert downplayer.mood == Mood(0, 1) and change.signals[0].criterion == "structure"
    anxious.update("Have you ever used cocaine?", 1)
    assert anxious.mood == Mood(3, 0)


def test_update_sensitiveTopicSignposted_noAbruptTopic(case):
    e = engine(case)
    assert kinds(e.update("I'd like to ask some personal questions, is that okay? Are you sexually active?", 1)) == []
    e = engine(case)
    e.update("I ask all my patients some routine questions about their lifestyle.", 1)
    assert "abrupt_topic" not in kinds(e.update("Do you use any recreational drugs?", 2))


def test_update_followUpOrPatientRaisedIt_noAbruptTopic(case):
    e = engine(case)
    assert kinds(e.update("Have you been feeling depressed lately?", 1)) == ["abrupt_topic"]
    assert "abrupt_topic" not in kinds(e.update("How long have you felt depressed?", 2))
    e = engine(case)
    reply = "Honestly, I've been a bit depressed since the divorce."
    assert "abrupt_topic" not in kinds(e.update("Tell me more about feeling depressed.", 1, last_patient_reply=reply))


def test_update_everydayWords_noSensitiveTopic(case):
    e = engine(case)
    for i, q in enumerate(["Do you live with your partner?", "What tablets do you take?", "Do you drink alcohol?"]):
        assert "abrupt_topic" not in kinds(e.update(q, i + 1))


# --- found in the first listening test ------------------------------------------------------------

def test_ignoredQuestion_patientOnlyInvitesTheNextQuestion_notIgnored(case):
    e = engine(case, "anxious")
    change = e.update("What brings you in today, Mr Holt?", 1,
                      last_patient_reply="Morning. Yeah, that's fine. What do you want to know?")
    assert kinds(change) == ["name"] and e.mood == Mood(1, 0)


def test_ignoredQuestion_patientDidNotCatchTheQuestion_notIgnored(case):
    e = engine(case)
    for reply in ("Have I ever had what, doctor?", "Sorry, what?", "What do you mean by that?"):
        assert e._detector.ignored_question("Angina.", reply) == ""
    assert e._detector.ignored_question("Do you smoke?", "Is this something I should worry about?") != ""


def test_update_askingAboutHisWorries_calmsAndAnswersHisQuestion(case):
    e = engine(case, "anxious")
    change = e.update("What are you most concerned about?", 1, last_patient_reply="It's my chest. Is it bad, doctor?")
    assert kinds(change) == ["ice"] and e.mood == Mood(1, 0)


def test_update_worrierAtHighAnxiety_getsFrustratedNotMoreScared(case):
    e = engine(case, "anxious")
    e.mood = Mood(3, 0)
    e.update("Do you smoke?", 1, last_patient_reply="Is it bad, doctor?")
    assert e.mood == Mood(3, 1)
    e.update("Could this be a heart attack?", 2)  # a real fright still frightens him
    assert e.mood.anxiety == 4


def test_update_rapportAlone_calmsAWorrierOnlyAStepBelowBaseline(case):
    e = engine(case, "anxious")  # baseline anxiety 2
    for i, q in enumerate(["What brings you in today, Mr Holt?", "So to sum up, chest tightness?",
                           "To sum up, four days?"]):
        e.update(q, i + 1)
    assert e.mood.anxiety == 1


def test_update_sameQuestionMuchLater_stillCountsAsRepeat(case):
    e = engine(case)
    e.update("Okay, do you have chest pain?", 1)
    for i, q in enumerate(["Since when?", "Where exactly?", "Does it come and go?", "Do you smoke?", "Do you drink?"]):
        e.update(q, i + 2)
    assert "repeat" in kinds(e.update("Do do you have chest pain?", 7))


def seen(seconds=6.0, looking=0.9, turned_away_s=0.0, nods=0, leaning=0.0):
    from app.mood import Nonverbal

    return Nonverbal(seconds, looking, turned_away_s, nods, leaning)


def test_update_lookedAwayWhileWorriedPatientSpoke_raisesAnxiety(case):
    e = engine(case, "anxious")  # anxiety 2: every answer matters to her
    assert e.observe(seen(looking=0.2)) is True
    change = e.update("Do you smoke?", 1)
    assert kinds(change) == ["looked_away"] and e.mood.anxiety == 3
    s = change.signals[0]
    assert (s.source, s.criterion, s.quote) == ("video", "nonverbal expression", "eye contact 20%")


def test_observe_worrierCalmedByGreeting_answerStillMatters(case):
    e = engine(case, "anxious", greeted=False)
    e.update("Hello, I'm Steffi, a medical student. What brings you in?", 1)
    assert e.mood.anxiety == 1 and e.observe(seen(looking=0.2)) is True
    assert "looked_away" in kinds(e.update("When did the pain start?", 2))


def test_update_lookedAwayDuringSmallTalk_noSignal(case):
    e = engine(case, "downplayer")  # calm, and the last answer was nothing that worries him
    assert e.observe(seen(looking=0.1)) is False
    assert kinds(e.update("Do you smoke?", 1)) == []


def test_update_lookedAwayAfterAlarmingQuestion_countsForCalmPatient(case):
    e = engine(case, "downplayer")
    e.update("Could this be a heart attack?", 1)
    e.observe(seen(looking=0.1))
    assert "looked_away" in kinds(e.update("Do you smoke?", 2))


def test_update_turnedAway_putsDownplayerOff(case):
    e = engine(case, "downplayer")
    e.observe(seen(looking=0.5, turned_away_s=3.0))
    change = e.update("Do you smoke?", 1)
    assert kinds(change) == ["turned_away"] and e.mood.irritation == 1 and e.mood.anxiety == 0


def test_update_noddedWhileWorriedPatientSpoke_calms(case):
    e = engine(case, "anxious")
    e.observe(seen(looking=0.8, nods=2))
    change = e.update("Do you smoke?", 1)
    assert kinds(change) == ["nodded"] and change.signals[0].quote == "nodded x2" and e.mood.anxiety == 1


def test_update_shortAnswer_noBodyLanguageSignal(case):
    e = engine(case, "anxious")
    e.observe(seen(seconds=1.0, looking=0.0))
    assert kinds(e.update("Do you smoke?", 1)) == []


def test_update_reportCountsOnlyWithTheNextQuestion(case):
    e = engine(case, "anxious")
    e.observe(seen(looking=0.2))
    e.update("Do you smoke?", 1)
    assert "looked_away" not in kinds(e.update("Do you drink alcohol?", 2))


def test_observe_twoReportsBeforeNextQuestion_merged(case):
    e = engine(case, "anxious")
    e.observe(seen(seconds=2.0, looking=1.0))
    e.observe(seen(seconds=6.0, looking=0.0))  # 25% over both
    change = e.update("Do you smoke?", 1)
    assert kinds(change) == ["looked_away"] and change.signals[0].quote == "eye contact 25%"


def test_nonverbalEndpoint_reportsMoveTheMoodAndBadOnesAreRejected(settings, fake_openai):
    from fastapi.testclient import TestClient
    from app.main import create_app

    c = TestClient(create_app(settings, http_transport=fake_openai.transport()))
    sid = c.post("/api/session", params={"mode": "controller", "persona": "anxious"}, json={}).json()["sessionId"]
    good = {"seconds": 6.0, "looking": 0.2, "turned_away_s": 0.0, "nods": 0, "leaning": 0.1}
    assert c.post(f"/api/session/{sid}/nonverbal", json=good).json() == {"available": True}
    for bad in ({**good, "looking": 1.5}, {**good, "nods": "2"}, {**good, "turned_away_s": 9.0}, {"seconds": 6.0}, [1]):
        assert c.post(f"/api/session/{sid}/nonverbal", json=bad).status_code == 400
    assert c.post("/api/session/nope/nonverbal", json=good).status_code == 404
    base = c.post("/api/session", params={"mode": "prompt"}, json={}).json()["sessionId"]
    assert c.post(f"/api/session/{base}/nonverbal", json=good).json() == {"available": False}


def test_with_rhythm_severalSentences_addsAfterthoughtNote():
    style = "Relaxed."
    assert with_rhythm(style, "Oh, a good while now. Since spring, I think. And it's worse on the stairs.") != style
    assert "Oh, and" in with_rhythm(style, "It started in spring, maybe April. My wife noticed it first, actually.")


def test_with_rhythm_oneSentenceOrVeryShort_keepsStyleSoStoredClipsStayValid():
    assert with_rhythm("Relaxed.", "It started in spring, maybe April, when I was walking up the hill.") == "Relaxed."
    assert with_rhythm("Relaxed.", "No. Never.") == "Relaxed."
