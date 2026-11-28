"""Terminal review tool for the matcher.

  uv run python scripts/review.py                       scripted review on the sample patient (abdominal pain)
  uv run python scripts/review.py --interactive         type your own questions as the student
  uv run python scripts/review.py --interactive --patient case_chest_pain_04

Reading the output: HIT = canned answer from the bank; MISS = would be sent to the external LLM fallback.
In the scripted review each line is also marked OK / WRONG HIT (clinical error!) / MISSED (safe, lost a hit).
"""
import os
import argparse
import json
import logging
import sys
from pathlib import Path

import structlog
from qdrant_client import QdrantClient

from patient_sim.config import Settings
from patient_sim.contracts import FallbackRequest, MatchRequest, Turn
from patient_sim.phase5_fallback.client import StubFallback
from patient_sim.startup import build_pipeline

structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
ROOT = Path(__file__).parents[1]
C = {"g": "32", "r": "31;1", "y": "33", "d": "2", "b": "1", "c": "36"} if sys.stdout.isatty() else {}


def paint(text: str, c: str) -> str:
    return f"\033[{C[c]}m{text}\033[0m" if c in C else text


def ask(pipe, pid, sid, history, q):
    """One student turn: returns the MatchResult and the patient reply, and extends history in place."""
    res = pipe.match(MatchRequest(session_id=sid, patient_id=pid, current_question=q, previous_conversation=list(history)))
    reply = res.reply_text if res.hit else StubFallback().generate_patient_fallback(
        FallbackRequest(patient_id=pid, current_question=q, resolved_question=res.resolved_question, recent_history=history)).reply_text
    history += [Turn(role="student", text=q), Turn(role="patient", text=reply)]
    return res, reply


def show(res, reply, q, expect=..., n=None):
    ms = sum(res.timings.values())
    if expect is ...:
        verdict, vc = "", "d"
    elif res.hit and res.entry_id == expect:
        verdict, vc = "OK", "g"
    elif res.hit:
        verdict, vc = f"WRONG HIT (expected {expect or 'a miss'})", "r"
    elif expect:
        verdict, vc = f"MISSED (expected {expect}; safe, goes to fallback)", "y"
    else:
        verdict, vc = "OK (correctly missed)", "g"
    print(f"{paint('Student:', 'b')} {q}")
    if res.resolved_question != q:
        print(f"  resolved   -> {res.resolved_question}")
    if res.hit:
        print(f"  {paint('HIT', 'g')}  {res.entry_id}  conf={res.confidence:.2f}  {ms:.0f} ms")
    else:
        print(f"  {paint('MISS', 'y')} reason={res.route_reason}  {ms:.0f} ms  -> external LLM fallback")
    print(f"  Patient: {paint(reply, 'c')}" + ("   [stub fallback]" if not res.hit else ""))
    if verdict:
        print(f"  {paint(verdict, vc)}")
    print()
    return verdict.split(" ")[0] if verdict else ""


def scripted(pipe):
    spec = json.loads((ROOT / "data/eval/review_abdominal.json").read_text(encoding="utf-8"))
    pid, tally, wrong = spec["patient_id"], {"OK": 0, "WRONG": 0, "MISSED": 0}, []
    for i, scene in enumerate(spec["scenes"]):
        print(paint(f"=== {scene['title']} ===", "b") + "\n")
        history: list[Turn] = []
        for t in scene["turns"]:
            res, reply = ask(pipe, pid, f"review{i}", history, t["q"])
            v = show(res, reply, t["q"], t["expect"])
            tally[v] += 1
            if v == "WRONG":
                wrong.append(t["q"])
    print(paint("=== Summary ===", "b"))
    print(f"OK {tally['OK']}   MISSED (safe) {tally['MISSED']}   WRONG HIT {tally['WRONG']}")
    for q in wrong:
        print(paint(f"  WRONG HIT: {q}", "r"))
    return 1 if wrong else 0


def interactive(pipe, pid):
    print(f"Patient {pid}. Type a student question; ':reset' new session, ':quit' to leave.\n")
    history: list[Turn] = []
    n = 0
    while True:
        try:
            q = input(paint("student> ", "b")).strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if q in (":quit", ":q"):
            return 0
        if q == ":reset":
            history, n = [], n + 1
            print("(new session)\n")
        elif q:
            res, reply = ask(pipe, pid, f"interactive{n}", history, q)
            show(res, reply, q)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--interactive", action="store_true")
    ap.add_argument("--patient", default="case_abdominal_pain_07")
    a = ap.parse_args()
    print("Loading models and case banks (a few seconds)...\n")
    pipe = build_pipeline(Settings(), QdrantClient(os.environ.get("PSIM_TEST_QDRANT_URL") or ":memory:"), ROOT / "data/cases")
    sys.exit(interactive(pipe, a.patient) if a.interactive else scripted(pipe))
