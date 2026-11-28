"""Warmed end-to-end latency over the eval queries. Budget: CLAUDE.md §3 (<100 ms p95 for Phases 1-4)."""
import importlib.util
import os
import statistics
from pathlib import Path

from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.startup import build_pipeline

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location("eval_script", ROOT / "scripts/eval.py")
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)

BUDGET_MS = float(os.environ.get("PSIM_P95_BUDGET_MS", 100))  # hardware-dependent: re-measure on the target


def test_p95_total_under_budget():
    pipe = build_pipeline(Settings(), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")
    ev.run(pipe)  # warm-up pass
    totals = sorted(sum(res.timings.values()) for _, res in ev.run(pipe))
    p50, p95 = statistics.median(totals), totals[int(0.95 * (len(totals) - 1))]
    print(f"total p50={p50:.1f}ms p95={p95:.1f}ms budget={BUDGET_MS}ms")
    assert p95 < BUDGET_MS
