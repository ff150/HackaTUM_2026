# Plan: question-matching engine (Phases 1–4 + routing)

## Context
`backend/vector-retrival/` contains only CLAUDE.md. Build the cache-first matcher: student question → either a safe cached `pre_generated_answer` (Qdrant) or a "miss" that is handed to the external fallback. Scope is Phases 1–4 and the `pipeline.py` router. Out of scope: STT/TTS, the real fallback LLM (stub only), the educator tool, integration with `backend/app`. Priority is hit **precision** over hit rate. Budget is <100 ms p95 on CPU.

Output of the module: `MatchResult { hit: bool, entry_id, reply_text, confidence, resolved_question, route_reason, timings }`. On miss the caller does Phase 5.

## Layout (per CLAUDE.md §6, trimmed to what we need)
```
src/patient_sim/
  contracts/        input/output/candidate/entity Pydantic v2 models, Protocols (FallbackClient, MissLogger)
  phase1_context/   rules.py, entity_table.py, llm_rewriter.py (optional, last)
  phase2_nlu/       normalize.py, negation.py, entities.py, intent.py, filter_flag.py
  phase3_retrieval/ encoders.py, qdrant_store.py, query_builder.py
  phase4_gate/      safety_checks.py, cross_encoder.py, calibration.py
  pipeline.py       routing, per-phase timing, degrade-to-miss on any error
  startup.py, config.py
data/{vocab,cases,eval}/   scripts/   tests/{unit,integration,benchmarks}
```
`pyproject.toml` with uv; deps: pydantic, pydantic-settings, qdrant-client, fastembed, onnxruntime, tokenizers, pyahocorasick, scikit-learn, joblib, orjson, structlog, pytest(+benchmark). Use `medspaCy`/spaCy only if a hand-written NegEx (~60 lines, trigger-phrase windows) proves insufficient; start without it to save latency and dependencies.

## Build order (each step ends with its tests green)

1. **Scaffold + contracts + config.** Models from §2, `MatchResult`, `Candidate`, `Entity`, `QuerySlots`. Thresholds, model paths, Qdrant URL via pydantic-settings.
2. **Eval sets first (`data/eval/*.jsonl`).** Generated offline (frontier LLM allowed): paraphrase positives, near-miss traps (negation, L/R, current/past/family, onset/duration, sharp/dull, patient/relative), coreference, multi-intent, acronym (PE/MS/RA). Plus a small seed case bank in `data/cases/` (one or two patients, ~40 Q/A each, with slot payloads). This is the yardstick for every later step. Report hit precision, hit rate, per-phase p50/p95 (`scripts/eval.py`).
3. **Phase 2 (NLU) — pure Python, no models.** Order: normalize + lay→clinical map from `data/vocab/lay_terms.json` (no acronym expansion) → NegEx scopes → Aho-Corasick slots (symptom/anatomy/drug/condition, plus laterality, temporal, character as slot keys) → regex intents → `strict_filter`. Multi-intent gate: regex first ("and"/"also" joining two intent hits). The TF-IDF+LR intent classifier (`scripts/train_intent.py`, labels from offline LLM synthesis) comes after regexes work; skip it if regexes cover the eval set. Vocabulary: start with a hand-curated small vocab; UMLS/SNOMED are licensed, so only use CHV/MeSH-style open sources, and record licences.
4. **Phase 4 safety checks (`safety_checks.py`).** Pure functions comparing query slots vs candidate payload: negation, laterality, anatomy, temporal context, character. Hard-contradiction → prune. Heavy unit tests with the near-miss set. Do this before the model because it's the main safety net and needs no model.
5. **Phase 3 retrieval.** `encoders.py` loads FastEmbed `bge-small-en-v1.5` + `Qdrant/bm25` once and warms them. `qdrant_store.py` creates the collection (named dense+bm25 sparse with IDF, payload indexes on `patient_id` and every slot key). `scripts/ingest_cases.py` embeds the case bank and upserts. `query_builder.py` builds one Filter and one `query_points` call with two prefetches and RRF. Never threshold the RRF score. Integration test against a Qdrant docker container (or `QdrantClient(":memory:")` for unit tests, which supports query_points).
6. **Phase 4 cross-encoder.** Export a symmetric paraphrase model to ONNX (`scripts/export_onnx.py`; try `cross-encoder/quora-distilroberta-base`, `stsb-TinyBERT-L4`), session created once, one batched pass over surviving candidates, `tokenizers` for tokenization. `scripts/calibrate_gate.py` fits isotonic regression on the eval pairs and picks the threshold (start at 0.92 calibrated). If it fails the near-miss set, fine-tune with `sentence-transformers` CrossEncoder on in-domain pairs. Gate: best calibrated score over all safe candidates ≥ threshold → hit.
7. **Phase 1 context resolver.** Per-session entity table (in-memory dict with TTL behind a small `SessionStore` interface), updated only from the new turn using the Phase 2 Aho-Corasick matcher (so no spaCy/NER at first). Rules: pronoun/ellipsis detection, recency + number agreement + type compatibility, resolve if exactly one candidate. If ambiguous → mark `needs_clarification` (default: treated as a miss, see open questions). The Rewrite LLM (≤50 ms, ≤40 new tokens, single worker thread with hard timeout, output validation) is a separate final step, built only if the rules fail too many coreference eval cases.
8. **`pipeline.py` + `startup.py`.** Order: Phase 1 → 2 → (multi-intent → miss) → 3 → 4. Wrap each phase so any exception or timeout in Phases 2–4 returns a miss. Per-phase timings via structlog. Async miss logger is a stub (`MissLogger` Protocol, JSONL writer) only because Phase 6 is not in scope.
9. **Benchmarks + CI.** `pytest-benchmark` per phase against the §3 budgets, run with models warmed; eval-set runner fails CI if hit precision drops.

## Reused existing code
Nothing in `backend/app` is reused (the user asked for no integration). `backend/app/cases.py` defines the project's case schema; the `data/cases/` bank here is a separate matcher-specific Q/A format. Aligning the two is left for the integration step.

## Open questions (defaults I'll use unless told otherwise)
- Miss result: `matched_entry_id=null`, `confidence=null`.
- `needs_clarification` → treated as a miss and passed to fallback (no canned reply).
- Session entity table: in-memory with TTL; full `previous_conversation` sent each turn.
- English only; CPU-only deployment, hardware unknown, so latency numbers must be re-measured on target.

## Verification
- `pytest tests/unit` (safety checks, NegEx, slots, intents, rules resolver).
- `pytest tests/integration` with Qdrant (docker or in-memory): ingest the seed bank, run the full pipeline over `data/eval`.
- `python scripts/eval.py`: hit precision on near-miss traps must be 100% on the seed sets, with paraphrase hit rate reported. Any regression in precision is a failure.
- `pytest tests/benchmarks`: p95 under 100 ms for Phases 1–4 combined with models warmed.
