import asyncio
import base64
import io
import json
import wave
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from app.budget import Budget, MICROS
from app.main import create_app

from .conftest import with_


def wav(seconds):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as audio:
        audio.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * int(seconds * 16_000))
    return buf.getvalue()


SPEECH = b"\x01\x00" * 24_000  # exactly one second of 24 kHz 16-bit mono


class Provider:
    """The turn pipeline's OpenAI: transcription, the text model (replies) and speech, over one MockTransport."""

    def __init__(self, monkeypatch=None):
        self.question = "Does it spread anywhere?"
        self.answer = "Sometimes it does."
        self.seconds = 2.5
        self.transcription_usage = None
        self.usage = {"input_tokens": 100, "output_tokens": 52, "input_tokens_details": {"cached_tokens": 20}}
        self.requests = []  # authorization headers of the transcription calls
        self.replies = []  # (authorization, request body) of the text model calls
        self.speech = []
        self.interrupt = False

    def transport(self):
        return httpx.MockTransport(self.handler)

    def handler(self, request):
        if request.url.path == "/v1/audio/transcriptions":
            return self.transcribe(request)
        if request.url.path == "/v1/audio/speech":
            self.speech.append(json.loads(request.content))
            return httpx.Response(200, content=SPEECH, headers={"content-type": "audio/pcm"})
        assert request.url.path == "/v1/responses"
        if self.interrupt:
            raise httpx.ReadTimeout("slow", request=request)
        body = json.loads(request.content)
        self.replies.append((request.headers["authorization"], body))
        return httpx.Response(200, json={"status": "completed", "output_text": self.answer, "usage": self.usage})

    def transcribe(self, request):
        assert request.url.path == "/v1/audio/transcriptions"
        assert b"gpt-transcribe" in request.content
        assert b'name="languages[]"' in request.content
        self.requests.append(request.headers["authorization"])
        usage = self.transcription_usage or {"type": "duration", "seconds": self.seconds}
        return httpx.Response(200, json={"text": self.question, "usage": usage})


def start(client, **params):
    result = client.post("/api/session", params=params, json={})
    assert result.status_code == 200, result.text
    return result.json()["sessionId"]


def turn(client, sid, audio, turn_id=None):
    return client.post(f"/api/session/{sid}/turn/{turn_id or uuid4()}", content=audio,
                       headers={"Content-Type": "audio/wav"})


def test_live_total_warning_and_persistence(settings, monkeypatch):
    provider = Provider(monkeypatch)
    settings = with_(settings, budget_opening_usd="15.9999")
    client = TestClient(create_app(settings, provider.transport()))
    assert client.get("/api/budget").json()["warning"] is False
    sid = start(client, mode="controller")
    assert provider.requests == []
    turn_id = uuid4()
    result = turn(client, sid, wav(2.5), turn_id)
    assert result.status_code == 200, result.text
    assert result.json()["error"] is None
    assert result.json()["events"][0]["usd"] == 0.000188
    assert result.json()["events"][-1]["usd"] == 0.000368  # text model 118 + speech 250 micros
    assert result.json()["budget"]["spent_usd"] == 16.000456
    assert result.json()["budget"]["warning"] is True
    assert result.json()["budget"]["pending_usd"] == 0
    assert result.json()["budget"]["input_tokens"] == 100
    assert result.json()["budget"]["output_tokens"] == 52
    assert result.json()["budget"]["transcription"] == {
        "spent_usd": 0.000188, "audio_seconds": 2.5, "input_tokens": None, "output_tokens": None,
    }
    assert "instructions" not in result.json()["events"][1]["response"]
    assert base64.b64decode(result.json()["audio"]).startswith(b"RIFF")
    assert "Sometimes into my left arm" in provider.replies[0][1]["instructions"]
    assert "Twenty a day" not in provider.replies[0][1]["instructions"]
    assert turn(client, sid, wav(2.5), turn_id).status_code == 409
    assert len(provider.requests) == 1
    other_session = start(client)
    assert turn(client, other_session, wav(2.5)).status_code == 200
    restarted = TestClient(create_app(with_(settings, budget_opening_usd="0"), provider.transport()))
    saved = restarted.get("/api/budget").json()
    assert saved["spent_usd"] == 16.001012
    assert (saved["input_tokens"], saved["output_tokens"]) == (200, 104)


def test_reports_transcription_tokens_when_the_provider_supplies_them(settings, monkeypatch):
    provider = Provider(monkeypatch)
    provider.transcription_usage = {"type": "tokens", "input_tokens": 30, "output_tokens": 9}
    client = TestClient(create_app(settings, provider.transport()))
    result = turn(client, start(client), wav(2.5)).json()
    usage = result["budget"]
    assert (usage["input_tokens"], usage["output_tokens"]) == (130, 61)
    assert usage["transcription"] == {
        "spent_usd": 0.000225, "audio_seconds": 2.5, "input_tokens": 30, "output_tokens": 9,
    }


def test_exact_cutoff_closes_other_sessions_and_pitch_uses_own_key(settings, monkeypatch):
    provider = Provider(monkeypatch)
    provider.seconds = 30
    provider.usage = {"input_tokens": 242_095, "output_tokens": 120}  # 97030 micros + 250 of speech: the cap, to the micro
    prototype = with_(settings, budget_opening_usd="19.90047", pitch_openai_api_key="sk-pitch")
    client = TestClient(create_app(prototype, provider.transport()))
    first = start(client, phase="pitch")
    other = start(client)
    result = turn(client, first, wav(30)).json()
    assert result["budget"]["spent_usd"] == 20
    assert result["budget"]["phase"] == "prototype"
    assert result["budget"]["pitch_reserve_usd"] == 10
    assert result["budget"]["cutoff"] is True
    assert turn(client, other, wav(30)).status_code == 402
    assert client.post("/api/session", params={"phase": "pitch"}, json={}).status_code == 402
    assert provider.requests == ["Bearer sk-test"]
    pitch = TestClient(create_app(with_(prototype, budget_phase="pitch", budget_opening_usd="0"), provider.transport()))
    assert pitch.get("/api/budget").json()["spent_usd"] == 0
    assert pitch.get("/api/budget").json()["limit_usd"] == 10
    assert turn(pitch, start(pitch), wav(30)).status_code == 200
    assert provider.requests[-1] == provider.replies[-1][0] == "Bearer sk-pitch"
    assert client.get("/api/budget").json()["spent_usd"] == 20


def test_invalid_wav_and_timeout_cannot_undercount(settings, monkeypatch):
    provider = Provider(monkeypatch)
    provider.interrupt = True
    client = TestClient(create_app(settings, provider.transport()))
    sid = start(client)
    original = wav(2.5)
    assert turn(client, sid, original + b"\0\0").status_code == 422
    assert turn(client, sid, wav(30) + b"\0\0").status_code == 413
    assert provider.requests == []
    result = turn(client, sid, original).json()
    assert result["error"] == "The patient reply could not be completed."
    assert result["budget"]["spent_usd"] == 0.000188
    recovered = TestClient(create_app(settings, provider.transport())).get("/api/budget").json()
    assert recovered["pending_usd"] == 0.006592  # the text call may have gone out: its hold stays; speech never started


def test_controller_does_not_pay_for_a_reply_to_noise(settings, monkeypatch):
    provider = Provider(monkeypatch)
    provider.question = "Thank you."
    client = TestClient(create_app(settings, provider.transport()))
    result = turn(client, start(client, mode="controller"), wav(2.5)).json()
    assert result["events"][0]["ignored"] is True
    assert result["budget"]["spent_usd"] == 0.000188
    assert result["budget"]["pending_usd"] == 0
    assert provider.replies == []


def test_atomic_reservations_allow_only_one_of_two_concurrent_turns(tmp_path):
    path = tmp_path / "budget.sqlite3"
    amount = 100_000
    barrier = Barrier(2)

    def reserve(turn_id):
        budget = Budget(path, "prototype", "19.90", amount)
        barrier.wait(timeout=5)
        return budget.reserve_turn(turn_id, 2250, {"reply": 97_750})

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, ["a", "b"])) == ["accepted", "cutoff"]
    budget = Budget(path, "prototype", "0", amount)
    assert budget.snapshot()["pending_usd"] == amount / MICROS


def test_every_turn_logs_its_timing(settings, monkeypatch):
    provider = Provider(monkeypatch)
    client = TestClient(create_app(settings, provider.transport()))
    sid = start(client, mode="controller")
    result = turn(client, sid, wav(2.5)).json()
    assert set(result["events"][0]["timing"]) == {"stt_ms"}  # transcription step, shown per question
    reply = result["events"][-1]
    assert reply["type"] == "response.done" and set(reply["timing"]) == {"engine_ms", "generate_ms", "tts_ms", "audio_ms"}
    log = [json.loads(line) for line in (settings.log_dir / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines()]
    timing = [r for r in log if r["kind"] == "server_timing"][-1]
    assert timing["pipeline"] == "turn" and timing["question_ms"] == 2500
    assert {"stt_ms", "search_ms", "generate_ms", "tts_ms", "audio_ms", "server_ms"} <= set(timing)
    assert timing["server_ms"] >= timing["stt_ms"]


def test_the_server_keeps_the_conversation(settings, monkeypatch):
    provider = Provider(monkeypatch)
    client = TestClient(create_app(settings, provider.transport()))
    sid = start(client, mode="controller")
    turn_id = str(uuid4())
    assert turn(client, sid, wav(2.5), turn_id).status_code == 200
    log = [json.loads(line) for line in (settings.log_dir / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines()]
    said = [(r["who"], r["text"]) for r in log if r["kind"] == "utterance"]
    assert said == [("student", "Does it spread anywhere?"), ("patient", "Sometimes it does.")]
    assert next(r for r in log if r["kind"] == "utterance" and r["who"] == "student")["item_id"] == turn_id


def test_streamed_turn_sends_the_text_first_then_the_speech_and_books_the_same(settings, monkeypatch):
    provider = Provider(monkeypatch)
    client = TestClient(create_app(settings, provider.transport()))
    sid = start(client, mode="controller")
    result = client.post(f"/api/session/{sid}/turn/{uuid4()}", content=wav(2.5),
                         headers={"Content-Type": "audio/wav", "Accept": "application/x-ndjson"})
    assert result.status_code == 200, result.text
    assert result.headers["x-accel-buffering"] == "no"
    lines = [json.loads(line) for line in result.text.splitlines()]
    kinds = ["events" if "events" in x else "a" if "a" in x else "done" for x in lines]
    assert kinds == ["events", "events", "a", "done"]  # transcript, reply start, speech, the rest
    assert lines[0]["events"][0]["transcript"] == "Does it spread anywhere?"
    assert [e["type"] for e in lines[1]["events"]][-1] == "response.output_audio_transcript.done"
    assert b"".join(base64.b64decode(x["a"]) for x in lines if "a" in x) == SPEECH
    done = lines[-1]["done"]
    assert done["error"] is None and done["audio"] is None
    assert [e["type"] for e in done["events"]] == ["response.done"]
    assert done["events"][0]["usd"] == 0.000368  # text model 118 + speech 250 micros, as without streaming
    assert done["budget"]["pending_usd"] == 0


def test_a_refused_speech_call_releases_its_hold(settings, monkeypatch):
    provider = Provider(monkeypatch)
    handler = provider.handler
    provider.handler = lambda r: httpx.Response(429, json={"error": "rate"}) if r.url.path == "/v1/audio/speech" else handler(r)
    client = TestClient(create_app(settings, provider.transport()))
    sid = start(client, mode="controller")
    result = client.post(f"/api/session/{sid}/turn/{uuid4()}", content=wav(2.5),
                         headers={"Content-Type": "audio/wav", "Accept": "application/x-ndjson"})
    done = json.loads(result.text.splitlines()[-1])["done"]
    assert done["error"] == "The patient reply could not be completed."
    assert done["budget"]["pending_usd"] == 0


def test_speech_pieces_split_inside_a_sample_come_out_whole(settings):
    from app.paid_voice import speak_pcm
    pieces = [b"\x01", b"\x00\x02", b"\x00", b"\x03\x00"]
    sent = []

    async def go():
        async def chunks():
            for p in pieces:
                yield p
        transport = httpx.MockTransport(lambda r: httpx.Response(200, content=chunks()))
        async with httpx.AsyncClient(transport=transport) as c:
            async def keep(x):
                sent.append(x)
            return await speak_pcm(c, settings, "hi", "cedar", "", keep)

    assert asyncio.run(go()) == b"\x01\x00\x02\x00\x03\x00"
    assert all(len(x) % 2 == 0 for x in sent)


def test_a_streamed_turn_records_when_the_first_sound_went_out_and_warm_up_is_free(settings, monkeypatch):
    provider = Provider(monkeypatch)
    paths = []
    handler = provider.handler
    provider.handler = lambda r: (paths.append(r.url.path), httpx.Response(200, json={"data": []}))[1] if r.url.path == "/v1/models" else handler(r)
    client = TestClient(create_app(settings, provider.transport()))
    sid = start(client, mode="controller")
    assert client.post(f"/api/session/{sid}/warm").status_code == 204
    assert client.post(f"/api/session/{sid}/warm").status_code == 204  # throttled: no second call
    assert client.post("/api/session/nope/warm").status_code == 404
    assert paths == ["/v1/models"]
    assert client.get("/api/budget").json()["spent_usd"] == 0
    client.post(f"/api/session/{sid}/turn/{uuid4()}", content=wav(2.5),
                headers={"Content-Type": "audio/wav", "Accept": "application/x-ndjson"})
    log = next(settings.log_dir.glob("*.jsonl")).read_text()
    timing = next(json.loads(x) for x in log.splitlines() if '"server_timing"' in x)
    assert 0 < timing["first_audio_ms"] <= timing["server_ms"]


def test_a_question_that_cuts_in_on_the_reply_moves_the_mood(settings, monkeypatch):
    provider = Provider(monkeypatch)
    client = TestClient(create_app(settings, provider.transport()))
    sid = start(client, mode="controller")
    assert turn(client, sid, wav(2.5)).status_code == 200
    cut = client.post(f"/api/session/{sid}/turn/{uuid4()}", content=wav(2.5),
                      headers={"Content-Type": "audio/wav", "X-Heard-Ms": "3000"})
    assert cut.status_code == 200, cut.text
    assert turn(client, sid, wav(2.5)).status_code == 200  # the next one did not cut in
    log = [json.loads(line) for line in (settings.log_dir / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines()]
    signals = [[s["kind"] for s in r["mood"]["signals"]] for r in log if r["kind"] == "controller"]
    assert "interrupted" not in signals[0] and "interrupted" in signals[1] and "interrupted" not in signals[2]
