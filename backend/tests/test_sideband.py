"""End-to-end sideband loop against a fake OpenAI Realtime WebSocket server."""

import asyncio
import json
from http import HTTPStatus

from websockets.asyncio.server import serve

from app.config import REPO_DIR, Settings
from app.controller import ControllerSession
from app.logs import SessionLog, new_session_id
from app.sessions import Session
from app.sideband import run_sideband

from .conftest import without_mood_notes

STUDENT_ASKS = [
    {"type": "input_audio_buffer.speech_started", "item_id": "u1"},
    {"type": "input_audio_buffer.speech_stopped", "item_id": "u1"},
    {"type": "input_audio_buffer.committed", "item_id": "u1"},
    {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Does it spread anywhere?"},
]


def make_session(tmp_path, case):
    slog = SessionLog(tmp_path, new_session_id())
    persona = case.persona("downplayer")
    s = Session(slog.session_id, case, persona, "controller", slog, call_id="rtc_1")
    s.controller = ControllerSession(case, persona, log=lambda kind, **f: slog.write(kind, **f))
    return s


def records(session):
    return [json.loads(line) for line in session.log.path.read_text(encoding="utf-8").splitlines()]


class FakeOpenAI:
    """Connection number `accept` plays the student's question and collects what the
    controller sends. `statuses` refuses given connections; any later connection gets 404,
    like a call that has ended."""

    def __init__(self, first_status=None, accept=1, statuses=None, play=True):
        self.connections = 0
        self.received = []
        self.statuses = dict(statuses or {})
        if first_status:
            self.statuses[1] = first_status
        self.accept = accept
        self.play = play
        self.request_path = None
        self.auth = None

    def process_request(self, connection, request):
        self.connections += 1
        self.request_path = request.path
        self.auth = request.headers.get("Authorization")
        if self.connections in self.statuses:
            return connection.respond(self.statuses[self.connections], "nope\n")
        if self.accept is not None and self.connections > self.accept:
            return connection.respond(HTTPStatus.NOT_FOUND, "call ended\n")
        return None

    async def handler(self, ws):
        if not self.play:
            await ws.close()
            return
        for ev in STUDENT_ASKS:
            await ws.send(json.dumps(ev))
        while not any(e["type"] == "response.create" for e in self.received) and len(self.received) < 4:
            self.received.append(json.loads(await asyncio.wait_for(ws.recv(), 2)))  # a mood note may come too
        await ws.send(json.dumps({"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}}))
        await ws.close()


async def run_against(fake, tmp_path, case):
    async with serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request) as server:
        port = server.sockets[0].getsockname()[1]
        s = Settings(openai_api_key="sk-test", openai_ws_url=f"ws://127.0.0.1:{port}/v1/realtime", cases_dir=REPO_DIR / "cases", log_dir=tmp_path)
        session = make_session(tmp_path, case)
        await asyncio.wait_for(run_sideband(session, s), 10)
        return session


async def test_sideband_unlocks_and_answers(tmp_path, case):
    fake = FakeOpenAI()
    session = await run_against(fake, tmp_path, case)
    assert fake.request_path == "/v1/realtime?call_id=rtc_1"
    assert fake.auth == "Bearer sk-test"
    assert [e["type"] for e in without_mood_notes(fake.received)] == ["conversation.item.create", "response.create"]
    assert "left arm" in fake.received[0]["item"]["content"][0]["text"]
    kinds = [(r["kind"], r.get("state")) for r in records(session)]
    assert kinds[0] == ("sideband", "connected")
    assert ("controller", None) in kinds
    assert kinds[-2:] == [("sideband", "closed"), ("sideband", "call_ended")]  # reconnect -> 404 -> the call is over
    ctrl = next(r for r in records(session) if r["kind"] == "controller")
    assert ctrl["unlocked_now"] == [{"fact": "radiation", "via": "trigger 'spread*'"}]
    assert session.info["sideband"] == "ended"


async def test_controller_bug_does_not_kill_the_sideband(tmp_path, case):
    fake = FakeOpenAI()
    original = ControllerSession.handle

    def flaky(self, event):
        if event.get("type") == "input_audio_buffer.speech_started":
            raise RuntimeError("boom")
        return original(self, event)

    ControllerSession.handle = flaky
    try:
        session = await run_against(fake, tmp_path, case)
    finally:
        ControllerSession.handle = original
    assert [e["type"] for e in without_mood_notes(fake.received)] == ["conversation.item.create", "response.create"]
    assert any(r["kind"] == "controller_error" for r in records(session))


async def test_sideband_refused_at_start_gives_up_quickly(tmp_path, case):
    fake = FakeOpenAI(first_status=HTTPStatus.FORBIDDEN)
    session = await run_against(fake, tmp_path, case)
    assert fake.connections == 1
    rec = records(session)[-1]
    assert rec["kind"] == "sideband" and rec["state"] == "rejected" and rec["status"] == 403


async def test_first_connect_not_ready_is_retried(tmp_path, case):
    """The call may not be attachable the moment we create it: retry, don't give up."""
    fake = FakeOpenAI(statuses={1: HTTPStatus.NOT_FOUND}, accept=2)
    session = await run_against(fake, tmp_path, case)
    assert [e["type"] for e in without_mood_notes(fake.received)] == ["conversation.item.create", "response.create"]
    states = [r.get("state") for r in records(session) if r["kind"] == "sideband"]
    assert states == ["not_ready", "connected", "closed", "call_ended"]


async def test_a_server_that_keeps_closing_is_given_up_on(tmp_path, case, monkeypatch):
    import app.sideband as sb

    monkeypatch.setattr(sb, "RETRY_DELAYS", (0.01, 0.01, 0.01))
    fake = FakeOpenAI(accept=None, play=False)  # accepts every connection and closes it at once
    session = await run_against(fake, tmp_path, case)
    assert fake.connections == 4
    assert records(session)[-1]["state"] == "gave_up"


async def test_notes_survive_a_broken_send():
    from app.sideband import _send_all

    class Breaks:
        def __init__(self):
            self.sent = []

        async def send(self, msg):
            if len(self.sent) == 1:
                raise ConnectionError("dropped")
            self.sent.append(msg)

    note = {"type": "conversation.item.create", "item": {"x": 1}}
    outbox = []
    try:
        await _send_all(Breaks(), [note, dict(note, item={"x": 2}), {"type": "response.create"}], outbox)
    except ConnectionError:
        pass
    assert outbox == [dict(note, item={"x": 2})]  # the unsent note is kept, the stale create is not


async def test_sideband_stops_when_the_session_ends(tmp_path, case):
    fake = FakeOpenAI()
    async with serve(fake.handler, "127.0.0.1", 0, process_request=fake.process_request) as server:
        port = server.sockets[0].getsockname()[1]
        s = Settings(openai_api_key="sk-test", openai_ws_url=f"ws://127.0.0.1:{port}/v1/realtime", log_dir=tmp_path)
        session = make_session(tmp_path, case)
        session.ended = True
        await asyncio.wait_for(run_sideband(session, s), 2)
    assert fake.connections == 0
