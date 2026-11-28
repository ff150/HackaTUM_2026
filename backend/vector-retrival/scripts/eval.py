"""Run data/eval/eval.jsonl through the pipeline: hit precision (primary), hit rate, per-phase p50/p95."""
import os
import json
import logging
import statistics
from collections import Counter
import sys
from pathlib import Path

import structlog
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest, Turn
from patient_sim.startup import build_pipeline

ROOT = Path(__file__).parents[1]
structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))


def run(pipe, patient_id="case_chest_pain_04"):
    rows = [json.loads(l) for l in (ROOT / "data/eval/eval.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    results = []
    for i, r in enumerate(rows):
        hist = [Turn(**t) for t in r.get("history", [])]
        res = pipe.match(MatchRequest(session_id=f"eval{i}", patient_id=patient_id, current_question=r["query"], previous_conversation=hist))
        results.append((r, res))
    return results


def report(results) -> dict:
    hits = [(r, res) for r, res in results if res.hit]
    wrong = [(r, res) for r, res in hits if res.entry_id != r["expect"]]
    positives = [(r, res) for r, res in results if r["expect"]]
    found = [x for x in positives if x[1].hit and x[1].entry_id == x[0]["expect"]]
    out = {"precision": 1 - len(wrong) / len(hits) if hits else 1.0, "hit_rate": len(found) / len(positives),
           "wrong": [(r["query"], res.entry_id, r["expect"], res.confidence) for r, res in wrong],
           "missed": [(r["query"], res.route_reason) for r, res in positives if not (res.hit and res.entry_id == r["expect"])]}
    out["trap_reasons"] = dict(Counter(res.route_reason for r, res in results if not r["expect"]))
    for ph in ("phase2", "phase3", "phase4"):
        xs = sorted(res.timings[ph] for _, res in results if ph in res.timings)
        if xs:
            out[ph + "_ms"] = {"p50": statistics.median(xs), "p95": xs[int(0.95 * (len(xs) - 1))]}
    return out


if __name__ == "__main__":
    pipe = build_pipeline(Settings(), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")
    rep = report(run(pipe))
    print(f"precision={rep['precision']:.3f} hit_rate={rep['hit_rate']:.3f}")
    for w in rep["wrong"]:
        print("WRONG HIT", w)
    for q, why in rep["missed"]:
        print("missed", why, "|", q)
    print(rep['trap_reasons'])
    print({k: v for k, v in rep.items() if k.endswith("_ms")})
    sys.exit(1 if rep["wrong"] else 0)
