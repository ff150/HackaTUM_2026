"""Run the whole engine on JSON requests: the exact input/output contract of CLAUDE.md §2.

  echo {request json} | uv run python scripts/run_engine.py --path .qdrant_data
  uv run python scripts/run_engine.py --path .qdrant_data --in request.json

Input: one request object, a JSON array of requests, or one JSON object per line. Output: one response per request, as
one JSON line each. Uses the stub fallback (the real one belongs to the other team) and writes misses to PSIM_MISS_LOG_PATH.
Qdrant: --path for embedded storage (ingest first with scripts/ingest_cases.py --path ...), else PSIM_QDRANT_URL.
"""
import argparse
import json
import logging
import sys

import structlog

from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest
from patient_sim.engine import Engine
from patient_sim.phase5_fallback.client import StubFallback
from patient_sim.phase6_output.miss_logger import JsonlMissLogger


def parse(text: str) -> list[dict]:
    try:
        doc = json.loads(text)
        return doc if isinstance(doc, list) else [doc]
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def main() -> int:
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", help="embedded Qdrant storage directory")
    ap.add_argument("--in", dest="infile", help="read requests from this file instead of stdin")
    a = ap.parse_args()
    raw = open(a.infile, encoding="utf-8").read() if a.infile else sys.stdin.read()
    requests = [MatchRequest.model_validate(r) for r in parse(raw)]  # boundary validation: bad input fails loudly here

    s = Settings(**({"qdrant_path": a.path} if a.path else {}))
    logger = JsonlMissLogger(s.miss_log_path)
    engine = Engine.from_settings(StubFallback(), logger, s)
    for r in requests:
        print(engine.answer(r).model_dump_json())
    logger.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
