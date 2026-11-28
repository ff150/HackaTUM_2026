"""Summarise session logs per mode: the numbers the gating spike needs.

    python -m app.report                 # every session in LOG_DIR
    python -m app.report --last 4        # only the 4 newest sessions

Per mode (baseline vs controller): reply latency at the ear (p50 / p95), how long the
transcript takes after the student stops (controller stt_ms), watchdog fallbacks, cost.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .config import Settings


def percentile(xs: list[float], p: float) -> float | None:
    """Nearest rank, same as the browser's."""
    if not xs:
        return None
    s = sorted(xs)
    rank = max(1, -(-len(s) * p // 100))  # ceil
    return s[min(len(s), int(rank)) - 1]


def read_session(path: Path) -> list[dict[str, Any]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def summarise(paths: list[Path]) -> dict[str, dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "sessions": 0, "turns": 0, "latency": [], "estimated": 0, "stt": [], "watchdog": 0,
        "cancelled": 0, "usd": 0.0, "sideband_problems": 0,
    })
    for path in paths:
        recs = read_session(path)
        start = next((r for r in recs if r.get("kind") == "session_started"), None)
        if not start:
            continue
        key = start.get("mode", "?") + (f"/{start['transport']}" if start.get("transport") else "")
        g = groups[key]
        g["sessions"] += 1
        for r in recs:
            kind = r.get("kind")
            if kind == "turn":
                g["turns"] += 1
                if r.get("status") == "cancelled":
                    g["cancelled"] += 1
                if r.get("latency_ms") is not None:
                    g["latency"].append(r["latency_ms"])
                    if r.get("latency_source") != "mic":
                        g["estimated"] += 1
                g["usd"] += r.get("usd") or 0
            elif kind == "transcription_usage":
                g["usd"] += r.get("usd") or 0
            elif kind == "controller" and r.get("stt_ms") is not None:
                g["stt"].append(r["stt_ms"])
            elif kind == "watchdog":
                g["watchdog"] += 1
            elif kind == "sideband" and r.get("state") in ("dropped", "rejected", "no_call_id"):
                g["sideband_problems"] += 1
    return {
        k: {
            "sessions": g["sessions"],
            "turns": g["turns"],
            "latency_p50": percentile(g["latency"], 50),
            "latency_p95": percentile(g["latency"], 95),
            "latency_n": len(g["latency"]),
            "latency_estimated": g["estimated"],
            "stt_p50": percentile(g["stt"], 50),
            "stt_p95": percentile(g["stt"], 95),
            "watchdog_fallbacks": g["watchdog"],
            "cancelled_replies": g["cancelled"],
            "sideband_problems": g["sideband_problems"],
            "usd": round(g["usd"], 4),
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
    for mode, m in result.items():
        print(
            f"{mode:22} sessions {m['sessions']:3}  turns {m['turns']:4}  "
            f"latency p50 {m['latency_p50']} p95 {m['latency_p95']} ms (n={m['latency_n']}, est {m['latency_estimated']})  "
            f"stt p50 {m['stt_p50']} p95 {m['stt_p95']} ms  watchdog {m['watchdog_fallbacks']}  "
            f"cancelled {m['cancelled_replies']}  sideband problems {m['sideband_problems']}  ${m['usd']}"
        )


if __name__ == "__main__":
    _main()
