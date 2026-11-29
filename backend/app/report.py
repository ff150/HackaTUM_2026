"""Summarise session logs per voice pipeline and mode: latency and cost, to compare them.

    python -m app.report                 # every session in LOG_DIR
    python -m app.report --last 4        # only the 4 newest sessions
    python -m app.report --json          # machine-readable

Per pipeline/mode: reply latency at the ear (p50 / p95, browser), where the time goes on the
server (transcription, waiting, first audio), watchdog fallbacks, and cost in total, per session
and per reply. Cost and timing per session come from metrics.py (same numbers as the feedback screen).
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .config import Settings
from .metrics import percentile, session_stats


def read_session(path: Path) -> list[dict[str, Any]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def summarise(paths: list[Path]) -> dict[str, dict[str, Any]]:
    """One row per voice pipeline + mode (+ controller transport)."""
    groups: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "sessions": 0, "replies": 0, "latency": [], "estimated": 0, "stt": [], "wait": [], "server_turn": [],
        "first_audio": [], "watchdog": 0, "cancelled": 0, "usd": 0.0, "usd_browser_only": 0, "sideband_problems": 0,
        "random": 0, "seconds": 0,
    })
    for path in paths:
        recs = read_session(path)
        start = next((r for r in recs if r.get("kind") == "session_started"), None)
        if not start:
            continue
        st = session_stats(recs)
        has_timing = any(r.get("kind") == "server_timing" for r in recs)
        key = (st["pipeline"] or "?") + "/" + start.get("mode", "?") + (f"/{start['transport']}" if start.get("transport") and start.get("transport") != "server" else "")
        g = groups[key]
        g["sessions"] += 1
        g["random"] += int(st["random"])
        g["seconds"] += st["duration_s"] or 0
        g["replies"] += st["replies"]
        g["usd"] += st["cost"]["usd"]
        g["usd_browser_only"] += int(st["cost"]["source"] == "browser")
        for r in recs:
            kind = r.get("kind")
            if kind == "turn":
                if r.get("status") == "cancelled":
                    g["cancelled"] += 1
                if r.get("latency_ms") is not None:
                    g["latency"].append(r["latency_ms"])
                    if r.get("latency_source") != "mic":
                        g["estimated"] += 1
            elif kind == "server_timing":
                for field, bucket in (("stt_ms", "stt"), ("wait_ms", "wait"), ("server_ms", "server_turn"), ("first_audio_ms", "first_audio")):
                    if isinstance(r.get(field), (int, float)):
                        g[bucket].append(r[field])
            elif kind == "controller" and r.get("stt_ms") is not None and not has_timing:
                g["stt"].append(r["stt_ms"])  # older logs without server_timing
            elif kind == "watchdog":
                g["watchdog"] += 1
            elif kind == "sideband" and r.get("state") in ("dropped", "rejected", "no_call_id", "gave_up"):
                g["sideband_problems"] += 1
    return {
        k: {
            "sessions": g["sessions"],
            "random_sessions": g["random"],
            "minutes": round(g["seconds"] / 60, 1),
            "replies": g["replies"],
            "latency_p50": percentile(g["latency"], 50),
            "latency_p95": percentile(g["latency"], 95),
            "latency_n": len(g["latency"]),
            "latency_estimated": g["estimated"],
            "stt_p50": percentile(g["stt"], 50),
            "stt_p95": percentile(g["stt"], 95),
            "wait_p50": percentile(g["wait"], 50),  # live: end of speech -> reply started (server)
            "first_audio_p50": percentile(g["first_audio"], 50),  # turn: question received -> first sound sent (server)
            "server_turn_p50": percentile(g["server_turn"], 50),  # turn: question received -> reply sent (server)
            "watchdog_fallbacks": g["watchdog"],
            "cancelled_replies": g["cancelled"],
            "sideband_problems": g["sideband_problems"],
            "usd": round(g["usd"], 4),
            "usd_per_session": round(g["usd"] / g["sessions"], 4) if g["sessions"] else None,
            "usd_per_reply": round(g["usd"] / g["replies"], 5) if g["replies"] else None,
            "sessions_costed_by_browser": g["usd_browser_only"],
        }
        for k, g in sorted(groups.items())
    }


def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", type=Path, default=None, help="log directory (default: LOG_DIR)")
    ap.add_argument("--last", type=int, default=0, help="only the N newest sessions")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = ap.parse_args()
    log_dir = args.dir or Settings.from_env().log_dir
    paths = sorted((p for p in log_dir.glob("*.jsonl") if p.name != "example.jsonl"), key=lambda p: p.stat().st_mtime)
    if args.last:
        paths = paths[-args.last:]
    result = summarise(paths)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    if not result:
        print(f"no sessions in {log_dir}")
        return
    for key, m in result.items():
        print(
            f"{key:28} sessions {m['sessions']:3} ({m['minutes']} min)  replies {m['replies']:4}  "
            f"at the ear p50 {m['latency_p50']} p95 {m['latency_p95']} ms (n={m['latency_n']}, est {m['latency_estimated']})  "
            f"server: stt p50 {m['stt_p50']} ms, wait p50 {m['wait_p50']} ms, first audio p50 {m['first_audio_p50']} ms, "
            f"turn p50 {m['server_turn_p50']} ms  watchdog {m['watchdog_fallbacks']}  cancelled {m['cancelled_replies']}  "
            f"sideband problems {m['sideband_problems']}  ${m['usd']} (${m['usd_per_session']}/session, ${m['usd_per_reply']}/reply)"
        )


if __name__ == "__main__":
    _main()
