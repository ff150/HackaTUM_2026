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


def test_summarise_groups_by_mode(tmp_path):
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
    out = summarise(sorted(tmp_path.glob("*.jsonl")))
    assert out["prompt"]["latency_p50"] == 1200 and out["prompt"]["cancelled_replies"] == 1
    assert out["prompt"]["usd"] == 0.013
    c = out["controller/sideband"]
    assert c["stt_p50"] == 300 and c["latency_estimated"] == 1 and c["watchdog_fallbacks"] == 1 and c["sideband_problems"] == 1


def test_example_log_parses():
    out = summarise([REPO_DIR / "logs" / "example.jsonl"])
    assert out["controller/sideband"]["latency_p50"] == 1290
