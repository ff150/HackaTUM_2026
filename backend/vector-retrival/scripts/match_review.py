"""Edge-case test for QUESTION MATCHING (which bank question gets picked), independent of the reply text.

Runs data/eval/match_edge_cases.json (or --file) against the comprehensive patient (case_dyspnea_cough_11). Each case says which
bank entry should be picked, or null when the bank has no equivalent (must miss). Per case you see the verdict at the
current gate, and for every lost case the STAGE where it was lost: retrieval / safety (with reason) / ranking / gate.

  uv run python scripts/match_review.py                  all cases + summary + threshold sweep
  uv run python scripts/match_review.py --problems       only the cases that are not OK
  uv run python scripts/match_review.py --grade          you judge the arguable / failing cases; your answers override my labels
  --threshold 0.85   gate to compare against
"""
import os
import argparse
import json
import logging
import sys
import time
from collections import Counter
from pathlib import Path

import structlog
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest
from patient_sim.phase2_nlu import analyze
from patient_sim.phase4_gate.safety_checks import contradiction
from patient_sim.startup import build_pipeline

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
ROOT = Path(__file__).parents[1]
C = {"g": "32", "r": "31;1", "y": "33", "d": "2", "b": "1", "c": "36"} if sys.stdout.isatty() else {}
EARLY = {"multi_intent", "needs_clarification", "error", "gate_unavailable"}


def paint(text: str, c: str) -> str:
    return f"\033[{C[c]}m{text}\033[0m" if c in C else text


def load(path):
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    case = json.loads((ROOT / "data/cases" / f"{spec['patient_id']}.json").read_text(encoding="utf-8"))
    variants = {e["entry_id"]: [e["canonical_question"], *e.get("alt_questions", [])] for e in case["entries"]}
    return spec, variants


def lost_stage(c, res, variants):
    """Where did the expected entry get lost?"""
    if res.route_reason in EARLY:
        return res.route_reason
    exp = c["expect"]
    tr = res.trace
    if exp in tr.get("scores", {}):
        return f"gate (expected scored {tr['scores'][exp]:.2f})"
    if exp not in tr.get("retrieved", []):
        return "retrieval (not in top results)"
    reasons = [contradiction(analyze(c["query"]), analyze(v)) for v in variants[exp]]
    if any(r is None for r in reasons):
        return "ranking (safe, but cut off before the gate)"
    top = Counter(r.split(":")[0] for r in reasons).most_common(1)[0][0]
    return f"safety ({top})"


def judge(c, res, thr, human):
    """-> (outcome, picked_ok). Human verdict (only for cases where something was picked) overrides my label."""
    reached = res.hit
    best = res.entry_id if reached else None
    h = human.get(c["query"]) if reached else None
    if h is not None:
        good, should_hit = h, h or c["expect"] is not None
    else:
        good, should_hit = (best == c["expect"] and c["expect"] is not None), c["expect"] is not None
    if reached and res.best_score >= thr:
        return ("ok" if good else ("wrong_entry" if should_hit else "false_hit")), good
    return ("lost" if should_hit else "ok_miss"), good


LABEL = {"ok": ("OK        ", "g"), "ok_miss": ("OK (miss) ", "g"), "lost": ("LOST      ", "y"),
         "wrong_entry": ("WRONG ENTRY", "r"), "false_hit": ("FALSE HIT  ", "r")}


def show(i, c, res, outcome, variants, thr):
    tag, col = LABEL[outcome]
    arg = paint(" (arguable)", "d") if c.get("strict") is False else ""
    print(f"{paint('[' + tag + ']', col)} {i:>2}. {paint(c['query'], 'b')}{arg}   <{c['kind']}>")
    exp = f"expected [{c['expect']}]" if c["expect"] else "expected: no equivalent in bank"
    if res.hit:
        print(f"      picked [{res.entry_id}] \"{res.matched_question}\"  score {res.best_score:.3f} "
              f"{'accepted' if res.best_score >= thr else 'below gate'}   {exp}")
    else:
        print(f"      nothing reached the model ({res.route_reason})   {exp}")
    if outcome == "lost":
        print(paint(f"      lost at: {lost_stage(c, res, variants)}", "y"))


def sweep(rows, human, label):
    print(paint(f"=== Threshold sweep ({label}) ===", "b"))
    print("  gate   correct  wrong-entry  false-hit  lost   (bad hits = wrong-entry + false-hit)")
    best_safe = None
    for t in (0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95):
        cnt = Counter(judge(c, res, t, human)[0] for c, res in rows)
        bad = cnt["wrong_entry"] + cnt["false_hit"]
        if bad == 0 and best_safe is None:
            best_safe = t
        print(f"  {t:<6} {cnt['ok']:>5}  {cnt['wrong_entry']:>9}  {cnt['false_hit']:>9}  {cnt['lost']:>6}")
    if best_safe is not None:
        print(f"Lowest gate on this grid with ZERO bad hits: {best_safe}.")
    else:
        print("No gate on this grid is free of bad hits: some wrong picks score above every candidate threshold.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--grade", action="store_true")
    ap.add_argument("--problems", action="store_true")
    ap.add_argument("--file", default=str(ROOT / "data/eval/match_edge_cases.json"), help="case file (see also match_heldout_cases.json)")
    ap.add_argument("--threshold", type=float, default=Settings().gate_threshold)
    a = ap.parse_args()
    thr = a.threshold

    spec, variants = load(a.file)
    print("Loading models and case banks (a few seconds)...\n")
    pipe = build_pipeline(Settings(gate_threshold=0.0), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")
    rows = [(c, pipe.match(MatchRequest(session_id=f"m{i}", patient_id=spec["patient_id"], current_question=c["query"])))
            for i, c in enumerate(spec["cases"])]

    human: dict[str, bool] = {}
    if a.grade:
        todo = [(c, r) for c, r in rows if r.hit and (c.get("strict") is False or judge(c, r, thr, {})[0] not in ("ok", "ok_miss"))]
        print(paint(f"Grading {len(todo)} cases. For each: is the picked bank question EQUIVALENT to what the student asked "
                    "(same thing being asked, so the same answer would be right)? Ignore the reply text.\n", "b"))
        graded = []
        for c, r in todo:
            print(f"  Student asked : {paint(c['query'], 'b')}")
            print(f"  Picked bank Q : {r.matched_question}   [{r.entry_id}]   score {r.best_score:.3f}")
            while True:
                try:
                    v = input("  Equivalent?  [y] yes  [n] no  [s] skip  [q] stop : ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    v = "q"
                if v in ("y", "n", "s", "q"):
                    break
            print()
            if v == "q":
                break
            if v != "s":
                human[c["query"]] = v == "y"
                graded.append({"query": c["query"], "picked": r.entry_id, "picked_question": r.matched_question,
                               "score": r.best_score, "equivalent": v == "y", "my_expect": c["expect"]})
        if graded:
            out = ROOT / "review_out"
            out.mkdir(exist_ok=True)
            path = out / f"match_{time.strftime('%Y%m%d_%H%M%S')}.jsonl"
            path.write_text("\n".join(json.dumps(g) for g in graded) + "\n", encoding="utf-8")
            print(f"Saved {len(graded)} judgements to {path}\n")

    outcomes = []
    for i, (c, r) in enumerate(rows, 1):
        o, _ = judge(c, r, thr, human)
        outcomes.append(o)
        if not a.problems or o not in ("ok", "ok_miss"):
            show(i, c, r, o, variants, thr)
    print()

    strict = [k for k, (c, _) in enumerate(rows) if c.get("strict") is not False or c["query"] in human]
    print(paint(f"=== Summary at gate {thr} ===", "b"))
    for kind in dict.fromkeys(c["kind"] for c, _ in rows):
        idx = [k for k, (c, _) in enumerate(rows) if c["kind"] == kind and k in strict]
        n = Counter(outcomes[k] for k in idx)
        print(f"  {kind:<22} {len(idx):>3} cases  ok {n['ok'] + n['ok_miss']:>3}  lost {n['lost']:>2}  "
              f"wrong-entry {n['wrong_entry']:>2}  false-hit {n['false_hit']:>2}")
    tot = Counter(outcomes[k] for k in strict)
    bad = tot["wrong_entry"] + tot["false_hit"]
    print(paint(f"  BAD HITS (wrong entry or false hit): {bad}", "r" if bad else "g"))
    should = tot["ok"] + tot["lost"] + tot["wrong_entry"]
    print(f"  Of {should} questions that have an equivalent: {tot['ok']} matched correctly, {tot['lost']} lost.")
    lost_by = Counter(lost_stage(c, r, variants).split(" ")[0] for (c, r), o in zip(rows, outcomes) if o == "lost")
    if lost_by:
        print("  Where the lost ones were lost: " + ", ".join(f"{k} {v}" for k, v in lost_by.most_common()))
    print()
    sweep([rows[k] for k in strict], human, "graded + clear cases" if human else "clear cases only")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
