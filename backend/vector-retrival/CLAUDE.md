# CLAUDE.md — Medical Patient Simulator (Answer Engine)

This file is the primary reference for any agent working in this repository. Read it fully before writing code. When this file and the code disagree, raise it with the user rather than silently picking one.

---

## 1. What we are building

A **virtual standardized patient** for medical students. A student speaks a question, an upstream STT layer transcribes it, and **this system** decides what the simulated patient says back. A downstream TTS layer voices the reply.

Our scope is strictly the box between STT and TTS:

```
STT ──► [ THIS PROJECT: question → patient reply ] ──► TTS
                          │
                          └──► External LLM fallback layer (NOT ours, call via contract)
```

The core idea is a **cache-first answer engine**. Every patient case (`patient_id`) has a curated bank of canonical questions with educator-approved, pre-generated answers stored in Qdrant. We try hard to match the student's question to one of those entries quickly and safely. Only when we are *not confident* do we fall back to an external LLM. Fallback answers are logged for educator review and may later be promoted into the vector DB, so the cache improves over time.

Two non-negotiable priorities drive every design decision:

1. **Clinical correctness / safety over hit rate.** Returning a wrong cached answer (e.g. "left arm" when asked about the right, or "yes" to a negated symptom) is far worse than a cache miss. When in doubt → miss → LLM fallback.
2. **Low latency.** The student is in a live spoken conversation. The local pipeline (Phases 1–4 + 6) should total roughly **< 100 ms p95 on CPU**, excluding the external fallback.

---

## 2. System boundary contract

These JSON shapes are the public API. Model them as Pydantic v2 models in `contracts/` and never change them without user sign-off.

**Input (from STT layer)**

```json
{
  "session_id": "sess_98a7f",
  "patient_id": "case_chest_pain_04",
  "current_question": "How long has that been going on?",
  "previous_conversation": [
    { "role": "student", "text": "What brings you in today?" },
    { "role": "patient", "text": "I've had a sharp pain in my chest." }
  ]
}
```

**Output (to TTS layer)**

```json
{
  "reply_text": "It started about two hours ago while I was mowing the lawn.",
  "source": "vector_db",
  "matched_entry_id": "qa_onset_012",
  "confidence": 0.96,
  "updated_conversation": [ "...previous turns...",
    { "role": "student", "text": "How long has that been going on?" },
    { "role": "patient", "text": "It started about two hours ago while I was mowing the lawn." }
  ]
}
```

- `source` ∈ `{"vector_db", "llm_fallback"}`.
- `role` ∈ `{"student", "patient"}`.
- `updated_conversation` = `previous_conversation` + the new student turn (original `current_question`, not the resolved one) + the new patient turn.

**External LLM fallback contract** (implemented by another team; we only call it)

```python
def generate_patient_fallback(request: FallbackRequest) -> FallbackResponse: ...
```

```json
// request
{
  "patient_id": "case_chest_pain_04",
  "current_question": "Does it feel worse when you take a deep breath?",
  "resolved_question": "Does the sharp chest pain feel worse when you take a deep breath?",
  "recent_history": [ /* last 4–6 turns */ ]
}
// response
{ "reply_text": "Yes, taking a deep breath makes it feel noticeably sharper." }
```

Persona and clinical guardrails for the fallback live in that external layer, keyed by `patient_id`. **Do not** implement persona prompting or patient facts on our side. Provide a stub/mock implementation behind an interface (`Protocol`) so the pipeline is testable end-to-end.

---

## 3. Pipeline overview

| Phase | Component | Latency budget | Input | Output |
|---|---|---|---|---|
| 1 | Context Resolver | 0.1–5 ms rules / < 50 ms hard cap LLM | `current_question`, last 2 turns, session `entities` | `resolved_question`, updated `entities`, `needs_clarification` |
| 2 | Topic, Negation & Intent | 2–8 ms total | `resolved_question`, `entities` | `metadata_slots`, `keywords`, `negated_concepts`, `strict_filter`, `route` |
| 3 | Qdrant Hybrid Search | 20–40 ms | `patient_id`, `resolved_question`, `metadata_slots`, `keywords`, `strict_filter` | top 3–5 `candidates` |
| 4 | Cross-Encoder Gate | 15–25 ms | `resolved_question`, `metadata_slots`, `negated_concepts`, `candidates` | Cache Hit → 6, Cache Miss → 5 |
| 5 | External LLM Fallback | external | `patient_id`, `current_question`, `resolved_question`, last 4–6 turns | `reply_text`, `source="llm_fallback"` |
| 6 | Output & Async Log | < 1 ms | reply, `source`, `previous_conversation` | final JSON + async miss queue |

Routing shortcuts:

- Phase 2 detects **more than one intent** → `route = "llm_fallback"` → skip Phases 3–4, go straight to Phase 5.
- Phase 4 prunes **all** candidates in safety checks → immediate Cache Miss → Phase 5.
- Phase 1 LLM exceeds its timeout → pass the **unresolved** question onward (do not block).

Each phase should be a separate module with a pure-ish function signature taking a typed input dataclass/Pydantic model and returning a typed output. The orchestrator (`pipeline.py`) wires them together, records per-phase timings, and owns routing decisions.

---

## 4. Phase-by-phase specification

### Phase 1 — Conversational Context Resolver

Purpose: turn follow-ups like *"How long has **that** been going on?"* or *"And its treatment?"* into standalone questions.

Session entity table (kept per `session_id`, updated incrementally each turn — never recompute from the whole history):

```python
entities = [
    {"name": "Myocardial infarction", "aliases": ["heart attack", "MI"], "type": "DISEASE", "last_mentioned": 1},
    {"name": "Aspirin", "aliases": ["acetylsalicylic acid"], "type": "DRUG", "last_mentioned": 2},
]
```

Two-step resolution:

1. **Deterministic rules (always first, 0.1–5 ms).** Detect pronouns (`it`, `they`, `its`, `this`, `that`) and ellipsis patterns. Resolve via `last_mentioned` recency, number agreement, and entity type compatibility (`DISEASE`, `SYMPTOM`, `DRUG`, `ANATOMY`). If exactly one candidate fits → return immediately.
2. **Rewrite LLM (only on ambiguity, < 50 ms hard cap; any model that meets the cap, see §5).** Triggered when rules fail or find competing entities (*"What about the other one?"*). The LLM must **only rewrite** into a standalone question or flag `needs_clarification`. It must **never answer** the question. Enforce a hard timeout; on timeout return the original question unchanged.

Rules for the agent:
- Keep the LLM prompt tiny and constrained (rewrite-only instruction, entity list, last 2 turns). Cap `max_new_tokens` (~40) — this is the real latency lever.
- Validate LLM output: reject if it looks like an answer rather than a question, or introduces entities not present in the entity table/context.
- If no pronoun/ellipsis is detected, skip resolution entirely (`resolved_question = current_question`).

### Phase 2 — Topic, Negation & Intent (zero LLM calls)

Run these four steps sequentially:

1. **Normalize & negation (~0.5 ms).** Lowercase, tokenize, map lay phrases to clinical concepts (*"short of breath"* → `dyspnea`). **Do not expand ambiguous acronyms** (`PE`, `MS`, `RA`, etc.) — leave them as-is. Tag negation scopes with a NegEx-style algorithm.
2. **Entity & slot extraction (~0.5–1 ms).** Aho-Corasick dictionary match against `SYMPTOM`, `ANATOMY`, `DRUG`, `CONDITION` vocabularies → `metadata_slots` and `keywords`. This happens **before** intent classification so its tags can be features.
3. **Intent & multi-intent gate (~1–3 ms).** Regex patterns first; fall back to **TF-IDF + Logistic Regression** using word/char n-grams plus entity and negation tags as features. If > 1 intent → `route = "llm_fallback"`.
4. **Filter flag (~0.1 ms).** `strict_filter = true` only on high-confidence extraction; otherwise `false` so Phase 3 searches only on `patient_id`.

### Phase 3 — Qdrant Hybrid Retrieval

1. Encode `resolved_question` as a **dense** vector and the normalized text / `keywords` as a **sparse** BM25 vector (`Qdrant/bm25`).
2. Build **one** Qdrant `Filter`: always `patient_id`; add `metadata_slots` conditions only when `strict_filter = true`.
3. Execute **one** `query_points` call with dense and sparse `prefetch` branches and server-side `Fusion.RRF`. Do **not** issue separate searches combined with `asyncio.gather`.
4. Return top 3–5 candidates: `entry_id`, `canonical_question`, `pre_generated_answer`, `hybrid_score` (plus payload slots needed for Phase 4 safety checks).

Guardrails:
- Create **payload indexes** on `patient_id` and every `metadata_slots` key at collection creation.
- **Never threshold raw RRF scores** (they sit around 0.01–0.033 and are rank-based, not similarity). Confidence is decided only in Phase 4.
- Pre-warm FastEmbed models at process startup (run a dummy encode), never lazily on the first request.

Suggested collection layout:

```python
# named vectors
vectors_config  = {"dense": VectorParams(size=384, distance=Distance.COSINE)}
sparse_vectors_config = {"bm25": SparseVectorParams(modifier=Modifier.IDF)}
# payload per point
{
  "entry_id": "qa_onset_012",
  "patient_id": "case_chest_pain_04",
  "canonical_question": "When did the chest pain start?",
  "pre_generated_answer": "It started about two hours ago while I was mowing the lawn.",
  "intent": "onset",
  "symptom": ["chest_pain"], "anatomy": ["chest"], "laterality": null,
  "negated": [], "temporal": "onset"
}
```

### Phase 4 — Cross-Encoder Confidence Gate

1. **Pre-inference safety checks (< 0.5 ms).** Prune any candidate that hard-contradicts the query's `metadata_slots` / `negated_concepts` on: **negation**, **laterality** (left/right/bilateral), **anatomy**, **temporal context** (current vs. past vs. family history; onset vs. duration), **symptom characteristics** (sharp vs. dull, etc.). If none survive → Cache Miss.
2. **Batched scoring (~10–20 ms).** Score all surviving `(resolved_question, canonical_question)` pairs in **one batched ONNX forward pass**. No Python multiprocessing, no per-pair calls.
3. **Confidence gate.** Look at all safe candidates, not just rank #1. If the best **calibrated** score ≥ threshold (start at `0.92`) → Cache Hit; else → Cache Miss. The threshold must be tuned on an eval set of clinical paraphrases vs. near-miss traps (see §7).

The model must be a **symmetric equivalence / paraphrase or NLI** cross-encoder, not a query→passage relevance reranker (relevance models happily score "Is the pain on the left?" high against "Is the pain on the right?").

### Phase 5 — External LLM Fallback

Call `generate_patient_fallback()` with `patient_id`, original `current_question`, `resolved_question`, and the last 4–6 turns. Set `source = "llm_fallback"`. We own timeouts/retries/error handling around the call, not the content.

### Phase 6 — Output & Async Log

- **Synchronous:** append student + patient turns, build output JSON, return.
- **Asynchronous:** if `source == "llm_fallback"`, enqueue `(patient_id, resolved_question, generated_reply_text)` for **offline educator review**. Nothing gets promoted to Qdrant automatically — promotion requires human approval. Logging must never block or fail the response.

---

## 5. Recommended libraries & modules

Default language is **Python 3.11+**. The spec mentions C++ as an option; only move hot paths to C++ if profiling proves Python can't meet the budget.

**Model choice is open.** The model names below are starting points, not requirements. Any model (small local, quantized, or frontier such as Claude Opus 5.5) may be used for a component if it passes the eval sets (§7) and the latency budget for that phase (§3). Don't reject a stronger model just because it is larger; measure it. Frontier models are unrestricted for offline work (case authoring, eval-set generation, paraphrase/near-miss data synthesis, educator tooling, intent-training labels). On the request path, the phase budget is the only limit; it currently rules out remote calls in Phases 1–4 and 6, and Phase 5 is the external fallback layer.

### Core / infrastructure

| Need | Library | Notes |
|---|---|---|
| Env & deps | `uv` | Lockfile committed. |
| Data contracts | `pydantic` v2 | All I/O models, strict validation at the boundary. |
| Fast JSON | `orjson` | For serialization in hot path and logs. |
| Settings | `pydantic-settings` | Thresholds, model paths, Qdrant URL, timeouts via env/config. |
| HTTP service (if exposed) | `fastapi` + `uvicorn` | Pipeline itself is CPU-bound and synchronous; don't make phases `async` without reason. |
| Logging / tracing | `structlog`, optionally `opentelemetry-sdk` | Log per-phase timings and routing decision for every request. |
| Lint / types | `ruff`, `mypy` or `pyright` | Type-hint everything. |
| Tests | `pytest`, `pytest-benchmark`, `hypothesis` (optional) | Benchmarks guard latency budgets. |

### Phase 1 — Context resolution

| Need | Library | Notes |
|---|---|---|
| Tokenization / parsing | `spaCy` (small pipelines; disable unused components) | Load once at startup. |
| Biomedical NER | `OpenBioNER` (per spec), `scispaCy` (`en_core_sci_sm`, `en_ner_bc5cdr_md`) as alternative/complement | Use incrementally on the new turn only. |
| Local LLM runtime (one option) | `onnxruntime-genai` or `openvino-genai` | Quantization is a latency tool, not a rule; use it only if the model needs it to meet the cap. |
| Model export / quantization | `optimum[onnxruntime]` / `optimum-intel` | |
| Candidate LLMs | Qwen2.5-0.5B/1.5B-Instruct, Llama-3.2-1B-Instruct, Phi-3.5-mini, or any other model | Benchmark each against the 50 ms cap on target hardware and keep the best one that fits. Size is not a criterion. |
| Hard timeout | `concurrent.futures` with a dedicated single worker thread + `max_new_tokens` cap | Return unresolved question on timeout. |

### Phase 2 — Normalization, negation, entities, intent

| Need | Library | Notes |
|---|---|---|
| Negation / context | `medspaCy` (ConText, NegEx) or `negspacy` | ConText also gives historical/hypothetical/family flags, useful for temporal safety checks. |
| Dictionary matching | `pyahocorasick` | Build automata once at startup; one per vocabulary type or one combined with type payloads. |
| Fuzzy lay-term matching | `rapidfuzz` | Only for offline vocab building or small fallback; keep out of the hot path if possible. |
| Intent classifier | `scikit-learn` (`TfidfVectorizer`, `LogisticRegression`, `CalibratedClassifierCV`) | Persist with `joblib`. Multi-intent via one-vs-rest probabilities above threshold. |
| Vocabulary sources | UMLS Metathesaurus, SNOMED CT, RxNorm, MeSH, Consumer Health Vocabulary (CHV) for lay → clinical mapping | **Check licensing** (UMLS/SNOMED need licenses). Store compiled vocabularies as versioned files in `data/vocab/`. |

### Phase 3 — Retrieval

| Need | Library | Notes |
|---|---|---|
| Vector DB | Qdrant server (Docker) | |
| Client | `qdrant-client` (≥ 1.10 for the Query API / `query_points` with `prefetch` + `FusionQuery(fusion=Fusion.RRF)`) | Use the **synchronous** client. |
| Embeddings | `fastembed` | Dense: `BAAI/bge-small-en-v1.5` (384-d, fast default). Sparse: `Qdrant/bm25`. Evaluate a biomedical embedder only if eval shows clear gains within budget. |

### Phase 4 — Gate

| Need | Library | Notes |
|---|---|---|
| Inference | `onnxruntime` (CPU EP), session created once, `intra_op_num_threads` tuned | |
| Tokenizer | `tokenizers` (HF fast tokenizer, Rust) | Avoid importing full `transformers` in the serving path. |
| Export | `optimum[onnxruntime]`, optional dynamic INT8 quantization | |
| Candidate models | `cross-encoder/quora-distilroberta-base` (duplicate-question), `cross-encoder/stsb-TinyBERT-L4`, `cross-encoder/nli-MiniLM2-L6-H768`, or any symmetric paraphrase/NLI cross-encoder that passes §7 | Fine-tune on in-domain paraphrase vs. near-miss pairs with `sentence-transformers` `CrossEncoder` trainer. |
| Calibration | `scikit-learn` `IsotonicRegression` or Platt / temperature scaling | The 0.92 threshold applies to the **calibrated** score. |

### Phase 6 — Async queue

Start simple: a `queue.Queue` drained by a background thread writing to SQLite or JSONL. Swap for Redis Streams / a real broker only if deployment requires it. Keep it behind a small `MissLogger` interface.

---

## 6. Suggested repository layout

```
src/patient_sim/
  contracts/          # Pydantic models: input, output, fallback, candidates, entities
  phase1_context/     # rules.py, llm_rewriter.py, entity_table.py
  phase2_nlu/         # normalize.py, negation.py, entities.py, intent.py, filter_flag.py
  phase3_retrieval/   # qdrant_store.py, encoders.py, query_builder.py
  phase4_gate/        # safety_checks.py, cross_encoder.py, calibration.py
  phase5_fallback/    # client.py (Protocol + stub/mock)
  phase6_output/      # assemble.py, miss_logger.py
  pipeline.py         # orchestrator + routing + timing
  startup.py          # model loading & pre-warming
  config.py
data/
  vocab/              # compiled vocabularies (versioned)
  cases/              # per-patient Q/A banks (source of truth for Qdrant ingest)
  eval/               # paraphrase / near-miss / multi-intent / coreference test sets
models/               # exported ONNX models (gitignored, fetched by script)
scripts/              # ingest_cases.py, train_intent.py, export_onnx.py, calibrate_gate.py
tests/                # unit/, integration/, benchmarks/
```

---

## 7. Evaluation & testing expectations

Correctness of the cache-hit decision is the main quality metric. Maintain these eval sets in `data/eval/` and run them in CI:

- **Paraphrase positives** — different wordings that must hit the same entry.
- **Near-miss traps** — same words, different meaning: negation flips, left vs. right, current vs. past vs. family history, onset vs. duration, sharp vs. dull, patient vs. relative. These **must** miss (or hit the correct different entry).
- **Coreference cases** — multi-turn snippets with expected `resolved_question` or `needs_clarification`.
- **Multi-intent cases** — "When did it start and does anything make it better?" → must route to fallback.
- **Acronym ambiguity** — `PE`, `MS`, `RA` must not be silently expanded.

Report: precision of cache hits (primary, target very high), hit rate (secondary), and per-phase p50/p95 latency. A change that raises hit rate but lowers hit precision is a regression.

Latency tests: `pytest-benchmark` per phase with budgets from §3; fail CI on p95 regressions. Always benchmark with models pre-warmed.

---

## 8. Hard rules for agents

- **Never** let any local component generate a patient answer. Answers come only from `pre_generated_answer` (Qdrant) or the external fallback.
- **Never** threshold RRF scores; **never** skip Phase 4 for a vector DB answer.
- **Never** auto-promote fallback answers into Qdrant.
- **Never** expand ambiguous clinical acronyms.
- Load and warm all models once at startup; no lazy loading in request path.
- One Qdrant request per question; one batched ONNX pass per question in Phase 4.
- On any internal error or timeout in Phases 1–4, degrade toward **LLM fallback** (or pass-through for Phase 1), never toward returning a possibly-wrong cached answer.
- Keep the boundary contracts in §2 stable; propose changes to the user before making them.
- Don't add patient persona logic or clinical facts in code — patient content lives in `data/cases/` and the external fallback layer.

---

## 9. Open questions (confirm with the user before deciding)

- On `llm_fallback`, what should `matched_entry_id` and `confidence` be? (Proposed: `null` and `null`.)
- How should `needs_clarification = true` be surfaced? Route to fallback, or return a canned "Sorry, which one do you mean?" patient reply?
- Is `previous_conversation` sent in full every turn, and is the session entity table persisted server-side between requests (Redis / in-memory with TTL)?
- Target deployment hardware (CPU model, cores) — needed to validate latency budgets and pick model sizes.
- Language: English only, or multilingual?
- Who owns the case-authoring format for `data/cases/` and the educator review tool for the miss queue?
