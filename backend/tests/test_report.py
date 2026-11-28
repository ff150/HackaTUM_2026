import json

from app.config import REPO_DIR
from app.report import percentile, summarise


def write(path, records):
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


def test_percentile_matches_the_browser():
    xs = [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000]
    assert percentile(xs, 50) == 500
    assert percentile(xs, 95) == 1000
    assert percentile([], 50) is None
    assert percentile([42], 95) == 42


def test_summarise_groups_by_pipeline_and_mode(tmp_path):
    write(tmp_path / "a.jsonl", [
        {"kind": "session_started", "mode": "prompt"},
        {"kind": "turn", "status": "completed", "latency_ms": 1200, "latency_source": "mic", "usd": 0.01},
        {"kind": "turn", "status": "cancelled", "latency_ms": None, "usd": 0.002},
        {"kind": "transcription_usage", "usd": 0.001},
    ])
    write(tmp_path / "b.jsonl", [
        {"kind": "session_started", "mode": "controller", "transport": "sideband"},
        {"kind": "controller", "stt_ms": 300},
        {"kind": "turn", "status": "completed", "latency_ms": 1500, "latency_source": "vad-estimate", "usd": 0.01},
        {"kind": "watchdog"},
        {"kind": "sideband", "state": "dropped"},
    ])
    write(tmp_path / "c.jsonl", [
        {"kind": "session_started", "mode": "controller", "pipeline": "turn", "transport": "server", "ts": 100},
        {"kind": "transcription_usage", "usd": 0.0002, "source": "server"},
        {"kind": "reply_usage", "usd": 0.003, "source": "server"},
        {"kind": "server_timing", "pipeline": "turn", "stt_ms": 600, "first_audio_ms": 900, "server_ms": 2100},
        {"kind": "turn", "status": "completed", "latency_ms": 2600, "latency_source": "mic", "usd": 0.003, "patient_text": "Hm."},
        {"kind": "session_ended", "ts": 160},
    ])
    out = summarise(sorted(tmp_path.glob("*.jsonl")))
    # logs from before the pipeline switch count as live calls
    p = out["live/prompt"]
    assert p["latency_p50"] == 1200 and p["cancelled_replies"] == 1
    assert p["usd"] == 0.013  # no server reply records: the browser's turns + the transcription
    c = out["live/controller/sideband"]
    assert c["stt_p50"] == 300 and c["latency_estimated"] == 1 and c["watchdog_fallbacks"] == 1 and c["sideband_problems"] == 1
    t = out["turn/controller"]
    assert t["usd"] == 0.0032  # server records only, the browser's copy isn't counted twice
    assert (t["stt_p50"], t["first_audio_p50"], t["server_turn_p50"], t["minutes"], t["replies"]) == (600, 900, 2100, 1.0, 1)
    assert t["usd_per_reply"] == 0.0032


def test_example_log_parses():
    out = summarise([REPO_DIR / "logs" / "example.jsonl"])
    assert out["live/controller/sideband"]["latency_p50"] == 1290
