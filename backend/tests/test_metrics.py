"""Cost and latency of a session from its log (app/metrics.py)."""

from app.metrics import session_cost, session_stats


def test_live_call_costs_from_the_sideband_and_timing():
    recs = [
        {"kind": "session_started", "ts": 0, "pipeline": "live", "mode": "controller", "random": True, "model": "m"},
        {"kind": "transcription_usage", "usd": 0.001, "source": "sideband"},
        {"kind": "reply_usage", "usd": 0.004, "source": "sideband"},
        {"kind": "server_timing", "pipeline": "live", "stt_ms": 450, "wait_ms": 700, "reply_ms": 2000},
        {"kind": "turn", "status": "completed", "latency_ms": 1100, "latency_source": "mic", "usd": 0.004, "patient_text": "Yes."},
        {"kind": "turn", "status": "completed", "latency_ms": 1500, "latency_source": "vad-estimate", "usd": 0.004, "patient_text": "No."},
        {"kind": "coach_usage", "usd": 0.002, "source": "server"},
        {"kind": "session_ended", "ts": 125},
    ]
    st = session_stats(recs)
    assert (st["pipeline"], st["random"], st["duration_s"], st["replies"]) == ("live", True, 125, 2)
    assert st["cost"] == {"usd": 0.007, "replies_usd": 0.004, "transcription_usd": 0.001, "coach_usd": 0.002, "source": "server"}
    assert st["latency_ear_ms"] == {"p50": 1100, "p95": 1500, "n": 2, "estimated": 1}
    assert st["server_ms"]["wait"]["p50"] == 700 and st["server_ms"]["stt"]["p50"] == 450


def test_browser_cost_only_when_the_server_saw_no_replies():
    # live call over the relay transport: no sideband, so only the browser saw the usage
    recs = [{"kind": "session_started", "mode": "controller", "transport": "relay"},
            {"kind": "turn", "usd": 0.003}, {"kind": "turn", "usd": 0.002}]
    assert session_cost(recs) == {"usd": 0.005, "replies_usd": 0.005, "transcription_usd": 0.0, "coach_usd": 0.0, "source": "browser"}
    assert session_stats(recs)["pipeline"] == "live"
    assert session_stats([{"kind": "session_started", "transport": "server"}])["pipeline"] == "turn"
