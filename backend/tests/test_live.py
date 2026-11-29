"""The live pipeline: one WebRTC call per interview (SDP offer in, SDP answer out).
The turn pipeline's API tests are in test_api.py; the sideband in test_sideband.py."""

import json
import uuid

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

from .conftest import SDP_ANSWER, SDP_OFFER, FakeOpenAI, with_, without_mood_notes


def client_for(settings, fake):
    return TestClient(create_app(settings, http_transport=fake.transport()))


def read_log(settings, sid):
    path = settings.log_dir / f"{sid}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def start(client, **params):
    return client.post("/api/session", params=params, content=SDP_OFFER, headers={"Content-Type": "application/sdp"})


def test_config_offers_both_pipelines(settings, fake_openai):
    c = client_for(settings, fake_openai)
    cfg = c.get("/api/config").json()
    assert cfg["pipelines"] == ["live", "turn"] and cfg["default_pipeline"] == "live"
    assert cfg["watchdog_ms"] == 3000 and cfg["transport"] == "relay"
    health = c.get("/api/health").json()
    assert health["pipelines"] == ["live", "turn"]


def test_session_prompt_mode(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, mode="prompt")
    assert r.status_code == 200, r.text
    assert r.text == SDP_ANSWER
    assert r.headers["content-type"].startswith("application/sdp")
    assert r.headers["x-call-id"] == "rtc_abc123"
    assert r.headers["x-mode"] == "prompt"
    assert r.headers["x-pipeline"] == "live"
    sid = r.headers["x-session-id"]
    sent = fake_openai.requests[0]
    assert sent["sdp"] == SDP_OFFER.rstrip("\r\n")
    cfg = sent["session"]
    assert cfg["model"] == "gpt-realtime-2.1-mini"
    td = cfg["audio"]["input"]["turn_detection"]
    assert td == {"type": "server_vad", "threshold": 0.8, "prefix_padding_ms": 300, "silence_duration_ms": 900, "create_response": True, "interrupt_response": True}
    tr = cfg["audio"]["input"]["transcription"]
    assert (tr["model"], tr["language"]) == ("gpt-realtime-whisper", "en")
    assert "Gary Holt" in tr["prompt"] and "Mr Holt" in tr["prompt"] and "flu jab" in tr["prompt"]  # the hint
    assert cfg["audio"]["output"]["voice"] == "cedar"
    assert "Twenty a day" in cfg["instructions"]  # option A baseline: everything in the prompt
    started = read_log(settings, sid)[0]
    assert started["kind"] == "session_started" and started["call_id"] == "rtc_abc123"
    assert started["pipeline"] == "live"
    assert started["metered"] is False  # relay transport in these tests: no sideband books the cost


def test_controller_mode_turns_off_auto_response(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, mode="controller")
    assert r.status_code == 200, r.text
    cfg = fake_openai.requests[0]["session"]
    td = cfg["audio"]["input"]["turn_detection"]
    assert td["create_response"] is False and td["interrupt_response"] is True
    assert "Twenty a day" not in cfg["instructions"]


def test_live_voice_interruption_can_be_disabled(settings, fake_openai, monkeypatch):
    monkeypatch.setenv("LIVE_INTERRUPT_RESPONSE", "0")
    disabled = Settings.from_env(None).live_interrupt_response
    c = client_for(with_(settings, live_interrupt_response=disabled), fake_openai)
    assert start(c, mode="controller").status_code == 200
    cfg = fake_openai.requests[0]["session"]
    assert cfg["audio"]["input"]["turn_detection"]["interrupt_response"] is False


def test_persona_voice_and_voice_override(settings, fake_openai):
    c = client_for(settings, fake_openai)
    assert start(c, persona="anxious", mode="prompt").status_code == 200
    assert fake_openai.requests[-1]["session"]["audio"]["output"]["voice"] == "ash"
    c2 = client_for(with_(settings, voice="marin"), fake_openai)
    assert start(c2, persona="anxious", mode="prompt").status_code == 200
    assert fake_openai.requests[-1]["session"]["audio"]["output"]["voice"] == "marin"


def test_transcription_fallback_on_no_access(settings):
    class NoAccess(FakeOpenAI):
        def handler(self, request):
            import httpx
            r = super().handler(request)
            if self.requests[-1]["session"]["audio"]["input"]["transcription"]["model"] == "gpt-realtime-whisper":
                return httpx.Response(404, json={"error": {"message": "The model `gpt-realtime-whisper` does not exist or you do not have access to it."}})
            return r

    r = start(client_for(settings, NoAccess()), mode="prompt")
    assert r.status_code == 200 and r.headers["x-transcribe-model"] == "gpt-transcribe"


def test_transcription_model_fallback(settings):
    fake = FakeOpenAI(reject_models=("gpt-realtime-whisper", "gpt-transcribe"))
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 200, r.text
    assert [q["session"]["audio"]["input"]["transcription"]["model"] for q in fake.requests] == [
        "gpt-realtime-whisper", "gpt-transcribe", "gpt-4o-mini-transcribe"]
    assert r.headers["x-transcribe-model"] == "gpt-4o-mini-transcribe"


def test_transcription_prompt_fallback(settings):
    class NoPrompt(FakeOpenAI):
        def handler(self, request):
            import httpx
            r = super().handler(request)
            if "prompt" in self.requests[-1]["session"]["audio"]["input"]["transcription"]:
                return httpx.Response(400, json={"error": {"message": "Unknown parameter: 'session.audio.input.transcription.prompt'.",
                                                           "param": "session.audio.input.transcription.prompt"}})
            return r

    fake = NoPrompt()
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 200, r.text
    last = fake.requests[-1]["session"]["audio"]["input"]["transcription"]
    assert "prompt" not in last and last["model"] == "gpt-realtime-whisper"  # same model, just without the hint


def test_language_field_fallback(settings):
    fake = FakeOpenAI(reject_language=True)
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 200, r.text
    assert "language" not in fake.requests[-1]["session"]["audio"]["input"]["transcription"]


def test_all_transcription_models_rejected_is_an_error(settings):
    fake = FakeOpenAI(reject_models=("gpt-realtime-whisper", "gpt-transcribe", "gpt-4o-mini-transcribe"))
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 502
    assert "rejected" in r.json()["detail"]


class GatewayTimeouts(FakeOpenAI):
    """OpenAI's gateway answers 504 with an HTML page for the first `fails` call creations (28 Nov)."""

    def __init__(self, fails: int):
        super().__init__()
        self.fails = fails

    def handler(self, request):
        import httpx
        r = super().handler(request)
        if len(self.requests) <= self.fails:
            return httpx.Response(504, text="<!DOCTYPE html><html><head><title>api.openai.com | 504: Gateway time-out</title>")
        return r


def test_a_gateway_timeout_is_retried_once_without_the_hint(settings):
    fake = GatewayTimeouts(fails=1)
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 200, r.text
    first, second = (q["session"]["audio"]["input"]["transcription"] for q in fake.requests)
    assert "prompt" in first and "prompt" not in second


def test_a_lasting_gateway_timeout_is_a_short_readable_error(settings):
    fake = GatewayTimeouts(fails=5)
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 502 and len(fake.requests) == 2  # one retry, no more
    detail = r.json()["detail"]
    assert "504" in detail and "turn-by-turn" in detail and "<html" not in detail.lower()


def test_upstream_auth_error_is_reported_without_the_key(settings):
    class Leaky(FakeOpenAI):
        def handler(self, request):
            import httpx
            return httpx.Response(401, json={"error": {"message": "Incorrect API key provided: sk-proj-****abcd."}})

    r = start(client_for(settings, Leaky()), mode="prompt")
    assert r.status_code == 502
    assert "401" in r.json()["detail"] and "abcd" not in r.json()["detail"]


def test_bad_inputs(settings, fake_openai):
    c = client_for(settings, fake_openai)
    assert start(c, mode="magic").status_code == 400
    assert start(c, case="nope").status_code == 404
    assert start(c, persona="nobody").status_code == 404
    assert c.post("/api/session", content="hello", headers={"Content-Type": "application/sdp"}).status_code == 400
    # text/plain would let any website open calls on our key without a CORS preflight
    assert c.post("/api/session", content=SDP_OFFER, headers={"Content-Type": "text/plain"}).status_code == 415
    assert c.post("/api/session", content="v=" + "x" * 70_000, headers={"Content-Type": "application/sdp"}).status_code == 413
    assert fake_openai.requests == []


def test_live_pipeline_can_be_switched_off(settings, fake_openai):
    c = client_for(with_(settings, allowed_pipelines=("turn",), voice_pipeline="turn"), fake_openai)
    assert c.get("/api/config").json()["pipelines"] == ["turn"]
    assert start(c, mode="prompt").status_code == 403
    assert fake_openai.requests == []


def test_live_call_needs_budget(settings, fake_openai):
    c = client_for(with_(settings, budget_opening_usd="20"), fake_openai)  # the $20 cap is already spent
    r = start(c, mode="prompt")
    assert r.status_code == 402
    assert fake_openai.requests == []


def test_access_code_and_public_server(settings, fake_openai):
    c = client_for(with_(settings, access_code="letmein"), fake_openai)
    assert start(c, mode="prompt").status_code == 401
    r = c.post("/api/session", params={"mode": "prompt"}, content=SDP_OFFER,
               headers={"Content-Type": "application/sdp", "X-Access-Code": "letmein"})
    assert r.status_code == 200
    public = client_for(with_(settings, require_access_code=True), fake_openai)
    assert start(public, mode="prompt").status_code == 503


def test_noise_reduction_is_optional(settings, fake_openai):
    start(client_for(settings, fake_openai), mode="prompt")
    assert "noise_reduction" not in fake_openai.requests[-1]["session"]["audio"]["input"]
    start(client_for(with_(settings, noise_reduction="near_field"), fake_openai), mode="prompt")
    assert fake_openai.requests[-1]["session"]["audio"]["input"]["noise_reduction"] == {"type": "near_field"}


def test_turn_endpoint_refuses_a_live_call(settings, fake_openai):
    c = client_for(settings, fake_openai)
    sid = start(c, mode="controller").headers["x-session-id"]
    r = c.post(f"/api/session/{sid}/turn/{uuid.uuid4()}", content=b"RIFF", headers={"Content-Type": "audio/wav"})
    assert r.status_code == 409


def relay(c, sid, *events):
    return c.post(f"/api/session/{sid}/events", json={"events": list(events)})


def test_relay_runs_the_controller(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, mode="controller")
    assert r.headers["x-transport"] == "relay"
    sid = r.headers["x-session-id"]
    assert relay(c, sid, {"type": "input_audio_buffer.committed", "item_id": "u1"}).json() == {"client_events": []}
    out = relay(c, sid, {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Does it spread anywhere?"}).json()
    assert [e["type"] for e in without_mood_notes(out["client_events"])] == ["conversation.item.create", "response.create"]
    ctrl = [x for x in read_log(settings, sid) if x["kind"] == "controller"]
    assert ctrl[0]["unlocked_now"][0]["fact"] == "radiation"
    assert c.post(f"/api/session/{sid}/end").status_code == 200
    assert read_log(settings, sid)[-1]["unlocked"] == ["radiation"]


def test_relay_refuses_bad_requests(settings, fake_openai):
    c = client_for(settings, fake_openai)
    prompt_sid = start(c, mode="prompt").headers["x-session-id"]
    assert relay(c, prompt_sid, {"type": "x"}).status_code == 404  # no controller in baseline mode
    turn_sid = c.post("/api/session", params={"mode": "controller"}, json={}).json()["sessionId"]
    assert relay(c, turn_sid, {"type": "x"}).status_code == 404  # not a live call
    sid = start(c, mode="controller").headers["x-session-id"]
    assert c.post(f"/api/session/{sid}/events", json={"nope": 1}).status_code == 400
    assert relay(c, sid, *[{"type": "x"}] * 21).status_code == 400
    assert relay(c, sid, "not-an-event", {"no_type": 1}).json() == {"client_events": []}


def test_relay_is_off_when_the_server_uses_the_sideband(settings, fake_openai):
    c = client_for(with_(settings, controller_transport="sideband"), fake_openai)
    r = start(c, mode="controller")
    assert r.headers["x-transport"] == "sideband"
    assert relay(c, r.headers["x-session-id"], {"type": "x"}).status_code == 409
    assert read_log(settings, r.headers["x-session-id"])[0]["metered"] is True
    c.post(f"/api/session/{r.headers['x-session-id']}/end")  # cancels the sideband task


def test_end_session(settings, fake_openai):
    c = client_for(settings, fake_openai)
    sid = start(c, mode="prompt").headers["x-session-id"]
    assert c.post(f"/api/session/{sid}/end").status_code == 200
    assert read_log(settings, sid)[-1]["kind"] == "session_ended"
    assert c.post(f"/api/session/{sid}/end").status_code == 404


def test_random_patient_on_a_live_call(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, case="random", persona="random", mode="prompt")
    assert r.status_code == 200
    assert r.headers["x-random"] == "1" and r.headers["x-case"] and r.headers["x-persona"]
    started = read_log(settings, r.headers["x-session-id"])[0]
    assert (started["case"], started["persona"], started["random"]) == (r.headers["x-case"], r.headers["x-persona"], True)


def test_personality_changed_on_the_setup_screen(settings, fake_openai):
    """traits: this session's personality, for testing how the model plays it."""
    c = client_for(settings, fake_openai)
    cfg = c.get("/api/config").json()
    assert {"levels", "humour", "cefr", "style", "voices", "axes"} <= set(cfg["persona_options"])
    chest = next(x for x in cfg["cases"] if x["id"] == "chest_pain_driver")
    base = next(p for p in chest["personas"] if p["id"] == "downplayer")
    assert {"hexaco", "humour", "cefr", "speaking_style", "opening_line"} <= set(base)
    traits = {"hexaco": {"emotionality": "high"}, "humour": "playful", "voice": "verse", "speaking_style": "Talks in very short bursts."}
    r = start(c, case="chest_pain_driver", persona="downplayer", mode="prompt", traits=json.dumps(traits))
    assert r.status_code == 200, r.text
    sent = fake_openai.requests[-1]["session"]
    assert "Humour: playful." in sent["instructions"] and "Talks in very short bursts." in sent["instructions"]
    assert sent["audio"]["output"]["voice"] == "verse"
    logged = read_log(settings, r.headers["x-session-id"])[0]["persona_override"]
    assert logged["humour"] == "playful" and logged["hexaco"]["emotionality"] == "high"
    assert logged["hexaco"]["honesty"] == base["hexaco"]["honesty"]  # the other axes stay as the case has them
    # unchanged values don't count as changes
    same = start(c, case="chest_pain_driver", persona="downplayer", mode="prompt", traits=json.dumps({"cefr": base["cefr"]}))
    assert read_log(settings, same.headers["x-session-id"])[0].get("persona_override") is None


def test_personality_changes_are_limited_to_traits(settings, fake_openai):
    c = client_for(settings, fake_openai)

    def bad(traits):
        return start(c, mode="prompt", traits=traits).status_code

    assert bad(json.dumps({"facts": []})) == 400  # never the medicine
    assert bad(json.dumps({"name": "Someone"})) == 400
    assert bad(json.dumps({"hexaco": {"honesty": "extreme"}})) == 400
    assert bad(json.dumps({"voice": "robot"})) == 400
    assert bad(json.dumps({"opening_line": "x" * 300})) == 400
    assert bad(json.dumps({"speaking_style": "  "})) == 400
    assert bad("{not json") == 400
    assert bad(json.dumps(["humour"])) == 400
    assert fake_openai.requests == []
