"""Human review of borderline matches on the comprehensive sample patient (Thomas Berger, case_dyspnea_cough_11).

The pipeline is run with the gate wide open so every question that survives the safety checks gets a score and
a candidate reply. The cases closest to the real gate threshold are then shown on both sides of it:
  ACCEPTED  = would be answered from the bank today (risk: the reply does not really fit the question)
  REJECTED  = would go to the LLM fallback today     (cost: a good reply was thrown away)
You rate each reply; the summary tells you where the threshold should sit according to YOUR ratings.

  uv run python scripts/borderline_review.py            print the cards only
  uv run python scripts/borderline_review.py --grade    rate each card (ratings saved to review_out/)
  --above 8 --below 12   how many accepted / rejected cards to show     --threshold 0.85   gate to compare against
  --early                also list questions that never reached the model (stopped by safety checks)
"""
import os
import argparse
import json
import logging
import sys
import time
from pathlib import Path

import structlog
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest
from patient_sim.startup import build_pipeline

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
ROOT = Path(__file__).parents[1]
C = {"g": "32", "r": "31;1", "y": "33", "d": "2", "b": "1", "c": "36"} if sys.stdout.isatty() else {}


def paint(text: str, c: str) -> str:
    return f"\033[{C[c]}m{text}\033[0m" if c in C else text


def ask_rating(prompt: str, keys: str) -> str | None:
    while True:
        try:
            a = input(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return None
        if a == "q":
            return None
        if a in keys:
            return a
        print(f"  please type one of: {', '.join(keys)} (or q to stop and save)")


def card(tag, n, q, res, thr):
    d = res.best_score - thr
    if d >= 0:
        print(paint(f"[{tag}{n}] ACCEPTED  score {res.best_score:.3f}   gate {thr}   margin +{d:.3f}", "g"))
    else:
        print(paint(f"[{tag}{n}] REJECTED  score {res.best_score:.3f}   gate {thr}   short by {-d:.3f}", "y"))
    print(f"  Student asked : {paint(q, 'b')}")
    print(f"  Bank question : {res.matched_question}   [{res.entry_id}]")
    print(f"  Patient reply : {paint(res.reply_text, 'c')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--grade", action="store_true")
    ap.add_argument("--above", type=int, default=8)
    ap.add_argument("--below", type=int, default=12)
    ap.add_argument("--threshold", type=float, default=Settings().gate_threshold)
    ap.add_argument("--early", action="store_true")
    a = ap.parse_args()
    thr = a.threshold

    spec = json.loads((ROOT / "data/eval/borderline_pool.json").read_text(encoding="utf-8"))
    print("Loading models and case banks (a few seconds)...\n")
    pipe = build_pipeline(Settings(gate_threshold=0.0), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")
    rows = [(q, pipe.match(MatchRequest(session_id=f"b{i}", patient_id=spec["patient_id"], current_question=q)))
            for i, q in enumerate(spec["questions"])]

    scored = sorted([(q, r) for q, r in rows if r.hit], key=lambda x: -x[1].best_score)
    early = [(q, r) for q, r in rows if not r.hit]
    acc = [x for x in scored if x[1].best_score >= thr]
    rej = [x for x in scored if x[1].best_score < thr]
    print(paint(f"{spec['patient_id']}: {len(rows)} loose questions. {len(scored)} reached the model "
                f"({len(acc)} accepted, {len(rej)} rejected at gate {thr}); {len(early)} stopped by the safety checks.", "b"))
    print(f"Showing the {min(a.above, len(acc))} lowest-scoring accepted and the {min(a.below, len(rej))} "
          "highest-scoring rejected, ordered by score.\n")

    shown = acc[-a.above:] + rej[:a.below]
    graded = []
    for i, (q, r) in enumerate(shown, 1):
        card("", i, q, r, thr)
        if a.grade:
            v = ask_rating("  Is that reply good for THIS question?  [y] yes  [p] true but incomplete/odd  [n] wrong or misleading : ", "ypn")
            if v is None:
                print("\nStopped early.")
                break
            graded.append({"question": q, "score": r.best_score, "entry": r.entry_id, "bank_question": r.matched_question,
                           "reply": r.reply_text, "rating": v})
        print()

    if a.early and early:
        print(paint("Stopped before the model (safety checks / unresolved): check these were right to reject", "b"))
        for q, r in early:
            print(f"  - {q}   ({r.route_reason})")
        print()
    if a.grade and graded:
        out = ROOT / "review_out"
        out.mkdir(exist_ok=True)
        path = out / f"borderline_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
        path.write_text("\n".join(json.dumps(g) for g in graded) + "\n", encoding="utf-8")
        summarize(graded, thr)
        print(f"\nSaved {len(graded)} ratings to {path}")
    return 0


def summarize(graded, thr):
    print(paint("=== Your verdict: score ladder ===", "b"))
    mark = {"y": paint("good ", "g"), "p": paint("odd  ", "y"), "n": paint("WRONG", "r")}
    for g in sorted(graded, key=lambda g: -g["score"]):
        side = "accepted" if g["score"] >= thr else "rejected"
        print(f"  {g['score']:.3f} {side}  {mark[g['rating']]}  {g['question']}")
    acc = [g for g in graded if g["score"] >= thr]
    wrong = [g["score"] for g in graded if g["rating"] == "n"]
    if acc:
        bad = sum(g["rating"] == "n" for g in acc)
        ok = sum(g["rating"] == "y" for g in acc)
        print(f"\nAccepted cards: {len(acc)}   good {ok}   wrong {bad}   -> precision (good only) {ok / len(acc):.0%}")
    if wrong:
        top = max(wrong)
        print(paint(f"Your highest-scoring WRONG reply scored {top:.3f}. The gate must stay above that "
                    f"(try PSIM_GATE_THRESHOLD={min(top + 0.02, 0.99):.2f}).", "r"))
        lost = [g for g in graded if g["rating"] == "y" and g["score"] <= top]
        if lost:
            print(f"  {len(lost)} good replies score at or below that line and would be lost: the model cannot separate them "
                  "from the wrong one. That is a sign the gate model needs fine-tuning, not a different threshold.")
    else:
        good_rej = [g for g in graded if g["rating"] == "y" and g["score"] < thr]
        floor = min([g["score"] for g in graded if g["rating"] == "y"], default=thr)
        print(paint("You marked nothing as wrong.", "g"))
        if good_rej:
            print(f"  {len(good_rej)} good replies are rejected; the lowest-scoring good reply scored {floor:.3f}. "
                  f"The gate could go as low as ~{floor:.2f} on these ratings alone, but only trust that after "
                  "rating more cards (especially rejected ones just below the gate).")
    print("Rule of thumb: a wrong hit is far worse than a lost hit; only lower the gate if no WRONG reply sits near it.")


if __name__ == "__main__":
    sys.exit(main())
