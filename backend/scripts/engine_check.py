"""Ask the answer engine directly and show why each question hits or misses (no server, no OpenAI calls).

  cd backend
  .venv\\Scripts\\python.exe scripts\\engine_check.py
  .venv\\Scripts\\python.exe scripts\\engine_check.py --persona brave_face --ask "Have you ever smoked?"

Stop the server first: the embedded vector store (.qdrant_data) allows one process at a time.
Loads the engine exactly like the backend does (backend/app/answer_engine.py), then prints for each question
the route reason (cache_hit, below_threshold, no_safe_candidates, ...), the gate score, what was retrieved
and what survived the safety checks.
"""

import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ENGINE_DIR = BACKEND / "vector-retrival"
sys.path.insert(0, str(ENGINE_DIR / "src"))

QUESTIONS = [
    "How long have you had the cough?",       # word for word a bank question
    "How long has the cough been going on?",  # one of its alt phrasings
    "Do you smoke?",
    "Have you ever smoked?",
    "What colour is the phlegm?",
    "Have you had a temperature?",
    "Any chest pain?",
    "What is your name?",
]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--case", default="cough_and_fever")
    ap.add_argument("--persona", default="stoic")
    ap.add_argument("--ask", action="append", help="your own question (repeat the flag)")
    ap.add_argument("--qdrant", default=str(ENGINE_DIR / ".qdrant_data"))
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")

    from qdrant_client import models

    from patient_sim.config import Settings
    from patient_sim.contracts import MatchRequest
    from patient_sim.phase3_retrieval.qdrant_store import COLLECTION
    from patient_sim.startup import build_pipeline

    s = Settings(qdrant_path=a.qdrant)
    print(f"store       {a.qdrant}")
    print(f"gate model  {s.cross_encoder_dir} (exists: {Path(s.cross_encoder_dir).exists()})")
    print(f"model cache {s.model_cache_dir}")
    pipeline = build_pipeline(s)  # loads and warms the models, like the server
    client, patient = pipeline.client, f"{a.case}_{a.persona}"
    if not client.collection_exists(COLLECTION):
        sys.exit("No collection in the store: run scripts/ingest_cases.py --path .qdrant_data in backend/vector-retrival")
    total = client.count(COLLECTION, exact=True).count
    mine = client.count(COLLECTION, exact=True, count_filter=models.Filter(
        must=[models.FieldCondition(key="patient_id", match=models.MatchValue(value=patient))])).count
    print(f"collection  {COLLECTION}: {total} points in all, {mine} for {patient}; gate threshold {s.gate_threshold}\n")

    for i, q in enumerate(a.ask or QUESTIONS):
        r = pipeline.match(MatchRequest(session_id=f"check{i}", patient_id=patient, current_question=q))
        print(f"Q  {q}")
        print(f"   {r.route_reason}   best score {r.best_score}   closest {r.matched_question!r}")
        if r.resolved_question != q:
            print(f"   resolved to: {r.resolved_question}")
        print(f"   retrieved {r.trace.get('retrieved')}")
        print(f"   safe      {r.trace.get('safe')}   scores {r.trace.get('scores')}")
        if r.hit:
            print(f"   -> {r.reply_text}")
        print()


if __name__ == "__main__":
    main()
