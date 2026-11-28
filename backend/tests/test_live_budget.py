"""Budget for live calls: real usage booked by the sideband, cutoff at the cap."""

import asyncio
import json

from websockets.asyncio.server import serve

from app import pricing
from app.budget import MICROS, Budget
from app.config import REPO_DIR, Settings
from app.live_budget import make_accountant
from app.logs import SessionLog, new_session_id
from app.sessions import Session
from app.sideband import run_sideband

MODEL = "gpt-realtime-2.1-mini"


def test_live_reply_price_matches_the_browser_formula():
    # Same numbers as responseCost() in frontend/src/cost.ts (prices per 1M tokens = micros per token).
    usage = {
        "input_token_details": {"audio_tokens": 100, "text_tokens": 1000, "cached_tokens": 840,
                                "cached_tokens_details": {"audio_tokens": 40, "text_tokens": 800}},
        "output_token_details": {"audio_tokens": 200, "text_tokens": 50},
    }
    # 60*10 + 40*0.3 + 200*0.6 + 800*0.06 + 200*20 + 50*2.4
    assert pricing.live_reply_micros(MODEL, usage) == 4900
    # No split: the cached total counts as text first (over-estimates, never under-estimates).
    del usage["input_token_details"]["cached_tokens_details"]
    assert pricing.live_reply_micros(MODEL, usage) == 5267  # 1000 + 96 + 50.4 + 4000 + 120, rounded up


def test_transcription_price():
    assert pricing.transcription_micros("gpt-realtime-whisper", {"type": "duration", "seconds": 3}) == 850
    tokens = {"type": "tokens", "input_tokens": 50, "output_tokens": 10, "input_token_details": {"audio_tokens": 50}}
    assert pricing.transcription_micros("gpt-4o-mini-transcribe", tokens) == 50 * 3 + 10 * 5
    # unknown model: the dearest known rate, never free
    assert pricing.transcription_micros("new-model", {"type": "duration", "seconds": 60}) == 17_000


def make(tmp_path, opening="0", minimum=100_000):
    budget = Budget(tmp_path / "budget.sqlite3", "prototype", opening, minimum)
    slog = SessionLog(tmp_path, new_session_id())
    from app.cases import load_case

    case = load_case(REPO_DIR / "cases", "chest_pain_driver")
    session = Session(slog.session_id, case, case.persona(None), "prompt", slog, call_id="rtc_1", transcribe_model="gpt-realtime-whisper")
    return budget, session


def reply(rid, audio_out):
    return {"type": "response.done", "response": {"id": rid, "usage": {"input_token_details": {}, "output_token_details": {"audio_tokens": audio_out}}}}


def test_accountant_books_replies_and_transcriptions_once(tmp_path):
    budget, session = make(tmp_path)
    cut = []
    account = make_accountant(session, MODEL, budget, lambda: cut.append(1))

    async def go():
        await account(reply("r1", 1000))  # 1000 * $20/M = $0.02
        await account(reply("r1", 1000))  # the same response twice: booked once
        await account({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                       "usage": {"type": "duration", "seconds": 6}})  # $0.0017
        await account({"type": "response.output_audio.delta"})  # not money

    asyncio.run(go())
    snapshot = budget.snapshot()
    assert snapshot["spent_usd"] == (20_000 + 1_700) / MICROS
    assert snapshot["transcription"] == {
        "spent_usd": 1_700 / MICROS, "audio_seconds": 6, "input_tokens": None, "output_tokens": None,
    }
    assert not cut
    kinds = [json.loads(line)["kind"] for line in session.log.path.read_text(encoding="utf-8").splitlines()]
    assert kinds.count("reply_usage") == 2 and kinds.count("transcription_usage") == 1


def test_accountant_cuts_off_once_at_the_cap(tmp_path):
    budget, session = make(tmp_path, opening="19.80", minimum=100_000)  # $0.20 left, a turn needs $0.10
    cut = []
    account = make_accountant(session, MODEL, budget, lambda: cut.append(1))

    async def go():
        await account(reply("r1", 2500))  # $0.05: $0.15 left, still fine
        assert not cut
        await account(reply("r2", 5000))  # $0.10: $0.05 left, below a turn
        await account(reply("r3", 5000))  # spent anyway (already happened), no second cutoff

    asyncio.run(go())
    assert cut == [1]
    assert budget.snapshot()["cutoff"] is True
    assert budget.snapshot()["spent_usd"] > 20.0  # booked past the cap: money already spent counts


def test_sideband_feeds_the_accountant_without_a_controller(tmp_path):
    """Prompt mode: the sideband only books cost; nothing is sent to the call."""
    received = []

    async def handler(ws):
        await ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1",
                                  "transcript": "Hello", "usage": {"type": "duration", "seconds": 3}}))
        await ws.send(json.dumps(reply("r1", 500)))
        try:
            received.append(await asyncio.wait_for(ws.recv(), 0.5))
        except (TimeoutError, Exception):
            pass
        await ws.close()

    connections = []

    def process_request(connection, request):
        connections.append(1)
        if len(connections) > 1:
            return connection.respond(404, "call ended\n")  # the call is over
        return None

    async def go():
        budget, session = make(tmp_path)
        async with serve(handler, "127.0.0.1", 0, process_request=process_request) as server:
            port = server.sockets[0].getsockname()[1]
            s = Settings(openai_api_key="sk-test", openai_ws_url=f"ws://127.0.0.1:{port}/v1/realtime",
                         cases_dir=REPO_DIR / "cases", log_dir=tmp_path)
            account = make_accountant(session, MODEL, budget, lambda: None)
            await asyncio.wait_for(run_sideband(session, s, on_event=account, run_controller=False), 10)
        return budget, session

    budget, session = asyncio.run(go())
    assert received == []  # no controller: the sideband never talks to the call
    assert budget.snapshot()["spent_usd"] == (850 + 10_000) / MICROS
    assert session.info["sideband"] == "ended"


def test_hangup_call():
    import httpx

    from app.realtime import hangup_call

    from .conftest import FakeOpenAI

    fake = FakeOpenAI()
    s = Settings(openai_api_key="sk-test", openai_base_url="https://openai.test")

    async def go(transport):
        async with httpx.AsyncClient(transport=transport) as client:
            return await hangup_call(client, s, "rtc_abc123")

    assert asyncio.run(go(fake.transport())) is True
    assert fake.hangups == ["rtc_abc123"]
    gone = httpx.MockTransport(lambda r: httpx.Response(404, json={}))  # the call already ended
    assert asyncio.run(go(gone)) is True
    broken = httpx.MockTransport(lambda r: httpx.Response(500, text="no"))
    assert asyncio.run(go(broken)) is False


def test_accountant_logs_server_timing(tmp_path):
    budget, session = make(tmp_path)
    t = {"now": 100.0}
    account = make_accountant(session, MODEL, budget, lambda: None, clock=lambda: t["now"])

    async def at(sec, event):
        t["now"] = sec
        await account(event)

    async def go():
        await at(100.0, {"type": "input_audio_buffer.speech_stopped"})
        await at(100.4, {"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": "Hi"})
        await at(100.6, {"type": "response.created", "response": {"id": "r1", "metadata": {"source": "controller"}}})
        await at(102.1, reply("r1", 100))

    asyncio.run(go())
    rec = [json.loads(x) for x in session.log.path.read_text(encoding="utf-8").splitlines() if '"server_timing"' in x][-1]
    assert (rec["stt_ms"], rec["wait_ms"], rec["reply_ms"], rec["source"]) == (400, 600, 1500, "controller")
    assert rec["pipeline"] == "live"


def test_live_call_conversation_is_kept_by_the_server(tmp_path):
    budget, session = make(tmp_path)
    account = make_accountant(session, MODEL, budget, lambda: None)

    async def go():
        await account({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u1", "transcript": " Any pain in your legs? "})
        await account({"type": "conversation.item.input_audio_transcription.completed", "item_id": "u2", "transcript": "Thank you."})
        await account({"type": "response.output_audio_transcript.done", "item_id": "a1", "response_id": "r1", "transcript": "My left calf's been sore."})

    asyncio.run(go())
    said = [json.loads(x) for x in session.log.path.read_text(encoding="utf-8").splitlines() if '"utterance"' in x]
    assert [(r["who"], r["text"], r["noise"] if r["who"] == "student" else None) for r in said] == [
        ("student", "Any pain in your legs?", False), ("student", "Thank you.", True), ("patient", "My left calf's been sore.", None)]
    assert said[-1]["response_id"] == "r1" and said[0]["pipeline"] == "live"
