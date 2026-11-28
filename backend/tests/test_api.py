import json

from fastapi.testclient import TestClient

from app.main import create_app

from .conftest import SDP_ANSWER, SDP_OFFER, FakeOpenAI, with_


def client_for(settings, fake):
    return TestClient(create_app(settings, http_transport=fake.transport()))


def read_log(settings, sid):
    path = settings.log_dir / f"{sid}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def start(client, **params):
    return client.post("/api/session", params=params, content=SDP_OFFER, headers={"Content-Type": "application/sdp"})


def test_health_and_config(settings, fake_openai):
    c = client_for(settings, fake_openai)
    assert c.get("/api/health").json()["has_key"] is True
    cfg = c.get("/api/config").json()
    assert cfg["default_case"] == "chest_pain_driver"
    case = next(x for x in cfg["cases"] if x["id"] == "chest_pain_driver")
    assert [p["id"] for p in case["personas"]] == ["downplayer", "anxious"]
    assert cfg["pricing"]["realtime"]["text_in_cached"] == 0.06
    assert cfg["has_key"] is True and "sk-test" not in json.dumps(cfg)
    assert {s["licence"] for s in case["sources"]}  # attribution reaches the UI
    assert all(set(s) == {"name", "url", "licence"} for s in case["sources"])  # not used_for: it can describe facts
    assert client_for(with_(settings, openai_api_key=""), fake_openai).get("/api/config").json()["has_key"] is False
    # The browser must never receive case facts.
    assert "Twenty a day" not in json.dumps(cfg)
    # the controller's noise rule, for the browser's watchdog
    assert "okay" in cfg["noise"]["words"] and "thank you" in cfg["noise"]["phrases"]


def test_session_prompt_mode(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, mode="prompt")
    assert r.status_code == 200, r.text
    assert r.text == SDP_ANSWER
    assert r.headers["content-type"].startswith("application/sdp")
    assert r.headers["x-call-id"] == "rtc_abc123"
    assert r.headers["x-mode"] == "prompt"
    sid = r.headers["x-session-id"]
    sent = fake_openai.requests[0]
    assert sent["sdp"] == SDP_OFFER.rstrip("\r\n")
    cfg = sent["session"]
    assert cfg["model"] == "gpt-realtime-2.1-mini"
    td = cfg["audio"]["input"]["turn_detection"]
    assert td == {"type": "server_vad", "threshold": 0.8, "prefix_padding_ms": 300, "silence_duration_ms": 500, "create_response": True, "interrupt_response": True}
    assert cfg["audio"]["input"]["transcription"] == {"model": "gpt-realtime-whisper", "language": "en"}
    assert cfg["audio"]["output"]["voice"] == "cedar"
    assert "Twenty a day" in cfg["instructions"]  # option A baseline: everything in the prompt
    started = read_log(settings, sid)[0]
    assert started["kind"] == "session_started" and started["call_id"] == "rtc_abc123"


def test_controller_mode_turns_off_auto_response(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, mode="controller")
    assert r.status_code == 200, r.text
    cfg = fake_openai.requests[0]["session"]
    assert cfg["audio"]["input"]["turn_detection"]["create_response"] is False
    assert "Twenty a day" not in cfg["instructions"]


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

    fake = NoAccess()
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 200 and r.headers["x-transcribe-model"] == "gpt-transcribe"


def test_transcription_model_fallback(settings):
    fake = FakeOpenAI(reject_models=("gpt-realtime-whisper", "gpt-transcribe"))
    r = start(client_for(settings, fake), mode="prompt")
    assert r.status_code == 200, r.text
    assert [q["session"]["audio"]["input"]["transcription"]["model"] for q in fake.requests] == [
        "gpt-realtime-whisper", "gpt-transcribe", "gpt-4o-mini-transcribe"]
    assert r.headers["x-transcribe-model"] == "gpt-4o-mini-transcribe"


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


def test_upstream_auth_error_is_reported(settings):
    r = start(client_for(settings, FakeOpenAI(status=401)), mode="prompt")
    assert r.status_code == 502
    assert "401" in r.json()["detail"]


def test_missing_key(settings, fake_openai):
    r = start(client_for(with_(settings, openai_api_key=""), fake_openai))
    assert r.status_code == 503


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


def test_a_broken_case_file_does_not_take_the_app_down(settings, fake_openai, tmp_path):
    import shutil

    cases = tmp_path / "cases"
    cases.mkdir()
    shutil.copy(settings.cases_dir / "chest_pain_driver.json", cases)
    (cases / "draft.json").write_text('{"id": "draft", "title": "half written"', encoding="utf-8")
    (cases / "other.json").write_text("[]", encoding="utf-8")
    c = client_for(with_(settings, cases_dir=cases), fake_openai)
    cfg = c.get("/api/config").json()
    assert [x["id"] for x in cfg["cases"]] == ["chest_pain_driver"]
    assert set(cfg["case_errors"]) == {"draft.json", "other.json"}
    assert start(c, case="draft", mode="prompt").status_code == 422
    assert start(c, case="other", mode="prompt").status_code == 422


def test_baseline_mode_can_be_switched_off(settings, fake_openai):
    c = client_for(with_(settings, disclosure_mode="controller", allowed_modes=("controller",)), fake_openai)
    assert c.get("/api/config").json()["modes"] == ["controller"]
    assert start(c, mode="prompt").status_code == 403
    assert start(c, mode="controller").status_code == 200


def test_access_code(settings, fake_openai):
    c = client_for(with_(settings, access_code="letmein"), fake_openai)
    assert c.get("/api/config").json()["access_code_required"] is True
    assert start(c, mode="prompt").status_code == 401
    r = c.post("/api/session", params={"mode": "prompt"}, content=SDP_OFFER,
               headers={"Content-Type": "application/sdp", "X-Access-Code": "letmein"})
    assert r.status_code == 200


def test_public_server_refuses_sessions_without_an_access_code(settings, fake_openai):
    c = client_for(with_(settings, require_access_code=True), fake_openai)
    r = start(c, mode="prompt")
    assert r.status_code == 503 and "ACCESS_CODE" in r.json()["detail"]
    assert fake_openai.requests == []
    c2 = client_for(with_(settings, require_access_code=True, access_code="x"), fake_openai)
    ok = c2.post("/api/session", params={"mode": "prompt"}, content=SDP_OFFER,
                 headers={"Content-Type": "application/sdp", "X-Access-Code": "x"})
    assert ok.status_code == 200


def test_upstream_error_hides_the_key(settings):
    class Leaky(FakeOpenAI):
        def handler(self, request):
            import httpx
            return httpx.Response(401, json={"error": {"message": "Incorrect API key provided: sk-proj-****abcd."}})

    r = start(client_for(settings, Leaky()), mode="prompt")
    assert r.status_code == 502
    assert "abcd" not in r.json()["detail"]


def test_noise_reduction_is_optional(settings, fake_openai):
    start(client_for(settings, fake_openai), mode="prompt")
    assert "noise_reduction" not in fake_openai.requests[-1]["session"]["audio"]["input"]
    start(client_for(with_(settings, noise_reduction="near_field"), fake_openai), mode="prompt")
    assert fake_openai.requests[-1]["session"]["audio"]["input"]["noise_reduction"] == {"type": "near_field"}


def test_browser_log(settings, fake_openai):
    c = client_for(settings, fake_openai)
    sid = start(c, mode="prompt").headers["x-session-id"]
    ok = c.post("/api/log", json={"session_id": sid, "kind": "turn", "turn": 1, "student_text": "Do you smoke?", "BadKey": 1})
    assert ok.status_code == 200
    rec = read_log(settings, sid)[-1]
    assert rec["kind"] == "turn" and rec["source"] == "browser" and rec["turn"] == 1
    assert "BadKey" not in rec
    # Browser can't forge server records, write to unknown sessions or escape the log dir.
    assert c.post("/api/log", json={"session_id": sid, "kind": "session_started"}).status_code == 400
    assert c.post("/api/log", json={"session_id": "0" * 32, "kind": "turn"}).status_code == 404
    assert c.post("/api/log", json={"session_id": "../../evil", "kind": "turn"}).status_code == 404
    assert c.post("/api/log", content="x" * 70_000).status_code == 413
    assert c.post("/api/log", json=[1, 2]).status_code == 400
    # Reserved or odd keys must not crash the writer or overwrite the header
    assert c.post("/api/log", json={"session_id": sid, "kind": "turn", "source": "x", "self": 1, "ts": 0, "ok_key": 1}).status_code == 200
    rec = read_log(settings, sid)[-1]
    assert rec["source"] == "browser" and rec["self"] == 1 and rec["ts"] != 0 and rec["ok_key"] == 1
    assert c.post("/api/log", json={"session_id": sid, "kind": []}).status_code == 400
    assert c.post("/api/log", json={"session_id": sid, "kind": "turn", "bad\n": 1}).status_code == 200
    assert "bad\n" not in read_log(settings, sid)[-1]


def relay(c, sid, *events):
    return c.post(f"/api/session/{sid}/events", json={"events": list(events)})


def test_relay_runs_the_controller(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, mode="controller")
    assert r.headers["x-transport"] == "relay"
    sid = r.headers["x-session-id"]
    assert relay(c, sid, {"type": "input_audio_buffer.committed", "item_id": "u1"}).json() == {"client_events": []}
    out = relay(c, sid, {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Does it spread anywhere?"}).json()
    assert [e["type"] for e in out["client_events"]] == ["conversation.item.create", "response.create"]
    ctrl = [x for x in read_log(settings, sid) if x["kind"] == "controller"]
    assert ctrl[0]["unlocked_now"][0]["fact"] == "radiation"
    assert c.post(f"/api/session/{sid}/end").status_code == 200
    assert read_log(settings, sid)[-1]["unlocked"] == ["radiation"]


def test_relay_refuses_bad_requests(settings, fake_openai):
    c = client_for(settings, fake_openai)
    prompt_sid = start(c, mode="prompt").headers["x-session-id"]
    assert relay(c, prompt_sid, {"type": "x"}).status_code == 404  # no controller in baseline mode
    sid = start(c, mode="controller").headers["x-session-id"]
    assert c.post(f"/api/session/{sid}/events", json={"nope": 1}).status_code == 400
    assert relay(c, sid, *[{"type": "x"}] * 21).status_code == 400
    assert relay(c, sid, "not-an-event", {"no_type": 1}).json() == {"client_events": []}


def test_relay_is_off_when_the_server_uses_the_sideband(settings, fake_openai):
    c = client_for(with_(settings, controller_transport="sideband"), fake_openai)
    r = start(c, mode="controller")
    assert r.headers["x-transport"] == "sideband"
    assert relay(c, r.headers["x-session-id"], {"type": "x"}).status_code == 409
    c.post(f"/api/session/{r.headers['x-session-id']}/end")  # cancels the sideband task


def test_end_session(settings, fake_openai):
    c = client_for(settings, fake_openai)
    sid = start(c, mode="prompt").headers["x-session-id"]
    assert c.post(f"/api/session/{sid}/end").status_code == 200
    assert read_log(settings, sid)[-1]["kind"] == "session_ended"
    assert c.post(f"/api/session/{sid}/end").status_code == 404
