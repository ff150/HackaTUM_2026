"""Question in -> approved answer out, spoken with TTS in the persona's voice (turn pipeline).

The engine is a fake (the real one needs Qdrant and a 315 MB gate model); the HTTP calls to OpenAI are
mocked. What is tested: routing (hit / miss / no bank / noise / TTS failure), what the browser gets
back, what the budget charges, what the engine is told, and that the shipped banks agree with the case.
"""

import base64
import io
import json
import re
import wave
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app import answer_engine, feedback, paid_voice, pricing
from app.answer_engine import EngineAnswer, FactTag, bank_ids, bank_patient_id, bank_verdict, conversation, load_fact_tags
from app.cases import load_case
from app.config import REPO_DIR
from app.controller import ControllerSession
from app.main import create_app
from app.prompt import full_answer

from .conftest import with_
from .test_budget import SPEECH, Provider, start, turn, wav

CASE = "cough_and_fever"
BANKS = answer_engine.ENGINE_DIR / "data" / "cases"
PERSONAS = ("stoic", "chatty", "brave_face")


def test_spoken_bank_answer_preserves_the_information_and_skips_hesitations():
    assert answer_engine.bank_spoken_text("Hmm... Let me think, dear... about five days ago, I'd say.") == "About five days ago, I'd say."
    assert answer_engine.bank_spoken_text("Well into the afternoon, I felt fine.") == "Well into the afternoon, I felt fine."


class FakeEngine:
    def __init__(self, answers: dict[str, EngineAnswer | None] | None = None, banks: set[str] | None = None):
        self.answers = answers or {}
        self.banks = {f"{CASE}_{p}" for p in PERSONAS} if banks is None else banks
        self.calls: list[tuple[str, str, str, list]] = []
        self.generated: dict[str, str] = {}

    def has_bank(self, patient_id):
        return patient_id in self.banks

    def answer(self, session_id, patient_id, question, history):
        self.calls.append((session_id, patient_id, question, history))
        return self.answers.get(question)

    def generated_answer(self, point_id):
        return self.generated.get(point_id)

    def remember_generated(self, patient_id, point_id, question, answer):
        self.generated[point_id] = answer
        return True


def hit(text="Five days now.", entry="qa_cough_duration"):
    return EngineAnswer(text, entry, 0.97, {"phase3": 12.5})


class Speech:
    """Mocks /v1/audio/speech (recording it, failing on demand) next to test_budget.Provider's transcription and text model."""

    def __init__(self, provider: Provider, status: int = 200):
        self.provider, self.status, self.requests = provider, status, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/v1/audio/speech":
            return self.provider.handler(request)
        assert request.headers["authorization"] == "Bearer sk-test"
        self.requests.append(json.loads(request.content))
        if self.status >= 400:
            return httpx.Response(self.status, json={"error": {"message": "nope"}})
        return httpx.Response(200, content=SPEECH, headers={"content-type": "audio/pcm"})


def setup(settings, monkeypatch, engine, persona="chatty", question="How long have you had the cough?", status=200):
    provider = Provider(monkeypatch)
    provider.question = question
    speech = Speech(provider, status)
    client = TestClient(create_app(settings, httpx.MockTransport(speech.handler), engine=engine))
    sid = start(client, mode="controller", case=CASE, persona=persona)
    return client, sid, provider, speech


def log_of(settings, sid):
    return [json.loads(line) for line in (settings.log_dir / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines()]


def by_type(result, kind):
    return [e for e in result["events"] if e["type"] == kind]


def test_medical_miss_is_saved_and_speaks_from_qdrant_on_repeat(settings, monkeypatch):
    engine = FakeEngine(banks=set())
    client, sid, provider, speech = setup(settings, monkeypatch, engine, question="Okay, do you drink any alcohol?")
    case = load_case(settings.cases_dir, CASE)
    provider.answer = full_answer(case.fact("alcohol"), case.persona("chatty"))

    first = turn(client, sid, wav(2.5)).json()
    assert by_type(first, "response.done")[0]["source"] == "llm_fallback"
    assert list(engine.generated.values()) == [provider.answer]
    assert provider.replies[0][1]["input"][-1]["content"] == "do you drink any alcohol?"
    repeat_sid = start(client, mode="controller", case=CASE, persona="chatty")
    provider.question = "DO YOU DRINK ANY ALCOHOL"
    second = turn(client, repeat_sid, wav(2.5)).json()
    assert by_type(second, "response.done")[0]["source"] == "vector_db"
    assert len(provider.replies) == 1
    assert [request["input"] for request in speech.requests] == [provider.answer, provider.answer]


@pytest.mark.parametrize(("follow_up", "resolved"), [
    ("Oh, that sounds worrying. Does it spread?", "Does the chest pain spread?"),
    ("Oh that sounds worrying does it spread?", "does the chest pain spread?"),
])
def test_empathic_follow_up_refers_to_recent_chest_pain(settings, monkeypatch, follow_up, resolved):
    patient = "chest_pain_driver"
    engine = FakeEngine(banks={bank_patient_id(patient, "anxious")})
    client, _, provider, speech = setup(settings, monkeypatch, engine)
    sid = start(client, mode="controller", case=patient, persona="anxious")
    for question, reply in [
        ("How's your back pain?", "My back's fine."),
        ("Okay, do you have any pain?", "Yeah, in the chest."),
    ]:
        provider.question, provider.answer = question, reply
        assert turn(client, sid, wav(2.5)).json()["error"] is None

    provider.question = follow_up
    provider.answer = "Sometimes into my left arm."
    result = turn(client, sid, wav(2.5)).json()

    assert result["error"] is None
    assert by_type(result, "conversation.item.input_audio_transcription.completed")[0]["transcript"] == provider.question
    assert client.app.state.sessions.get(sid).controller.disclosure.empathy_shown
    assert engine.calls[-1][2] == resolved
    assert provider.replies[-1][1]["input"][-3:] == [
        {"role": "user", "content": "do you have any pain?"},
        {"role": "assistant", "content": "Yeah, in the chest."},
        {"role": "user", "content": resolved},
    ]
    assert speech.requests[-1]["input"] == provider.answer
    assert not engine.generated  # contextual answers must not become global answers to "Does it spread?"


def test_unverified_or_unrelated_replies_do_not_enter_the_bank(settings, monkeypatch):
    engine = FakeEngine()
    client, sid, provider, speech = setup(settings, monkeypatch, engine, question="Do you drink any alcohol?")
    provider.answer = "I drink three bottles a day."
    first = turn(client, sid, wav(2.5)).json()
    assert first["error"] is None and not engine.generated

    provider.question = "What's your favourite film?"
    provider.answer = "Oh, why do you ask? I don't watch many films."
    second = turn(client, sid, wav(2.5)).json()
    assert second["error"] is None and not engine.generated
    assert "sound briefly puzzled" in provider.replies[-1][1]["instructions"]
    provider.question = "What makes you cry?"
    third = turn(client, sid, wav(2.5)).json()
    assert by_type(third, "response.done")[0]["source"] == "patient_boundary"
    assert "I'd rather keep that private" in speech.requests[-1]["input"]
    assert len(provider.replies) == 2 and not engine.generated


def test_generated_points_survive_authored_ingest_and_reopening(tmp_path):
    qdrant = pytest.importorskip("qdrant_client")
    pytest.importorskip("fastembed")
    from patient_sim.phase3_retrieval.qdrant_store import COLLECTION, ingest

    class Encoders:
        def encode_docs(self, texts):
            return [([1.0] * 384, qdrant.models.SparseVector(indices=[1], values=[1.0])) for _ in texts]

    path = str(tmp_path / "qdrant")
    patient = bank_patient_id(CASE, "chatty")
    point = str(uuid4())
    client = qdrant.QdrantClient(path=path)
    try:
        engine = answer_engine.PatientSimEngine(SimpleNamespace(client=client, enc=Encoders()), None, set())
        with ThreadPoolExecutor() as workers:
            saved = workers.submit(engine.remember_generated, patient, point,
                                   "Do you drink any alcohol?", "A sherry at Christmas.")
            assert saved.result()
        ingest(client, Encoders(), patient, [{"entry_id": "qa_age", "canonical_question": "How old are you?",
                                             "pre_generated_answer": "I'm seventy."}])
    finally:
        client.close()
    client = qdrant.QdrantClient(path=path)
    try:
        engine = answer_engine.PatientSimEngine(SimpleNamespace(client=client), None, set())
        with ThreadPoolExecutor() as workers:
            assert workers.submit(engine.generated_answer, point).result() == "A sherry at Christmas."
        assert client.count(COLLECTION, exact=True).count == 2
    finally:
        client.close()


# --- a hit -------------------------------------------------------------------------------------------------


def test_hit_is_spoken_with_tts_and_the_realtime_model_is_not_called(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit("Five days now, dear, give or take.")})
    client, sid, provider, speech = setup(settings, monkeypatch, engine)
    result = turn(client, sid, wav(2.5)).json()

    assert result["error"] is None
    assert provider.replies == []  # no Realtime call
    assert [e["type"] for e in result["events"]] == [
        "conversation.item.input_audio_transcription.completed", "response.created",
        "response.output_item.added", "response.output_audio_transcript.done", "response.done"]
    assert by_type(result, "response.output_audio_transcript.done")[0]["transcript"] == "Five days now, dear, give or take."
    done = by_type(result, "response.done")[0]
    assert done["source"] == "vector_db" and done["matched_entry_id"] == "qa_cough_duration" and done["response"]["status"] == "completed"
    # the browser plays this like any other reply: a 24 kHz mono WAV with the TTS samples
    with wave.open(io.BytesIO(base64.b64decode(result["audio"]))) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 24_000)
        assert audio.readframes(audio.getnframes()) == SPEECH


def test_tts_uses_the_personas_voice_and_text(settings, monkeypatch):
    persona = load_case(REPO_DIR / "cases", CASE).persona("chatty")
    engine = FakeEngine({"How long have you had the cough?": hit("Five days now, dear.")})
    client, sid, _, speech = setup(settings, monkeypatch, engine, persona="chatty")
    turn(client, sid, wav(2.5))
    (request,) = speech.requests
    assert request["voice"] == persona.voice == "shimmer"
    assert request["input"] == "Five days now, dear."
    assert request["model"] == "gpt-4o-mini-tts" and request["response_format"] == "pcm"
    assert "Margaret Ellis" in request["instructions"] and persona.speaking_style in request["instructions"]


@pytest.mark.parametrize("persona,voice", [("stoic", "sage"), ("chatty", "shimmer"), ("brave_face", "coral")])
def test_every_persona_gets_its_own_bank_and_voice(settings, monkeypatch, persona, voice):
    engine = FakeEngine({"How long have you had the cough?": hit()})
    client, sid, _, speech = setup(settings, monkeypatch, engine, persona=persona)
    turn(client, sid, wav(2.5))
    assert engine.calls[0][1] == f"{CASE}_{persona}" == bank_patient_id(CASE, persona)
    assert speech.requests[0]["voice"] == voice


def test_voice_override_from_the_env_wins(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit()})
    provider = Provider(monkeypatch)
    provider.question = "How long have you had the cough?"
    speech = Speech(provider)
    client = TestClient(create_app(with_(settings, voice="marin"), httpx.MockTransport(speech.handler), engine=engine))
    turn(client, start(client, mode="controller", case=CASE, persona="chatty"), wav(2.5))
    assert speech.requests[0]["voice"] == "marin"


def test_a_hit_is_billed_as_transcription_plus_tts_and_the_reply_reservation_is_released(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit()})
    client, sid, _, _ = setup(settings, monkeypatch, engine)
    result = turn(client, sid, wav(2.5)).json()
    tts = pricing.tts_micros("gpt-4o-mini-tts", Decimal(1))  # one second of audio, rounded up
    stt = result["events"][0]["usd"]
    assert by_type(result, "response.done")[0]["usd"] == tts / 1_000_000 == 0.00025
    budget = result["budget"]
    assert budget["pending_usd"] == 0  # nothing left held: the Realtime reply was never needed
    assert budget["spent_usd"] == pytest.approx(stt + tts / 1_000_000)


def test_a_hit_is_logged_and_remembered(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit("Five days now.")})
    client, sid, _, _ = setup(settings, monkeypatch, engine)
    turn(client, sid, wav(2.5))
    records = log_of(settings, sid)
    patient = [r for r in records if r["kind"] == "utterance" and r["who"] == "patient"][-1]
    assert (patient["text"], patient["source"], patient["entry_id"]) == ("Five days now.", "vector_db", "qa_cough_duration")
    timing = [r for r in records if r["kind"] == "server_timing"][-1]
    assert timing["source"] == "vector_db" and timing["matched_entry_id"] == "qa_cough_duration"
    assert {"stt_ms", "engine_ms", "tts_ms", "server_ms"} <= set(timing)
    assert client.app.state.sessions.get(sid).history == [("How long have you had the cough?", "Five days now.")]


def test_the_next_question_sees_the_conversation_so_far(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit("Five days now.")})
    client, sid, provider, _ = setup(settings, monkeypatch, engine)
    turn(client, sid, wav(2.5))
    provider.question = "Is it getting worse?"
    turn(client, sid, wav(2.5))
    assert engine.calls[1][3] == [("How long have you had the cough?", "Five days now.")]
    assert conversation(engine.calls[1][3]) == [
        {"role": "student", "text": "How long have you had the cough?"}, {"role": "patient", "text": "Five days now."}]


def test_the_disclosure_controller_still_tracks_a_banked_turn(settings, monkeypatch):
    engine = FakeEngine({"How long did you smoke for?": hit("About thirty years.", "qa_smoking_duration")})
    client, sid, _, speech = setup(settings, monkeypatch, engine, persona="stoic", question="How long did you smoke for?")
    turn(client, sid, wav(2.5))
    controller = client.app.state.sessions.get(sid).controller
    assert len(speech.requests) == 1
    assert "smoking" in controller.unlocked  # a later Realtime fallback must not contradict what was said
    assert controller.last_patient_reply == "About thirty years."
    assert controller.response_active is False


# --- a miss, and everything that must not reach the engine ---------------------------------------------------------


def test_a_miss_goes_to_the_text_model_and_is_spoken(settings, monkeypatch):
    engine = FakeEngine({})  # every question misses
    client, sid, provider, speech = setup(settings, monkeypatch, engine)
    result = turn(client, sid, wav(2.5)).json()
    assert len(provider.replies) == 1 and [r["input"] for r in speech.requests] == ["Sometimes it does."]
    assert by_type(result, "response.output_audio_transcript.done")[0]["transcript"] == "Sometimes it does."
    assert result["audio"] and result["error"] is None
    assert [r["kind"] for r in log_of(settings, sid) if r["kind"] == "engine_miss"] == ["engine_miss"]
    timing = [r for r in log_of(settings, sid) if r["kind"] == "server_timing"][-1]
    assert {"engine_ms", "generate_ms", "tts_ms"} <= set(timing) and timing["source"] == "llm_fallback"


def test_no_bank_for_this_persona_means_the_engine_is_not_asked(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit()}, banks={"someone_else"})
    client, sid, provider, speech = setup(settings, monkeypatch, engine)
    turn(client, sid, wav(2.5))
    assert engine.calls == [] and len(provider.replies) == 1 and len(speech.requests) == 1


def test_noise_never_reaches_the_engine(settings, monkeypatch):
    engine = FakeEngine({"Mm-hmm": hit()})
    client, sid, provider, speech = setup(settings, monkeypatch, engine, question="Mm-hmm")
    result = turn(client, sid, wav(1.0)).json()
    assert engine.calls == [] and provider.replies == [] and speech.requests == []
    assert result["events"][0]["ignored"] is True


def test_without_an_engine_nothing_changes(settings, monkeypatch):
    provider = Provider(monkeypatch)
    speech = Speech(provider)
    client = TestClient(create_app(settings, httpx.MockTransport(speech.handler)))  # ANSWER_ENGINE off
    result = turn(client, start(client, mode="controller"), wav(2.5)).json()
    assert len(provider.replies) == 1 and len(speech.requests) == 1 and result["error"] is None


# --- TTS trouble is reported (the turn pipeline has no other voice), and its hold follows the outcome ---------------


def test_a_failing_tts_is_reported_and_keeps_its_hold(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit()})
    client, sid, provider, _ = setup(settings, monkeypatch, engine, status=500)
    result = turn(client, sid, wav(2.5)).json()
    assert provider.replies == [] and result["error"] == "The patient reply could not be completed." and result["audio"] is None
    assert any(r["kind"] == "turn_error" and r["step"] == "speech" for r in log_of(settings, sid))
    # the unknown outcome of the failed TTS call keeps its hold; the text model's was never needed
    assert result["budget"]["pending_usd"] == pytest.approx(pricing.tts_reservation("gpt-4o-mini-tts") / 1_000_000)
    assert client.app.state.sessions.get(sid).history == []  # nothing was said


def test_a_refused_tts_request_releases_its_hold(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit()})
    client, sid, provider, _ = setup(settings, monkeypatch, engine, status=400)
    result = turn(client, sid, wav(2.5)).json()
    assert result["error"] and result["budget"]["pending_usd"] == 0


def test_a_replay_of_the_same_turn_is_not_charged_twice(settings, monkeypatch):
    engine = FakeEngine({"How long have you had the cough?": hit()})
    client, sid, _, speech = setup(settings, monkeypatch, engine)
    turn_id = uuid4()
    assert turn(client, sid, wav(2.5), turn_id).status_code == 200
    assert turn(client, sid, wav(2.5), turn_id).status_code == 409
    assert len(speech.requests) == 1


# --- pieces ------------------------------------------------------------------------------------------------------


def test_tts_pricing_rounds_seconds_up_and_never_undercharges():
    assert pricing.tts_micros("gpt-4o-mini-tts", Decimal("0.2")) == 250  # 1 s of $0.015 / min
    assert pricing.tts_micros("gpt-4o-mini-tts", Decimal("61")) == 15_250
    assert pricing.tts_micros("unknown-model", Decimal(60)) == 15_000  # dearest known rate
    assert pricing.tts_reservation("gpt-4o-mini-tts") >= pricing.tts_micros("gpt-4o-mini-tts", Decimal(pricing.TTS_MAX_SECONDS))


async def test_speak_returns_a_24khz_wav_and_its_length():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, content=SPEECH * 2)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        from app.config import Settings
        audio, seconds = await paid_voice.speak(client, Settings(openai_api_key="sk-test"), "Hello.", "sage", "Calm.")
    assert seconds == 2 and seen["voice"] == "sage" and seen["input"] == "Hello."
    with wave.open(io.BytesIO(base64.b64decode(audio))) as wav_file:
        assert wav_file.getframerate() == 24_000 and wav_file.getnframes() == 48_000


async def test_speak_refuses_empty_or_overlong_text():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=SPEECH))) as client:
        from app.config import Settings
        for text in ("", "   ", "x" * (pricing.TTS_MAX_CHARS + 1)):
            with pytest.raises(ValueError):
                await paid_voice.speak(client, Settings(openai_api_key="sk-test"), text, "sage", "")


def test_the_banks_on_disk_are_found():
    assert {f"{CASE}_{p}" for p in PERSONAS} <= bank_ids(BANKS)


# --- the shipped banks agree with the case --------------------------------------------------------------------------

CASE_FILE = load_case(REPO_DIR / "cases", CASE)
# vague bank entry -> case fact: the answer must be that fact's `vague` line (stoic) or an evasive variant of it
VAGUE = {"qa_cough": "cough", "qa_phlegm": "phlegm", "qa_fever": "fever", "qa_chest_pain": "pleuritic", "qa_breathless": "breathless",
         "qa_tired_appetite": "tired_appetite", "qa_past_history": "past_history", "qa_medication": "medication",
         "qa_vaccines": "vaccines", "qa_smoking_status": "smoking", "qa_alcohol": "alcohol", "qa_allergies": "allergies",
         "qa_home_manage": "home_support", "qa_concern": "concern"}
# detail a vague answer must never contain: it belongs to the full answers
FULL_ONLY = re.compile(r"\b(five|three|four|ten|twenty|thirty|fifteen|green|yellow|penicillin|amlodipine|yesterday|stab\w*|bill|hospital|\d+)\b", re.I)


def bank(persona):
    return json.loads((BANKS / f"{CASE}_{persona}.json").read_text(encoding="utf-8"))


def answers(persona):
    return {e["entry_id"]: e["pre_generated_answer"] for e in bank(persona)["entries"]}


@pytest.mark.parametrize("persona", PERSONAS)
def test_bank_is_well_formed(persona):
    data = bank(persona)
    assert data["patient_id"] == bank_patient_id(CASE, persona)
    ids = [e["entry_id"] for e in data["entries"]]
    assert len(ids) == len(set(ids)) and len(ids) > 60
    for e in data["entries"]:
        assert e["canonical_question"].strip() and e["pre_generated_answer"].strip()
        assert all(a.strip() for a in e["alt_questions"])
        assert len(e["pre_generated_answer"]) <= 250  # one or two sentences: fits the TTS cap, sounds like a patient


@pytest.mark.parametrize("persona", PERSONAS)
def test_bank_opens_with_the_personas_own_line(persona):
    assert answers(persona)["qa_opening"] == CASE_FILE.persona(persona).opening_line


@pytest.mark.parametrize("persona", PERSONAS)
def test_vague_questions_get_vague_answers(persona):
    got = answers(persona)
    for entry, fact_id in VAGUE.items():
        assert entry in got, entry
        assert not FULL_ONLY.search(got[entry]), f"{persona}/{entry} gives away detail: {got[entry]!r}"
        if persona == "stoic":
            assert got[entry] == CASE_FILE.fact(fact_id).vague, entry


def test_brave_face_keeps_the_real_numbers_until_pressed():
    brave = answers("brave_face")
    for entry, text in brave.items():
        if entry not in ("qa_fever_pressed", "qa_smoking_pressed"):
            assert "thirty-eight" not in text.lower() and "fifteen" not in text.lower(), entry
    assert "thirty-eight point six" in brave["qa_fever_pressed"].lower() and "fifteen" in brave["qa_smoking_pressed"].lower()
    assert brave["qa_fever"] == CASE_FILE.fact("fever").variants["downplayed"]
    assert brave["qa_smoking_history"].startswith(CASE_FILE.fact("smoking").variants["downplayed"].rstrip("."))


def test_the_other_personas_answer_the_pressing_question_directly():
    for persona in ("stoic", "chatty"):
        got = answers(persona)
        assert "qa_fever_pressed" not in got and "thirty-eight point six" in got["qa_fever_reading"].lower()
        assert "qa_smoking_pressed" not in got and "fifteen" in got["qa_smoking_history"].lower()


@pytest.mark.parametrize("persona", PERSONAS)
def test_what_needs_empathy_is_not_in_a_bank(persona):
    # a cache hit cannot check for an empathic remark, so the real answer stays with the controller
    assert "qa_concern_detail" not in answers(persona)
    assert not any("never came home" in a for a in answers(persona).values())


@pytest.mark.parametrize("persona", PERSONAS)
def test_the_facts_in_the_bank_are_the_cases_facts(persona):
    low = {k: v.lower() for k, v in answers(persona).items()}
    # facts every persona states exactly (brave_face downplays only the fever and the smoking)
    expected = {
        "qa_cough_onset": "five", "qa_cough_cause": "week ago", "qa_phlegm_onset": "third day", "qa_chest_pain_location": "right",
        "qa_chest_pain_onset": "yesterday", "qa_breathless_onset": "yesterday", "qa_tired_duration": "four", "qa_appetite_duration": "four",
        "qa_bp_duration": "ten years", "qa_medication_name": "amlodipine", "qa_medication_dose": "five milligrams",
        "qa_tried_anything": "paracetamol", "qa_allergy_detail": "penicillin", "qa_alcohol_detail": "sherry at christmas",
        "qa_name": "margaret ellis", "qa_age": "seventy-one",
    }
    if persona != "chatty":  # chatty is vague about exact days unless pinned down
        expected["qa_cough_duration"] = "five"
    if persona != "brave_face":
        expected.update({"qa_fever_duration": "three", "qa_fever_reading": "thirty-eight point six", "qa_smoking_quit": "twenty years",
                         "qa_smoking_duration": "thirty years"})
    for entry, fact in expected.items():
        assert fact in low[entry], f"{persona}/{entry}: {low[entry]!r} lacks {fact!r}"
    for entry in ("qa_neg_confusion", "qa_neg_blue", "qa_neg_earache", "qa_neg_rash", "qa_neg_vomiting", "qa_neg_legs", "qa_neg_travel"):
        assert re.match(r"(no|goodness, no|abroad, dear)", low[entry]), entry  # the case's negatives stay negative


@pytest.mark.parametrize("persona", PERSONAS)
def test_stoic_answers_only_what_was_asked_and_nobody_leaks_the_pain_side(persona):
    got = answers(persona)
    assert "right" not in got["qa_neg_arm"].lower() and "right" not in got["qa_pain_spread"].lower()  # location is its own question
    if persona == "stoic":
        assert "bill" not in got["qa_lives_with"].lower() and "dear" not in " ".join(got.values()).lower()
        assert "busy" not in got["qa_flu_jab"]


def test_every_persona_has_the_same_questions_except_the_pressing_ones():
    ids = {p: {e["entry_id"] for e in bank(p)["entries"]} for p in PERSONAS}
    assert ids["stoic"] == ids["chatty"]
    assert ids["brave_face"] - ids["stoic"] == {"qa_fever_pressed", "qa_smoking_pressed"}
    assert ids["stoic"] - ids["brave_face"] == {"qa_smoking_packyears"}


# --- FALLBACK=text: a miss is answered by a small text model, spoken with TTS ------------------------------


USAGE = {"input_tokens": 900, "output_tokens": 20, "input_tokens_details": {"cached_tokens": 0}}


def text_setup(settings, monkeypatch, status=200, body=None, **kw):
    provider = Provider(monkeypatch)
    provider.question = "Does it hurt when you cough?"
    speech = Speech(provider)
    texts = []

    def handler(request):
        if request.url.path != "/v1/responses":
            return speech.handler(request)
        texts.append(json.loads(request.content))
        if status >= 400:
            return httpx.Response(status, json={"error": {"message": "nope"}})
        return httpx.Response(200, json=body or {"status": "completed", "output_text": "A bit, yes.", "usage": USAGE})

    client = TestClient(create_app(with_(settings, **kw), httpx.MockTransport(handler), engine=FakeEngine()))
    return client, start(client, mode="controller", case=CASE, persona="chatty"), provider, speech, texts


def test_a_miss_is_answered_by_the_text_model_and_spoken_without_a_realtime_call(settings, monkeypatch):
    client, sid, provider, speech, texts = text_setup(settings, monkeypatch)
    result = turn(client, sid, wav(2.5)).json()
    assert result["error"] is None and provider.replies == []
    (request,) = texts
    assert request["model"] == "gpt-4.1-mini" and request["input"][-1] == {"role": "user", "content": "Does it hurt when you cough?"}
    assert "Margaret Ellis" in request["instructions"]  # the persona prompt, built by the caller
    assert speech.requests[0]["input"] == "A bit, yes."
    done = by_type(result, "response.done")[0]
    assert done["source"] == "llm_fallback" and done["matched_entry_id"] is None
    assert [e["type"] for e in result["events"]][-1] == "response.done" and result["audio"]
    kinds = {r["kind"] for r in log_of(settings, sid)}
    assert {"reply_usage", "utterance"} <= kinds
    assert client.get("/api/budget").json()["pending_usd"] == 0  # nothing left reserved


@pytest.mark.parametrize("kw", [dict(status=500), dict(body={"status": "incomplete", "output_text": "A bit, ye", "usage": USAGE}),
                                dict(body={"status": "completed", "output_text": " ", "usage": USAGE})])
def test_when_the_text_model_cannot_answer_the_turn_reports_it_and_speaks_nothing(settings, monkeypatch, kw):
    client, sid, provider, speech, _ = text_setup(settings, monkeypatch, **kw)
    result = turn(client, sid, wav(2.5)).json()
    assert speech.requests == [] and result["audio"] is None and result["error"] == "The patient reply could not be completed."
    assert any(r["kind"] == "turn_error" and r["step"] == "fallback" for r in log_of(settings, sid))


def test_a_text_model_without_a_price_stops_a_turn_session_before_it_starts(settings, monkeypatch):
    provider = Provider(monkeypatch)
    client = TestClient(create_app(with_(settings, fallback_model="nope"), provider.transport(), engine=FakeEngine()))
    assert client.post("/api/session", params={"mode": "controller"}, json={}).status_code == 503


def test_a_reasoning_model_is_asked_not_to_think(settings, monkeypatch):
    client, sid, provider, _, texts = text_setup(settings, monkeypatch, fallback_model="gpt-6-luna")
    turn(client, sid, wav(2.5))
    assert texts[0]["reasoning"] == {"effort": "none"} and "temperature" not in texts[0] and provider.replies == []


# --- one authority: the controller decides what she may say, the bank only words it ---------------------------------

TAGS = load_fact_tags()[CASE]


def test_every_bank_answer_has_a_fact_tag():
    assert set(TAGS) == {e["entry_id"] for p in PERSONAS for e in bank(p)["entries"]}


def test_the_fact_tags_name_the_cases_facts():
    facts = {f.id for f in CASE_FILE.facts}
    for entry, tag in TAGS.items():
        assert tag is None or (tag.fact in facts and tag.tier in ("vague", "full")), entry


def test_the_vague_entries_are_tagged_vague():
    for entry, fact_id in VAGUE.items():
        assert TAGS[entry] == FactTag(fact_id, "vague"), entry


@pytest.mark.parametrize("persona", PERSONAS)
def test_an_answer_tagged_vague_gives_nothing_away(persona):
    got = answers(persona)
    for entry, tag in TAGS.items():
        if tag and tag.tier == "vague" and entry in got:
            assert not FULL_ONLY.search(got[entry]), f"{persona}/{entry}: {got[entry]!r}"


def test_an_unreadable_fact_map_is_skipped(tmp_path):
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    (tmp_path / "odd.json").write_text(json.dumps({"case_id": "x", "entries": {"a": {"fact": "f", "tier": "maybe"}}}), encoding="utf-8")
    (tmp_path / "ok.json").write_text(json.dumps({"case_id": "y", "entries": {"a": None, "b": {"fact": "f", "tier": "full"}}}), encoding="utf-8")
    assert load_fact_tags(tmp_path) == {"y": {"a": None, "b": FactTag("f", "full")}}


def test_the_verdict_rules():
    c = ControllerSession(CASE_FILE, CASE_FILE.persona("stoic"))
    assert bank_verdict(None, c) == "speak"  # no case fact (name, a negative)
    assert bank_verdict(FactTag("smoking", "full"), None) == "speak"  # no controller: nothing to check against
    assert bank_verdict(FactTag("smoking", "vague"), c) == "speak"  # still locked: vague is all she may say
    assert bank_verdict(FactTag("smoking", "full"), c) == "credit"  # she tells it: count it
    c.credit("smoking", "test", "item", "q")
    assert bank_verdict(FactTag("smoking", "vague"), c) == "skip"  # unlocked: vague would hold back
    assert bank_verdict(FactTag("smoking", "full"), c) == "speak"
    assert bank_verdict(FactTag("concern", "full"), c) == "skip"  # needs an empathic remark first
    c.disclosure.empathy_shown = True
    assert bank_verdict(FactTag("concern", "full"), c) == "credit"
    chatty = ControllerSession(CASE_FILE, CASE_FILE.persona("chatty"))  # volunteers her tiredness
    assert bank_verdict(FactTag("cough", "vague"), chatty) == "skip"  # her own story comes from the Realtime model
    assert bank_verdict(FactTag("smoking", "vague"), chatty) == "speak"


def test_a_vague_answer_is_skipped_once_the_case_allows_the_full_one(settings, monkeypatch):
    # fever opens up on the topic (reveal: on_topic): "a bit hot and cold" would hold back what she may say
    question = "Have you had a temperature?"
    engine = FakeEngine({question: hit("I've felt a bit hot and cold.", "qa_fever")})
    client, sid, provider, speech = setup(settings, monkeypatch, engine, persona="stoic", question=question)
    result = turn(client, sid, wav(2.5)).json()
    assert [r["input"] for r in speech.requests] == ["Sometimes it does."] and len(provider.replies) == 1 and result["error"] is None
    skips = [r for r in log_of(settings, sid) if r["kind"] == "engine_skip"]
    assert [(r["entry_id"], r["fact"], r["tier"]) for r in skips] == [("qa_fever", "fever", "vague")]
    assert result["budget"]["pending_usd"] == 0  # the bank line was not spoken: the text model answered


def test_a_vague_answer_is_spoken_while_the_fact_is_still_locked(settings, monkeypatch):
    engine = FakeEngine({"Do you smoke?": hit("Not any more.", "qa_smoking_status")})
    client, sid, provider, speech = setup(settings, monkeypatch, engine, persona="stoic", question="Do you smoke?")
    turn(client, sid, wav(2.5))
    assert provider.replies == [] and [r["input"] for r in speech.requests] == ["Not any more."]
    assert "smoking" not in client.app.state.sessions.get(sid).controller.unlocked


def test_a_full_answer_the_controller_missed_counts_as_found(settings, monkeypatch):
    question = "Any heart conditions or diabetes?"  # no trigger of the case matches, the bank does
    engine = FakeEngine({question: hit("Only my blood pressure.", "qa_past_history_detail")})
    client, sid, provider, speech = setup(settings, monkeypatch, engine, persona="stoic", question=question)
    turn(client, sid, wav(2.5))
    assert provider.replies == [] and len(speech.requests) == 1
    assert "past_history" in client.app.state.sessions.get(sid).controller.unlocked  # later replies build on it
    records = log_of(settings, sid)
    (credit,) = [r for r in records if r["kind"] == "controller_bank"]
    assert credit["unlocked_now"] == [{"fact": "past_history", "via": "bank answer 'qa_past_history_detail'"}]
    assert credit["question"] == question
    found, by_item = feedback._found_from_log(records)  # the feedback scores what she said
    assert found["past_history"]["question"] == question and by_item[credit["item_ids"][0]] == ["past_history"]


def test_her_worry_comes_from_the_realtime_model_once_empathy_unlocks_it(settings, monkeypatch):
    first, empathic = "Is anything worrying you about it?", "That sounds hard. What are you most worried about?"
    engine = FakeEngine({first: hit("I don't want any fuss.", "qa_concern"), empathic: hit("I don't want any fuss.", "qa_concern")})
    client, sid, provider, speech = setup(settings, monkeypatch, engine, persona="stoic", question=first)
    turn(client, sid, wav(2.5))
    assert [r["input"] for r in speech.requests] == ["I don't want any fuss."] and provider.replies == []  # held
    provider.question = empathic
    turn(client, sid, wav(2.5))
    assert len(speech.requests) == 2 and len(provider.replies) == 1  # the vague line is not repeated: the text model speaks
    assert "concern" in client.app.state.sessions.get(sid).controller.unlocked


@pytest.mark.parametrize("persona,banked", [("stoic", True), ("chatty", False)])
def test_a_persona_who_volunteers_tells_her_own_story(settings, monkeypatch, persona, banked):
    # chatty brings up her tiredness unasked; the bank's opening line would leave it out
    question = "What brings you in today?"
    engine = FakeEngine({question: hit(CASE_FILE.persona(persona).opening_line, "qa_opening")})
    client, sid, provider, speech = setup(settings, monkeypatch, engine, persona=persona, question=question)
    turn(client, sid, wav(2.5))
    if banked:
        assert len(speech.requests) == 1 and provider.replies == []
    else:
        assert [r["input"] for r in speech.requests] == ["Sometimes it does."] and len(provider.replies) == 1
