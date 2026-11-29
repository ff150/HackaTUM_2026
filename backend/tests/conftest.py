from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.cases import load_case
from app.config import REPO_DIR, Settings

SDP_OFFER = "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\n"
SDP_ANSWER = "v=0\r\no=- 9 9 IN IP4 10.0.0.1\r\ns=answer\r\n"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        openai_api_key="sk-test",
        openai_base_url="https://openai.test",
        cases_dir=REPO_DIR / "cases",
        default_case="chest_pain_driver",
        shown_cases=(),  # all
        log_dir=tmp_path / "logs",
        disclosure_mode="prompt",
        controller_transport="relay",  # no real WebSocket in API tests; test_sideband.py covers it
        openai_ws_url="ws://127.0.0.1:9/v1/realtime",
    )


@pytest.fixture
def case():
    return load_case(REPO_DIR / "cases", "chest_pain_driver")


class FakeOpenAI:
    """Records /v1/realtime/calls requests; rejects the listed transcription models."""

    def __init__(self, reject_models: tuple[str, ...] = (), reject_language: bool = False, status: int = 201):
        self.reject_models = reject_models
        self.reject_language = reject_language
        self.status = status
        self.requests: list[dict] = []
        self.hangups: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test"
        if request.url.path.endswith("/hangup"):  # the server ends a live call (budget cap)
            self.hangups.append(request.url.path.split("/")[-2])
            return httpx.Response(200, json={})
        assert request.url.path == "/v1/realtime/calls"
        fields = parse_multipart(request)
        session = json.loads(fields["session"])
        self.requests.append({"sdp": fields["sdp"], "session": session})
        tr = session["audio"]["input"]["transcription"]
        if tr["model"] in self.reject_models:
            return httpx.Response(400, json={"error": {"message": f"Invalid value: '{tr['model']}'.", "param": "session.audio.input.transcription.model"}})
        if self.reject_language and "language" in tr:
            return httpx.Response(400, json={"error": {"message": "Unknown parameter: 'session.audio.input.transcription.language'.", "param": "session.audio.input.transcription.language"}})
        if self.status >= 400:
            return httpx.Response(self.status, json={"error": {"message": "Incorrect API key provided"}})
        return httpx.Response(self.status, text=SDP_ANSWER, headers={"Location": "/v1/realtime/calls/rtc_abc123"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def parse_multipart(request: httpx.Request) -> dict[str, str]:
    ctype = request.headers["content-type"]
    boundary = ctype.split("boundary=")[1].encode()
    out = {}
    for part in request.content.split(b"--" + boundary):
        if b"Content-Disposition" not in part:
            continue
        head, _, body = part.partition(b"\r\n\r\n")
        name = head.split(b'name="')[1].split(b'"')[0].decode()
        out[name] = body.rstrip(b"\r\n").decode()
    return out


@pytest.fixture
def fake_openai() -> FakeOpenAI:
    return FakeOpenAI()


def with_(settings: Settings, **kw) -> Settings:
    return replace(settings, **kw)


def without_mood_notes(events: list[dict]) -> list[dict]:
    """Drop the patient's private mood notes (mood.py), for tests that check the controller's other events."""
    return [e for e in events if "How you feel now:" not in json.dumps(e)]
