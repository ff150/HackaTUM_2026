import json

from fastapi.testclient import TestClient

from app.main import create_app

from .conftest import SDP_OFFER, with_


def client_for(settings, fake):
    return TestClient(create_app(settings, http_transport=fake.transport()))


def read_log(settings, sid):
    path = settings.log_dir / f"{sid}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def start(client, **params):
    return client.post("/api/session", params=params, json={})


def test_health_and_config(settings, fake_openai):
    c = client_for(settings, fake_openai)
    assert c.get("/api/health").json()["has_key"] is True
    cfg = c.get("/api/config").json()
    assert cfg["default_case"] == "chest_pain_driver"
    case = next(x for x in cfg["cases"] if x["id"] == "chest_pain_driver")
    assert [p["id"] for p in case["personas"]] == ["downplayer", "anxious"]
    assert cfg["pricing"]["realtime"]["text_in_cached"] == 0.06
    assert (cfg["vad_threshold"], cfg["vad_prefix_ms"], cfg["vad_silence_ms"]) == (0.8, 300, 900)
    assert cfg["has_key"] is True and "sk-test" not in json.dumps(cfg)
    assert {s["licence"] for s in case["sources"]}  # attribution reaches the UI
    assert all(set(s) == {"name", "url", "licence"} for s in case["sources"])  # not used_for: it can describe facts
    assert client_for(with_(settings, openai_api_key=""), fake_openai).get("/api/config").json()["has_key"] is False
    # The browser must never receive case facts.
    assert "Twenty a day" not in json.dumps(cfg)
    # the controller's noise rule, for the browser's watchdog
    assert "okay" in cfg["noise"]["words"] and "thank you" in cfg["noise"]["phrases"]


def test_missing_key(settings, fake_openai):
    r = start(client_for(with_(settings, openai_api_key=""), fake_openai))
    assert r.status_code == 503


def test_bad_inputs(settings, fake_openai):
    c = client_for(settings, fake_openai)
    assert start(c, mode="magic").status_code == 400
    assert start(c, case="nope").status_code == 404
    assert start(c, persona="nobody").status_code == 404
    # With the live pipeline switched off, an SDP offer can't open a billable call.
    turn_only = client_for(with_(settings, allowed_pipelines=("turn",), voice_pipeline="turn"), fake_openai)
    assert turn_only.post("/api/session", content=SDP_OFFER, headers={"Content-Type": "application/sdp"}).status_code == 403
    assert c.post("/api/session", content="hello", headers={"Content-Type": "text/plain"}).status_code == 415
    assert fake_openai.requests == []


def test_paid_session_requires_metered_model_in_config(settings, fake_openai):
    c = client_for(with_(settings, transcribe_models=("gpt-realtime-whisper",)), fake_openai)
    r = start(c)
    assert r.status_code == 503
    assert "TRANSCRIBE_MODELS" in r.json()["detail"]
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
    r = c.post("/api/session", params={"mode": "prompt"}, json={},
               headers={"X-Access-Code": "letmein"})
    assert r.status_code == 200


def test_public_server_refuses_sessions_without_an_access_code(settings, fake_openai):
    c = client_for(with_(settings, require_access_code=True), fake_openai)
    r = start(c, mode="prompt")
    assert r.status_code == 503 and "ACCESS_CODE" in r.json()["detail"]
    assert fake_openai.requests == []
    c2 = client_for(with_(settings, require_access_code=True, access_code="x"), fake_openai)
    ok = c2.post("/api/session", params={"mode": "prompt"}, json={},
                 headers={"X-Access-Code": "x"})
    assert ok.status_code == 200


def test_browser_log(settings, fake_openai):
    c = client_for(settings, fake_openai)
    sid = start(c, mode="prompt").json()["sessionId"]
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


def test_end_session(settings, fake_openai):
    c = client_for(settings, fake_openai)
    sid = start(c, mode="prompt").json()["sessionId"]
    assert c.post(f"/api/session/{sid}/end").status_code == 200
    assert read_log(settings, sid)[-1]["kind"] == "session_ended"
    assert c.post(f"/api/session/{sid}/end").status_code == 404


def test_random_patient(settings, fake_openai):
    """case=random / persona=random: the server picks, says what it picked, and logs it."""
    c = client_for(settings, fake_openai)
    cases = {x["id"]: [p["id"] for p in x["personas"]] for x in c.get("/api/config").json()["cases"]}
    for _ in range(6):
        r = start(c, case="random", persona="random", mode="controller").json()
        assert r["random"] is True and r["persona"] in cases[r["case"]]
        assert read_log(settings, r["sessionId"])[0]["random"] is True
    # avoid the cases just played while others are left
    keep = sorted(cases)[0]
    avoid = ",".join(x for x in cases if x != keep)
    assert {start(c, case="random", avoid=avoid).json()["case"] for _ in range(5)} == {keep}
    # a fixed case with a random persona
    r = start(c, case="chest_pain_driver", persona="random").json()
    assert r["case"] == "chest_pain_driver" and r["persona"] in cases["chest_pain_driver"]
    assert start(c).json()["random"] is False


def test_turn_session_uses_the_changed_personality(settings, fake_openai):
    c = client_for(settings, fake_openai)
    r = start(c, mode="controller", persona="downplayer", traits=json.dumps({"style": "verbose", "cefr": "A2", "voice": "ash"}))
    assert r.status_code == 200, r.text
    sid = r.json()["sessionId"]
    assert r.json()["voice"] == "ash"
    assert read_log(settings, sid)[0]["persona_override"] == {"cefr": "A2", "style": "verbose", "voice": "ash"}
    session = c.app.state.sessions.get(sid)
    assert (session.persona.style, session.persona.cefr) == ("verbose", "A2")  # each turn's prompt is built from it
