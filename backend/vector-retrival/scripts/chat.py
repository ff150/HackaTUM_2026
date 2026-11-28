"""Interactive feedback loop: type a student question, see HIT/MISS, the matched entry, gate score and per-phase timings.

  uv run python scripts/chat.py [--patient case_chest_pain_04]

Commands: :patients  :patient <id>  :reset (clear conversation)  :q
History is kept between questions, so follow-ups like "How long has that been going on?" resolve. Uses the in-memory
index built from data/cases/ (no Qdrant server needed). Misses would go to the LLM fallback; here they just print.
"""
import argparse
import logging
import time
from pathlib import Path

import structlog
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest, Turn
from patient_sim.startup import build_pipeline

ROOT = Path(__file__).parents[1]


def main() -> None:
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    ap = argparse.ArgumentParser()
    ap.add_argument("--patient", default="case_chest_pain_04")
    patient = ap.parse_args().patient
    t0 = time.perf_counter()
    pipe = build_pipeline(Settings(), QdrantClient(":memory:"), ROOT / "data/cases")
    ids = sorted(p.stem for p in (ROOT / "data/cases").glob("*.json"))
    print(f"ready in {time.perf_counter() - t0:.1f}s | patient={patient} | :patients :patient <id> :reset :q")
    hist: list[Turn] = []
    while True:
        try:
            q = input("\nstudent> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q:
            continue
        if q == ":q":
            break
        if q == ":reset":
            hist = []; print("conversation cleared"); continue
        if q == ":patients":
            print("\n".join(ids)); continue
        if q.startswith(":patient "):
            patient, hist = q.split(maxsplit=1)[1], []; print(f"patient={patient}"); continue
        t = time.perf_counter()
        r = pipe.match(MatchRequest(session_id="chat", patient_id=patient, current_question=q, previous_conversation=hist))
        wall = (time.perf_counter() - t) * 1000
        if r.hit:
            print(f"  HIT   {r.entry_id}  confidence={r.confidence:.3f}")
            print(f"  patient: {r.reply_text}")
            hist += [Turn(role="student", text=q), Turn(role="patient", text=r.reply_text)]
        else:
            print(f"  MISS  reason={r.route_reason}" + (f"  best={r.best_score:.3f} vs '{r.matched_question}'" if r.best_score is not None else ""))
            print("  -> would go to the LLM fallback")
        if r.resolved_question != q:
            print(f"  resolved: {r.resolved_question}")
        print(f"  scores={r.trace.get('scores', {})} safe={r.trace.get('safe', [])}")
        print(f"  timings(ms) {r.timings}  total={wall:.1f}")


if __name__ == "__main__":
    main()
