"""Score labelled pairs derived from the case banks and report the gate threshold trade-off.

Positives: two phrasings of the same entry. Hard negatives: phrasings of different entries that
PASS the safety checks (the only negatives the cross-encoder ever has to reject).
Prints false accepts / recall per threshold. Pass --fit to also save an isotonic calibrator.
"""
import itertools
import json
import sys
from pathlib import Path

from patient_sim.config import Settings
from patient_sim.contracts import Candidate
from patient_sim.phase2_nlu import analyze
from patient_sim.phase4_gate.cross_encoder import CrossEncoder
from patient_sim.phase4_gate.safety_checks import filter_safe

ROOT = Path(__file__).parents[1]


def build_pairs():
    pos, neg = [], []
    for f in sorted((ROOT / "data/cases").glob("*.json")):
        entries = json.loads(f.read_text(encoding="utf-8"))["entries"]
        phr = [(e["entry_id"], t) for e in entries for t in [e["canonical_question"], *e.get("alt_questions", [])]]
        for (ea, ta), (eb, tb) in itertools.permutations(phr, 2):
            if ea == eb:
                pos.append((ta, tb))
            else:
                c = Candidate(entry_id=eb, canonical_question=tb, pre_generated_answer="", slots=analyze(tb))
                if filter_safe(analyze(ta), [c]):
                    neg.append((ta, tb))
    return pos, neg


if __name__ == "__main__":
    ce = CrossEncoder(Settings().cross_encoder_dir)
    pos, neg = build_pairs()
    score = lambda pairs: [ce.score(q, [c])[0] for q, c in pairs]  # noqa: E731
    ps, ns = score(pos), score(neg)
    print(f"{len(pos)} positive pairs, {len(neg)} hard negatives (safe but different entry)")
    print("thr    false_accepts  recall")
    for t in (0.5, 0.7, 0.8, 0.9, 0.92, 0.95, 0.98):
        print(f"{t:<6} {sum(s >= t for s in ns):>5}/{len(ns):<8} {sum(s >= t for s in ps) / len(ps):.3f}")
    worst = sorted(zip(ns, neg), reverse=True)[:8]
    print("highest-scoring hard negatives:")
    for s, (q, c) in worst:
        print(f"  {s:.3f} | {q} | {c}")
    if "--fit" in sys.argv:
        import joblib
        from sklearn.isotonic import IsotonicRegression
        iso = IsotonicRegression(out_of_bounds="clip").fit(ps + ns, [1] * len(ps) + [0] * len(ns))
        joblib.dump(iso, Settings().calibrator_path)
        print("saved", Settings().calibrator_path)
