"""Load case banks into Qdrant (the "database injection" step).

  uv run python scripts/ingest_cases.py                          validate + ingest data/cases/*.json into PSIM_QDRANT_URL
  uv run python scripts/ingest_cases.py --path .qdrant_data      ...into embedded local storage (no server needed)
  uv run python scripts/ingest_cases.py data/cases/my_case.json  only specific files
  uv run python scripts/ingest_cases.py --check                  validate only, write nothing

Ingest REPLACES each patient's bank (existing points for that patient_id are deleted first), so it is idempotent
and entries removed from a file disappear. Re-run it after editing a case file or the vocabulary / rewrite rules.
"""
import argparse
import sys
from pathlib import Path

from pydantic import ValidationError
from qdrant_client import QdrantClient

from patient_sim.config import ROOT, Settings
from patient_sim.phase3_retrieval.encoders import Encoders
from patient_sim.phase3_retrieval.qdrant_store import COLLECTION, ingest, load_case_file, vocab_version


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*", help="case files (default: data/cases/*.json)")
    ap.add_argument("--path", help="embedded Qdrant storage directory (overrides PSIM_QDRANT_URL)")
    ap.add_argument("--check", action="store_true", help="validate only")
    a = ap.parse_args()

    files = [Path(f) for f in a.files] or sorted((ROOT / "data/cases").glob("*.json"))
    cases, failed = [], False
    for f in files:
        try:
            cases.append(load_case_file(f))
            n = sum(1 + len(e.alt_questions) for e in cases[-1].entries)
            print(f"ok    {f.name}: patient {cases[-1].patient_id}, {len(cases[-1].entries)} entries, {n} phrasings")
        except (ValidationError, ValueError, OSError) as e:
            failed = True
            print(f"ERROR {f.name}: {e}")
    if failed:
        print("\nNothing was ingested: fix the errors above first.")
        return 1
    if a.check:
        return 0

    s = Settings()
    path = a.path or s.qdrant_path
    client = QdrantClient(path=path) if path else QdrantClient(url=s.qdrant_url)
    enc = Encoders(cache_dir=s.model_cache_dir)
    for case in cases:
        ingest(client, enc, case.patient_id, [e.model_dump() for e in case.entries])
    total = client.count(COLLECTION).count
    print(f"\nIngested {len(cases)} patient(s). Collection '{COLLECTION}' now holds {total} points (vocab version {vocab_version()}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
