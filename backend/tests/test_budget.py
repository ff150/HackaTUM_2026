import base64
import io
import json
import wave
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from app import paid_voice, pricing
from app.budget import Budget, MICROS
from app.main import create_app

from .conftest import with_


def wav(seconds):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as audio:
        audio.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * int(seconds * 16_000))
    return buf.getvalue()


class Provider:
    def __init__(self, monkeypatch):
        self.question = "Does it spread anywhere?"
        self.seconds = 2.5
        self.transcription_usage = None
        self.usage = {"input_tokens": 100, "output_tokens": 52,
                      "input_token_details": {"text_tokens": 100, "cached_tokens": 20},
                      "output_token_details": {"text_tokens": 12, "audio_tokens": 40}}
        self.requests = []
        self.replies = []
        self.interrupt = False
        monkeypatch.setattr(paid_voice, "connect", self.connect)

    def transport(self):
        return httpx.MockTransport(self.transcribe)

    def transcribe(self, request):
        assert request.url.path == "/v1/audio/transcriptions"
        assert b"gpt-transcribe" in request.content
        assert b'name="languages[]"' in request.content
        self.requests.append(request.headers["authorization"])
        usage = self.transcription_usage or {"type": "duration", "seconds": self.seconds}
        return httpx.Response(200, json={"text": self.question, "usage": usage})

    def connect(self, url, *, additional_headers, **kwargs):
        assert "?model=gpt-realtime-2.1-mini" in url
        provider = self

        class Socket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def send(self, raw):
                data = json.loads(raw)
                assert data["type"] == "response.create"
                assert data["response"]["max_output_tokens"] == pricing.REPLY_OUTPUT_LIMIT
                assert data["response"]["conversation"] == "none"
                assert data["response"]["audio"]["output"]["format"]["rate"] == 24_000
                provider.replies.append((additional_headers["Authorization"], data["response"]))

            async def __aiter__(self):
                yield json.dumps({"type": "response.created", "response": {"id": "r", "instructions": "private"}})
                if provider.interrupt:
                    raise TimeoutError
                yield json.dumps({"type": "response.output_audio.delta", "delta": base64.b64encode(b"\0\0").decode()})
                yield json.dumps({"type": "response.output_audio_transcript.done", "response_id": "r", "item_id": "p", "transcript": "Sometimes it does."})
                yield json.dumps({"type": "response.done", "response": {"id": "r", "status": "completed", "usage": provider.usage}})

        return Socket()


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
    assert result.json()["events"][-1]["usd"] == 0.000878
    assert result.json()["budget"]["spent_usd"] == 16.000966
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
    assert saved["spent_usd"] == 16.002032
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
    provider.usage = {"input_tokens": 128_000, "output_tokens": 1024, "output_token_details": {"audio_tokens": 1024}}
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
    assert recovered["pending_usd"] == 0.09728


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
        return budget.reserve_turn(turn_id, 2250, 97_750)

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
    assert reply["type"] == "response.done" and set(reply["timing"]) == {"connect_ms", "first_audio_ms", "reply_ms", "audio_ms", "generate_ms", "tts_ms"}
    log = [json.loads(line) for line in (settings.log_dir / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines()]
    timing = [r for r in log if r["kind"] == "server_timing"][-1]
    assert timing["pipeline"] == "turn" and timing["question_ms"] == 2500
    assert {"stt_ms", "search_ms", "connect_ms", "first_audio_ms", "generate_ms", "tts_ms", "reply_ms", "server_ms"} <= set(timing)
    assert timing["server_ms"] >= timing["stt_ms"]


# The usage block OpenAI really sent for one text-only reply (gpt-realtime-2.1-mini, 28 Nov 2026):
# input audio tokens although the request had none, reasoning inside the text output.
REAL_USAGE = {"total_tokens": 1328, "input_tokens": 1079, "output_tokens": 249,
              "input_token_details": {"text_tokens": 919, "audio_tokens": 160, "image_tokens": 0, "cached_tokens": 1024,
                                      "cached_tokens_details": {"text_tokens": 896, "audio_tokens": 128, "image_tokens": 0}},
              "output_token_details": {"text_tokens": 121, "audio_tokens": 128, "reasoning_tokens": 82}}


def test_real_usage_with_input_audio_tokens_is_priced_not_rejected(settings, monkeypatch):
    """Every real reply failed with "The patient reply could not be completed": the price
    function rejected input audio tokens that OpenAI reports even for text input."""
    # 23*0.6 + 896*0.06 + 32*10 + 128*0.3 + 121*2.4 + 128*20 = 3276.36 micros, rounded up
    assert pricing.reply_micros("gpt-realtime-2.1-mini", REAL_USAGE) == 3277
    provider = Provider(monkeypatch)
    provider.usage = REAL_USAGE
    client = TestClient(create_app(settings, provider.transport()))
    result = turn(client, start(client, mode="controller"), wav(2.5)).json()
    assert result["error"] is None
    assert result["events"][-1]["usd"] == 0.003277
    assert base64.b64decode(result["audio"]).startswith(b"RIFF")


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
