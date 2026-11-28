"""Cost and latency of one session, from its log (logs/<id>.jsonl).

One place for the numbers the feedback screen, `python -m app.report` and the tests show.

Cost: the server's own records first (reply_usage, transcription_usage, coach_usage: booked from
OpenAI's usage, both pipelines). Only when a session has none of them (live call over the relay
transport, where no sideband sees the usage) the browser's turn records count instead.

Latency, two views:
- at the ear (browser `turn` records): end of the student's speech -> the patient heard;
- server_timing (server): per pipeline, where the time went (transcription, waiting, generating).
"""

from __future__ import annotations

from typing import Any

SERVER_COST_KINDS = ("reply_usage", "transcription_usage", "coach_usage")


def percentile(xs: list[float], p: float) -> float | None:
    """Nearest rank, same as the browser's."""
    if not xs:
        return None
    s = sorted(xs)
    rank = max(1, -(-len(s) * p // 100))  # ceil
    return s[min(len(s), int(rank)) - 1]


def _usd(r: dict[str, Any]) -> float:
    v = r.get("usd")
    return float(v) if isinstance(v, (int, float)) else 0.0


def session_cost(records: list[dict[str, Any]]) -> dict[str, Any]:
    server = [r for r in records if r.get("kind") in SERVER_COST_KINDS and r.get("source") != "browser"]
    has_server_replies = any(r.get("kind") == "reply_usage" for r in server)
    parts = {
        "replies": sum(_usd(r) for r in server if r["kind"] == "reply_usage"),
        "transcription": sum(_usd(r) for r in server if r["kind"] == "transcription_usage"),
        "coach": sum(_usd(r) for r in server if r["kind"] == "coach_usage"),
    }
    source = "server"
    if not has_server_replies:  # nobody on the server saw the replies' usage: trust the browser
        browser_turns = sum(_usd(r) for r in records if r.get("kind") == "turn")
        if browser_turns:
            parts["replies"] = browser_turns
            source = "browser"
    return {"usd": round(sum(parts.values()), 6), **{f"{k}_usd": round(v, 6) for k, v in parts.items()}, "source": source}


def _stats(xs: list[float]) -> dict[str, Any]:
    return {"p50": percentile(xs, 50), "p95": percentile(xs, 95), "n": len(xs)}


def session_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    start = next((r for r in records if r.get("kind") == "session_started"), {})
    end = next((r for r in reversed(records) if r.get("kind") == "session_ended"), None)
    t0 = start.get("ts")
    t1 = (end or (records[-1] if records else {})).get("ts")
    turns = [r for r in records if r.get("kind") == "turn"]
    replies = [r for r in turns if r.get("patient_text") or r.get("status") == "completed"]
    ear = [r["latency_ms"] for r in turns if isinstance(r.get("latency_ms"), (int, float))]
    timing = [r for r in records if r.get("kind") == "server_timing"]

    def col(key: str) -> list[float]:
        return [r[key] for r in timing if isinstance(r.get(key), (int, float))]

    # logs from before the pipeline switch: the turn pipeline logged transport "server", everything else was a live call
    pipeline = start.get("pipeline") or ("turn" if start.get("transport") == "server" else "live")
    return {
        "pipeline": pipeline,
        "mode": start.get("mode", ""),
        "model": start.get("model", ""),
        "transcribe_model": start.get("transcribe_model", ""),
        "random": bool(start.get("random")),
        "persona": start.get("persona", ""),
        "persona_override": start.get("persona_override") or None,  # traits changed on the setup screen
        "duration_s": round(t1 - t0) if isinstance(t0, (int, float)) and isinstance(t1, (int, float)) else None,
        "replies": len(replies),
        "cost": session_cost(records),
        "latency_ear_ms": {**_stats(ear), "estimated": sum(1 for r in turns if r.get("latency_ms") is not None and r.get("latency_source") != "mic")},
        "server_ms": {
            # live: end of speech -> transcript / -> reply started; turn: transcription, whole turn on the server
            "stt": _stats(col("stt_ms")),
            "wait": _stats(col("wait_ms")),
            "reply": _stats(col("reply_ms")),
            "first_audio": _stats(col("first_audio_ms")),
            "turn": _stats(col("server_ms")),
        },
    }
