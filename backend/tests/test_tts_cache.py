"""The spoken-answer cache: an approved answer is synthesised once, then read from disk (no OpenAI call, no charge)."""

import asyncio
import base64
import json
from itertools import product
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app import answer_engine, paid_voice
from app.answer_engine import bank_spoken_text, bank_texts
from app.budget import Budget
from app.cases import load_case, scan_cases
from app.controller import ControllerSession
from app.main import create_app
from app.mood import LEVEL_MAX, Mood, with_rhythm
from app.tts_cache import TtsCache
from app.turn_pipeline import TurnPipeline

from .conftest import with_
from .test_answer_engine import BANKS, CASE, FakeEngine, Speech, by_type, hit, setup
from .test_budget import Provider, start, turn, wav

QUESTION = "How long have you had the cough?"
ANSWER = "Five days now, dear, give or take."


def again(client):
    """A fresh interview with the same patient: the same opening mood."""
    return start(client, mode="controller", case=CASE, persona="chatty")


def done(result):
    return by_type(result, "response.done")[0]


def test_a_repeated_answer_is_read_from_the_cache_not_spoken_again(settings, monkeypatch):
    engine = FakeEngine({QUESTION: hit(ANSWER)})
    client, sid, provider, speech = setup(settings, monkeypatch, engine)
    first = turn(client, sid, wav(2.5)).json()
    second = turn(client, again(client), wav(2.5)).json()  # the next student, same question
    assert len(speech.requests) == 1  # the second turn never asked OpenAI for speech
    assert second["error"] is None and second["audio"] == first["audio"]
    assert done(first)["usd"] > 0 and done(second)["usd"] == 0  # the stored clip is free
    assert second["budget"]["spent_usd"] < 2 * first["budget"]["spent_usd"]  # only transcription was bought again
    assert by_type(second, "response.output_audio_transcript.done")[0]["transcript"] == ANSWER


def test_a_changed_mood_is_a_different_clip(settings, monkeypatch):
    """Asking the same thing twice annoys her (mood.py): she must sound it, so the calm clip is not reused."""
    engine = FakeEngine({QUESTION: hit(ANSWER)})
    client, sid, _, speech = setup(settings, monkeypatch, engine)
    turn(client, sid, wav(2.5))
    turn(client, sid, wav(2.5))
    first, second = (r["instructions"] for r in speech.requests)
    assert first != second and "Right now you sound" in second


def test_the_cache_is_shared_by_later_sessions_and_restarts(settings, monkeypatch):
    engine = FakeEngine({QUESTION: hit(ANSWER)})
    client, sid, _, first = setup(settings, monkeypatch, engine)
    turn(client, sid, wav(2.5))
    client, sid, _, speech = setup(settings, monkeypatch, engine)  # a new app on the same folder
    assert turn(client, sid, wav(2.5)).status_code == 200
    assert len(first.requests) == 1 and speech.requests == []


def test_what_the_text_model_made_up_is_never_cached(settings, monkeypatch):
    client, sid, provider, speech = setup(settings, monkeypatch, FakeEngine(), question="What is the capital of France?")
    turn(client, sid, wav(2.5))
    turn(client, sid, wav(2.5))
    assert len(provider.replies) == 2 and len(speech.requests) == 2  # free text: spoken fresh each time


def test_the_cache_can_be_switched_off(settings, monkeypatch):
    engine = FakeEngine({QUESTION: hit(ANSWER)})
    client, sid, _, speech = setup(with_(settings, tts_cache=False), monkeypatch, engine)
    turn(client, sid, wav(2.5))
    turn(client, again(client), wav(2.5))
    assert len(speech.requests) == 2


def test_another_voice_or_wording_is_a_different_clip(settings, monkeypatch):
    engine = FakeEngine({QUESTION: hit(ANSWER)})
    spoken = []
    for tweak in ({}, {"voice": "onyx"}):  # same words, other voice
        client, sid, _, speech = setup(with_(settings, **tweak), monkeypatch, engine)
        turn(client, sid, wav(2.5))
        spoken += speech.requests
    assert [r["voice"] for r in spoken] == ["shimmer", "onyx"]
    engine.answers[QUESTION] = hit("About a week.")  # same voice, other words
    client, sid, _, speech = setup(settings, monkeypatch, engine)
    turn(client, sid, wav(2.5))
    assert [r["input"] for r in speech.requests] == ["About a week."]


def test_the_store_round_trips_and_ignores_broken_files(tmp_path):
    cache = TtsCache(tmp_path / "cache")
    clip = base64.b64encode(b"RIFF" + b"\0" * 40 + b"\x01\x00" * 24_000).decode()
    assert cache.get("m", "v", "s", "hello") is None
    cache.put("m", "v", "s", "hello", clip)
    audio, seconds = cache.get("m", "v", "s", "hello")
    assert audio == clip and seconds == 1
    assert cache.get("m", "v", "s", "other words") is None and cache.get("m", "other voice", "s", "hello") is None
    (next((tmp_path / "cache").glob("*.wav"))).write_bytes(b"junk")
    assert cache.get("m", "v", "s", "hello") is None  # a broken file is a miss, not an error
    TtsCache(tmp_path / "file").put("m", "v", "s", "x", "!!not base64!!")  # never raises


# --- warm-up -----------------------------------------------------------------------------------------------


def pipeline(settings, speech, engine=None):
    budget = Budget(settings.log_dir / "budget.sqlite3", settings.budget_phase, settings.budget_opening_usd, 100_000)
    return TurnPipeline(settings, budget, engine or FakeEngine(), {}, httpx.MockTransport(speech.handler)), budget


async def test_startup_warms_only_margaret_in_the_background(settings, monkeypatch):
    warming = asyncio.Event()
    stopped = asyncio.Event()

    async def warm_up(self, cases):
        assert [case.id for case in cases] == [CASE]
        assert {(p.name, p.age) for p in cases[0].personas} == {("Margaret Ellis", 71)}
        warming.set()
        try:
            await stopped.wait()
        finally:
            stopped.set()

    monkeypatch.setattr(TurnPipeline, "warm_up", warm_up)
    app = create_app(with_(settings, tts_warmup=True), engine=FakeEngine())
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(warming.wait(), timeout=5)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/api/health")).status_code == 200
        assert not stopped.is_set()
    assert stopped.is_set()


async def test_warm_up_speaks_every_bank_answer_once_and_a_second_run_is_free(settings, monkeypatch):
    monkeypatch.setattr("tests.test_answer_engine.SPEECH", b"\x01\x00" * 240)
    speech = Speech(Provider(monkeypatch))
    turns, _ = pipeline(settings, speech)
    budget = Mock(spec=Budget)
    budget.reserve_charge.return_value = "accepted"
    turns.budget = budget
    case = load_case(settings.cases_dir, CASE)
    expected = set()
    for persona, voice, count in (("stoic", "sage", 64), ("chatty", "shimmer", 70), ("brave_face", "coral", 66)):
        patient = case.persona(persona)
        entries = json.loads((BANKS / f"{CASE}_{persona}.json").read_text(encoding="utf-8"))["entries"]
        texts = {bank_spoken_text(entry["pre_generated_answer"]).strip() for entry in entries}
        assert len(texts) == count
        controller = ControllerSession(case, patient, delivery="instructions", log=lambda *a, **k: None)
        levels = range(LEVEL_MAX + 1)
        styles = {turns.speaking_style(patient, controller, Mood(*state)) for state in product(levels, levels, (False, True))}
        styles.add(turns.speaking_style(patient, None))
        expected.update((voice, with_rhythm(style, text), text) for style, text in product(styles, texts))

    first = await turns.warm_up([case])
    assert first == {"spoken": 10_200, "cached": 0, "failed": 0}
    assert {(r["voice"], r["instructions"], r["input"]) for r in speech.requests} == expected
    assert {r["model"] for r in speech.requests} == {"gpt-4o-mini-tts"}
    clips = list(turns.cache.folder.glob("*.wav"))
    assert len(clips) == len(expected) == len(speech.requests)
    assert budget.reserve_charge.call_count == budget.settle.call_count == len(expected)

    await turns.aclose()
    turns, _ = pipeline(settings, speech)
    turns.budget = budget
    second = await turns.warm_up([case])
    assert second == {"spoken": 0, "cached": len(expected), "failed": 0}
    assert len(speech.requests) == len(expected)
    assert budget.reserve_charge.call_count == budget.settle.call_count == len(expected)

    clips[0].write_bytes(b"truncated")
    assert await turns.warm_up([case]) == {"spoken": 1, "cached": len(expected) - 1, "failed": 0}
    assert len(speech.requests) == len(expected) + 1
    await turns.aclose()


async def test_warm_up_only_touches_cases_that_have_a_bank(settings, monkeypatch):
    speech = Speech(Provider(monkeypatch))
    turns, _ = pipeline(settings, speech, FakeEngine(banks=set()))
    assert await turns.warm_up(scan_cases(settings.cases_dir)[0]) == {"spoken": 0, "cached": 0, "failed": 0}
    assert speech.requests == []


async def test_warm_up_stops_when_the_budget_cannot_cover_more(settings, monkeypatch):
    speech = Speech(Provider(monkeypatch))
    turns, _ = pipeline(with_(settings, budget_opening_usd="20", allowed_modes=("prompt",)), speech)
    result = await turns.warm_up(scan_cases(settings.cases_dir)[0])
    assert result["spoken"] == 0 and result["failed"] > 0 and speech.requests == []


async def test_a_refused_clip_is_counted_and_not_charged(settings, monkeypatch):
    speech = Speech(Provider(monkeypatch), status=400)
    turns, budget = pipeline(with_(settings, allowed_modes=("prompt",)), speech)
    result = await turns.warm_up(scan_cases(settings.cases_dir)[0])
    assert result["spoken"] == 0 and result["failed"] > 0
    assert budget.snapshot()["spent_usd"] == 0 and budget.snapshot()["pending_usd"] == 0


@pytest.mark.parametrize("voice", ["", "onyx"])
def test_a_warmed_clip_is_what_the_first_patient_turn_plays(settings, monkeypatch, voice):
    """The opening mood's clip must be the one a first question asks for, or the warm-up buys nothing."""
    settings = with_(settings, voice=voice)
    bank_id = f"{CASE}_chatty"
    text = next(iter(bank_texts(bank_id)))
    engine = FakeEngine({QUESTION: hit(text)}, banks={bank_id})
    monkeypatch.setattr("app.turn_pipeline.bank_texts", lambda _: [text])
    provider = Provider(monkeypatch)
    speech = Speech(provider)
    turns, budget = pipeline(settings, speech, engine)
    asyncio.run(turns.warm_up(scan_cases(settings.cases_dir)[0]))
    assert budget.snapshot()["spent_usd"] > 0
    warmed = len(speech.requests)
    client, sid, _, live = setup(settings, monkeypatch, engine)
    result = turn(client, sid, wav(2.5)).json()
    assert result["error"] is None and live.requests == [], "the first turn spoke again: the warm-up style differs from the live one"
    assert warmed > 0 and {request["voice"] for request in speech.requests} == {voice or "shimmer"}


def test_a_streamed_turn_plays_a_stored_clip_and_a_miss_is_stored_while_streaming(settings, monkeypatch):
    engine = FakeEngine({QUESTION: hit(ANSWER)})
    client, sid, _, speech = setup(settings, monkeypatch, engine)

    def streamed(session):
        r = client.post(f"/api/session/{session}/turn/{uuid4()}",
                        content=wav(2.5), headers={"Content-Type": "audio/wav", "Accept": "application/x-ndjson"})
        lines = [json.loads(x) for x in r.text.splitlines()]
        return b"".join(base64.b64decode(x["a"]) for x in lines if "a" in x), lines[-1]["done"]

    pcm1, done1 = streamed(sid)  # a miss: spoken, streamed, and stored
    pcm2, done2 = streamed(again(client))  # the next student: read back from disk
    assert len(speech.requests) == 1
    assert pcm1 and pcm1 == pcm2
    assert done1["audio"] is None and done2["audio"] is None
    assert done2["events"][-1]["usd"] == 0
