"""OpenAI Realtime, unified interface: the browser's SDP offer + our session config go to
POST /v1/realtime/calls with the real key; the answer SDP goes back to the browser.
Guide: https://developers.openai.com/api/docs/guides/voice-webrtc
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from .cases import Case, Persona
from .config import Settings
from .prompt import transcription_hint

log = logging.getLogger("vip.realtime")


class RealtimeError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"OpenAI returned {status}: {body[:500]}")
        self.status = status
        self.body = body


@dataclass
class Call:
    answer_sdp: str
    call_id: str | None  # from the Location header; needed for the sideband
    transcribe_model: str
    transcribe_language: str
    config: dict[str, Any]


def session_config(
    s: Settings, persona: Persona, mode: str, instructions: str, transcribe_model: str, language: str, hint: str = ""
) -> dict[str, Any]:
    transcription: dict[str, Any] = {"model": transcribe_model}
    if language:
        transcription["language"] = language
    if hint:  # the case's words, so medical words aren't misheard (prompt.transcription_hint)
        transcription["prompt"] = hint
    audio_input: dict[str, Any] = {}
    if s.noise_reduction:
        audio_input["noise_reduction"] = {"type": s.noise_reduction}
    return {
        "type": "realtime",
        "model": s.realtime_model,
        "instructions": instructions,
        "audio": {
            "input": {
                **audio_input,
                "transcription": transcription,
                "turn_detection": {
                    "type": "server_vad",  # not semantic_vad: research.md, Turn-taking
                    "threshold": s.vad_threshold,
                    "prefix_padding_ms": s.vad_prefix_ms,
                    "silence_duration_ms": s.vad_silence_ms,
                    # prompt mode: the model answers by itself. controller mode: the controller
                    # decides what the patient knows and sends response.create.
                    "create_response": mode == "prompt",
                    "interrupt_response": s.live_interrupt_response,
                },
            },
            # The voice is fixed once the patient has spoken, so it belongs here.
            "output": {"voice": s.voice or persona.voice},
        },
    }


def call_id_from_location(location: str | None) -> str | None:
    if not location:
        return None
    tail = location.rstrip("/").rsplit("/", 1)[-1]
    return tail or None


def _error_text(body: str) -> str:
    try:
        err = json.loads(body).get("error", {})
        return f"{err.get('message', '')} {err.get('param', '')}".lower()
    except (ValueError, AttributeError):
        return body.lower()


async def create_call(
    client: httpx.AsyncClient, s: Settings, case: Case, persona: Persona, mode: str, instructions: str, sdp_offer: str
) -> Call:
    """Create the call. If the API rejects a transcription model (or the language field),
    fall back to the next model in TRANSCRIBE_MODELS instead of failing the session."""
    models = list(s.transcribe_models)
    language = s.transcribe_language
    hint = transcription_hint(case, persona)
    retries = 1  # OpenAI's gateway sometimes times out (504): one more try, without the optional hint
    model = models.pop(0)
    while True:
        config = session_config(s, persona, mode, instructions, model, language, hint)
        try:
            r = await client.post(
                f"{s.openai_base_url}/v1/realtime/calls",
                headers={"Authorization": f"Bearer {s.budget_api_key}"},
                files={"sdp": (None, sdp_offer), "session": (None, json.dumps(config))},
            )
        except httpx.TimeoutException:
            if not retries:
                raise
            retries -= 1
            log.warning("OpenAI timed out creating the call; trying once more without the transcription hint")
            hint = ""
            continue
        if r.status_code < 400:
            return Call(r.text, call_id_from_location(r.headers.get("location")), model, language, config)
        if r.status_code >= 500 and retries:
            retries -= 1
            log.warning("OpenAI returned %s creating the call; trying once more without the transcription hint", r.status_code)
            hint = ""
            continue
        text = _error_text(r.text)
        if r.status_code == 400 and language and "language" in text:
            log.warning("transcription language %r rejected, retrying without it: %s", language, r.text[:300])
            language = ""
            continue
        if r.status_code == 400 and hint and "prompt" in text:  # before the model fallback: same error family
            log.warning("transcription prompt rejected, retrying without it: %s", r.text[:300])
            hint = ""
            continue
        # 400 = invalid value; 403/404 = "model does not exist or you do not have access".
        if r.status_code in (400, 403, 404) and ("transcri" in text or model.lower() in text) and models:
            log.warning("transcription model %r rejected, trying %r: %s", model, models[0], r.text[:300])
            model = models.pop(0)
            continue
        raise RealtimeError(r.status_code, r.text)


async def hangup_call(client: httpx.AsyncClient, s: Settings, call_id: str) -> bool:
    """End a live call from the server (budget cap, or no budget accounting possible)."""
    try:
        r = await client.post(f"{s.openai_base_url}/v1/realtime/calls/{call_id}/hangup",
                              headers={"Authorization": f"Bearer {s.budget_api_key}"})
    except httpx.HTTPError as e:
        log.warning("hangup of %s failed: %s", call_id, type(e).__name__)
        return False
    if r.status_code >= 400 and r.status_code != 404:  # 404: already over
        log.warning("hangup of %s rejected (%s): %s", call_id, r.status_code, r.text[:300])
        return False
    return True
