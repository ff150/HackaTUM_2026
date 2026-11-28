# Patient-reply engine: integration and handoff guide

What the engine does: a student's spoken question comes in (already transcribed), and the engine returns what the
simulated patient says back. It tries to match the question to an educator-approved, pre-written answer in a
vector database. When it is not confident, it asks the external LLM layer instead. Wrong cached answers are worse
than cache misses, so the engine is built to **miss when in doubt**.

```
STT ──► MatchRequest ──► [ Engine.answer ] ──► EngineOutput ──► TTS
                              │
                 miss ────────┴──► FallbackRequest ──► external LLM layer ──► FallbackResponse
                              │
                 (LLM-generated replies) ──► miss queue (JSONL) ──► educator review ──► case file ──► ingest
```

Contents: [1 Input](#1-input) · [2 Database injection](#2-database-injection-case-files) ·
[3 LLM fallback](#3-llm-fallback-input-and-output) · [4 Final handoff](#4-final-handoff-output-and-miss-queue) ·
[5 Running it](#5-running-and-configuring-the-engine) · [6 Behaviour and limits](#6-behaviour-guarantees-and-known-limits)

All JSON shapes below are the public contract (CLAUDE.md §2). They are Pydantic models in
`src/patient_sim/contracts/__init__.py`; do not change them without sign-off from the project owner.
The input and the cache-hit output examples are real outputs from the current build. The fallback response, the fallback-style output and the
miss-queue line are **illustrative**: the real fallback layer is not built yet and the stub always answers "I'm not sure how to answer that."

---

## 1. Input

Model: `MatchRequest`. One request per student question.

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

| Field | Type | Rules |
|---|---|---|
| `session_id` | string, non-empty | One conversation. The engine keeps a small per-session memory (what was talked about) so it can resolve "it" / "that". Reuse the same id for every turn of a conversation. |
| `patient_id` | string, non-empty | Selects which patient's question bank is searched. Must equal the `patient_id` of an ingested case file. An unknown id is not an error: every question becomes a fallback call. |
| `current_question` | string, not blank | The raw STT text of the question just asked. Spoken style is fine: no punctuation, fillers ("um so..."), lower case. |
| `previous_conversation` | list of turns, default `[]` | **Send the full conversation so far, every turn.** Oldest first. Each turn is `{"role": "student" \| "patient", "text": "..."}`. |

Behaviour to know about:

- **Validation is strict at the boundary.** A blank question, an empty id or a role other than `student`/`patient`
  raises a Pydantic `ValidationError` *before* the engine runs. Handle that in the caller. Once a request is valid,
  `answer()` does not raise.
- **The engine is stateless between requests in effect.** Its per-session memory is rebuilt from `previous_conversation`
  when missing, so a restart or a different worker only costs the memory, not correctness. Do not rely on server-side
  history: the engine only ever sees what you send.
- **One question per request.** Questions that ask two things ("When did it start and does anything help?") are routed
  to the LLM fallback on purpose.
- **Pronouns** ("it", "that", "its") are resolved from the conversation. Examples: "How long has that been going on?" with
  a patient turn about chest pain becomes "How long has the chest pain been going on?". If the referent is ambiguous or
  missing, the question goes to the fallback unresolved.
- English only.

---

## 2. Database injection (case files)

Each patient is one JSON file in `data/cases/`. The files are the **source of truth**; Qdrant is rebuilt from them.
Model: `CaseFile` / `CaseEntry`.

```json
{
  "patient_id": "case_chest_pain_04",
  "entries": [
    {
      "entry_id": "qa_onset",
      "canonical_question": "When did the chest pain start?",
      "pre_generated_answer": "It started about two hours ago while I was mowing the lawn.",
      "alt_questions": [
        "When did the chest pain begin?",
        "When did you first notice the chest pain?"
      ]
    }
  ]
}
```

| Field | Rules |
|---|---|
| `patient_id` | Non-empty. Must match the `patient_id` the STT/orchestration layer will send. |
| `entries` | At least one. `entry_id` values must be unique within the file. |
| `entry_id` | Stable identifier, returned to the caller as `matched_entry_id`. Do not reuse an id for a different question. |
| `canonical_question` | The main phrasing, written as a student would ask it. |
| `pre_generated_answer` | The patient's reply, spoken as the patient (first person). **Must not be empty**: a hit would speak silence, so ingest rejects it. |
| `alt_questions` | Optional. Other phrasings of the **same** question. Each one is searched as its own point and shares the answer. |

### How to write good entries (this is what keeps the engine safe)

- **One entry = one distinct question.** "Do you smoke?", "How many cigarettes a day?" and "Have you tried to quit?" are three entries.
- **An alt phrasing must mean exactly the same thing**, so the same answer is right for it. Keep these fixed between a
  canonical and its alts: *which side* (left/right), *who* (you vs a relative), *when* (now vs past vs onset vs duration),
  *negation* (a question that contains "not" is a different question), *which drug or condition*, *how it feels*
  (sharp vs dull). The engine blocks a match when those differ, so a sloppy alt will not cause a wrong answer, but it will
  never match either.
- **Add alts for real student wording**, especially anything that shows up in the miss queue. Alts are the cheapest way to
  improve the hit rate.
- **Answers must fit every phrasing of the entry.** If an alt asks "how often" but the answer only says "yes", split it into
  its own entry.

### Validation (run before ingesting)

```
uv run python scripts/ingest_cases.py --check          # all of data/cases/*.json
uv run python scripts/ingest_cases.py --check data/cases/my_case.json
```

Rejected with a clear message: empty fields, blank alts, duplicate `entry_id`, malformed JSON, and **two different entries
whose phrasings collapse to the same normalized question** (they would be indistinguishable to the engine).

### Ingesting

```
uv run python scripts/ingest_cases.py                          # into PSIM_QDRANT_URL (default http://localhost:6333)
uv run python scripts/ingest_cases.py --path .qdrant_data      # into embedded local storage, no server (single process)
uv run python scripts/ingest_cases.py data/cases/my_case.json  # only some files
```

- **Ingest replaces a patient's bank.** Existing points for that `patient_id` are deleted first, so the command is idempotent
  and entries you delete from a file disappear. Other patients are untouched.
- **Re-run ingest** after editing a case file, and after any change to `data/vocab/vocab.json` or
  `src/patient_sim/phase2_nlu/rewrites.py` (each point records the `vocab_version` it was built with).
- The engine does not ingest at startup in production. If the collection is missing it logs `collection_missing` and every
  question becomes a fallback call (it never guesses).

### What ingest stores in Qdrant (for reference)

Collection `patient_qa`: **one point per phrasing** (canonical + each alt).

| Part | Content |
|---|---|
| Point id | `uuid5(patient_id/entry_id/phrasing_index)`, stable across re-ingests |
| Dense vector `dense` | 384-d, cosine, `BAAI/bge-small-en-v1.5` of the phrasing |
| Sparse vector `bm25` | `Qdrant/bm25` (IDF modifier) of the normalized phrasing |
| Payload | `patient_id`, `entry_id`, `canonical_question` (the phrasing this point represents), `pre_generated_answer`, `vocab_version`, and the **slots** derived automatically from the phrasing: `symptom[]`, `anatomy[]`, `drug[]`, `condition[]`, `laterality`, `temporal`, `character`, `has_negation`, `negated[]`, `intents[]` |
| Payload indexes | keyword indexes on `patient_id`, `symptom`, `anatomy`, `drug`, `condition`, `laterality`, `temporal`, `character`, `intents` |

Slots are **never hand-written**: they are computed from the phrasing text with the same analyzer used on live questions,
so query and bank always agree. Words the vocabulary does not know produce empty slots; that is safe, but those questions
match less often. To teach the engine new words, extend `data/vocab/vocab.json` (symptoms, drugs, conditions, lay terms)
and `rewrites.py` (paraphrase rules), then re-ingest.

---

## 3. LLM fallback: input and output

The fallback is implemented by **another team**. The engine only calls it, through this interface
(`FallbackClient` in `contracts/__init__.py`):

```python
def generate_patient_fallback(self, request: FallbackRequest) -> FallbackResponse: ...
```

**Request** (`FallbackRequest`), sent as JSON-compatible fields:

```json
{
  "patient_id": "case_chest_pain_04",
  "current_question": "Is it burning?",
  "resolved_question": "Is the chest pain burning?",
  "recent_history": [
    { "role": "student", "text": "What brings you in today?" },
    { "role": "patient", "text": "I've had a sharp pain in my chest." }
  ]
}
```

| Field | Meaning |
|---|---|
| `patient_id` | Which patient persona/guardrails to apply. **Persona and clinical facts live in the fallback layer**, keyed by this id. The engine never holds patient facts or prompts. |
| `current_question` | Exactly what the student said. |
| `resolved_question` | The same question with pronouns replaced ("it" became "the chest pain"). Equal to `current_question` when nothing was resolved or resolution failed. |
| `recent_history` | The last 6 turns (setting `PSIM_FALLBACK_HISTORY_TURNS`), oldest first, **before** the current question. |

**Response** (`FallbackResponse`):

```json
{ "reply_text": "Yes, it's more of a burning feeling when I breathe in." }
```

`reply_text` must be a non-empty string, spoken as the patient.

**When is it called?** On every miss. A miss happens when: the question has more than one intent; a pronoun could not be
resolved; no bank question passed the safety checks; the best match scored below the gate; or any internal error occurred.
It is **never** called on a cache hit.

**What the fallback team must provide**

- A callable that is **thread-safe**: the engine calls it from a small pool (up to 4 concurrent calls).
- A reply within `PSIM_FALLBACK_TIMEOUT_S` (default 8 s) per attempt. **Limit:** the engine cannot cancel a hung call. If four calls hang at the
  same time, every later miss waits for the full timeout times the attempts (about 16 s with the defaults) and then returns the neutral error line, until
  the hung calls return. Make the client enforce its own network timeout.

**What the engine does around the call** (the engine owns timeouts, retries and errors, not the content):

| Situation | Engine behaviour |
|---|---|
| Normal reply | Used as `reply_text`; `source = "llm_fallback"`; the reply is queued for educator review (section 4). |
| Exception, timeout, or empty/blank `reply_text` | Retries up to `PSIM_FALLBACK_RETRIES` more times (default 1). |
| All attempts fail | Returns the neutral configured line `PSIM_FALLBACK_ERROR_REPLY` (default "Sorry, could you say that again?"), still `source = "llm_fallback"`. **Not** queued for review (nothing was generated). |

The engine never writes a patient answer itself: replies come only from the bank (`pre_generated_answer`) or the fallback.

A stub that returns a fixed neutral line is provided for testing: `patient_sim.phase5_fallback.client.StubFallback`.

---

## 4. Final handoff: output and miss queue

### Output to the TTS layer

Model: `EngineOutput`. One per request.

```json
{
  "reply_text": "It has been going on for about two hours without letting up.",
  "source": "vector_db",
  "matched_entry_id": "qa_duration",
  "confidence": 0.9925,
  "updated_conversation": [
    { "role": "student", "text": "What brings you in today?" },
    { "role": "patient", "text": "I've had a sharp pain in my chest." },
    { "role": "student", "text": "How long has that been going on?" },
    { "role": "patient", "text": "It has been going on for about two hours without letting up." }
  ]
}
```

A fallback answer looks like this (illustrative text):

```json
{
  "reply_text": "Yes, it's more of a burning feeling when I breathe in.",
  "source": "llm_fallback",
  "matched_entry_id": null,
  "confidence": null,
  "updated_conversation": [ "...previous turns...",
    { "role": "student", "text": "Is it burning?" },
    { "role": "patient", "text": "Yes, it's more of a burning feeling when I breathe in." } ]
}
```

| Field | Meaning |
|---|---|
| `reply_text` | What the TTS layer should speak. |
| `source` | `"vector_db"` (pre-approved answer from the bank) or `"llm_fallback"` (generated, or the neutral error line). |
| `matched_entry_id` | The bank entry used; **`null` on fallback**. |
| `confidence` | Gate score of the match, 0 to 1 (raw cross-encoder score, not a calibrated probability); **`null` on fallback**. Cache hits always score at least the gate threshold (0.6). |
| `updated_conversation` | `previous_conversation` + the student turn + the patient turn. The student turn is the **original** `current_question`, not the resolved one. Send this back as `previous_conversation` next turn. |

The `null` values on fallback are the project's proposed defaults (CLAUDE.md §9); confirm them with the owner.

### Miss queue (for educator review)

Every successful fallback reply is queued asynchronously: a background thread appends one JSON line per miss to
`PSIM_MISS_LOG_PATH` (default `review_out/misses.jsonl`). Logging never blocks or fails a response, and drops rows
only if the queue (1000) overflows.

(illustrative content)

```json
{"ts":"2026-11-28T13:50:28+00:00","patient_id":"case_chest_pain_04","resolved_question":"Is the chest pain burning?","reply_text":"Yes, it's more of a burning feeling when I breathe in."}
```

**Nothing is ever promoted into the database automatically.** The intended loop is human-driven:

1. An educator reads `misses.jsonl`.
2. For answers they approve, they add an entry (or an `alt_questions` phrasing for an existing entry) to the patient's case file.
3. `scripts/ingest_cases.py` rebuilds the bank. The next student who asks gets the approved answer from the cache.

(The review tool for step 1 is not built. It is a separate piece of work.)

### Calling the engine from code

```python
from patient_sim.config import Settings
from patient_sim.contracts import MatchRequest
from patient_sim.engine import Engine
from patient_sim.phase6_output.miss_logger import JsonlMissLogger

settings = Settings()
engine = Engine.from_settings(MyFallbackClient(), JsonlMissLogger(settings.miss_log_path), settings)  # once, at process start

output = engine.answer(MatchRequest.model_validate(request_json))   # per question
send_to_tts(output.model_dump())
```

`MyFallbackClient` is the other team's implementation of `FallbackClient`. There is no HTTP service in this package; wrap
`Engine.answer` in whatever transport you use. Build the `Engine` **once** per process.

---

## 5. Running and configuring the engine

One-time setup, from `backend/vector-retrival` (Python 3.11 or 3.12, `uv` installed):

```
uv sync
uv run python scripts/fetch_models.py                 # downloads the gate model into models/ (about 315 MB)
uv run python scripts/ingest_cases.py --path .qdrant_data   # or point PSIM_QDRANT_URL at a server and omit --path
```

Try it end to end without writing any code:

```
# bash (note the single quotes around the JSON):
echo '{"session_id":"s1","patient_id":"case_chest_pain_04","current_question":"when did the chest pain start"}' | uv run python scripts/run_engine.py --path .qdrant_data

# any shell: put one request, or a JSON array of requests, in a file
uv run python scripts/run_engine.py --path .qdrant_data --in request.json
```

This prints one `EngineOutput` JSON line per request and appends misses to the miss queue. The dense and BM25 models download on first run into `models/fastembed/` (`PSIM_MODEL_CACHE_DIR`, git-ignored, about 65 MB),
and the gate model sits in `models/`. After that everything is local and works offline. On a new server, copy `models/` or run the fetch steps
once while online; do not point the cache at a temp directory.

### Settings (environment variables, prefix `PSIM_`)

| Variable | Default | Meaning |
|---|---|---|
| `PSIM_QDRANT_URL` | `http://localhost:6333` | Qdrant server |
| `PSIM_QDRANT_PATH` | empty | If set, use embedded storage at this directory instead (single process only) |
| `PSIM_MODEL_CACHE_DIR` | `<project>/models/fastembed` | Dense + BM25 model cache |
| `PSIM_CROSS_ENCODER_DIR` | `<project>/models/quora-distilroberta-base` | Gate model (ONNX + tokenizer) |
| `PSIM_GATE_THRESHOLD` | `0.6` | Minimum gate score for a cache hit. Higher = safer, fewer hits |
| `PSIM_MAX_SCORED` | `2` | Candidates sent to the gate model per question (latency lever) |
| `PSIM_FALLBACK_TIMEOUT_S` | `8.0` | Per attempt |
| `PSIM_FALLBACK_RETRIES` | `1` | Extra attempts after a failure |
| `PSIM_FALLBACK_HISTORY_TURNS` | `6` | `recent_history` length |
| `PSIM_FALLBACK_ERROR_REPLY` | "Sorry, could you say that again?" | Neutral line when the fallback is down |
| `PSIM_MISS_LOG_PATH` | `<project>/review_out/misses.jsonl` | Miss queue file |

### Startup and operations

- Models load and warm **once** in `Engine.from_settings`. Do not construct engines per request.
- **On shutdown call `JsonlMissLogger.flush()`.** Misses are written by a background thread; rows still queued are lost when the process exits.
- If the gate model is missing, startup logs `gate_model_missing`; if the collection is missing it logs `collection_missing`.
  In both cases the engine still runs but every question goes to the fallback.
- Every request logs a `match` event (structlog) with the outcome, per-phase timings in milliseconds, and the miss reason.
- Miss reasons (in logs and `MatchResult.route_reason`, not part of the output contract): `cache_hit`, `multi_intent`,
  `needs_clarification`, `no_safe_candidates`, `below_threshold`, `gate_unavailable`, `error`.

---

## 6. Behaviour, guarantees and known limits

**Guarantees (enforced in code and tests)**

- A cached answer is returned only if the question survives every safety check (negation, left/right, who the question is
  about, current vs past vs onset vs duration, symptom character, drug, condition, intent) **and** the gate model scores
  it at or above the threshold. Anything else is a miss.
- Any internal error degrades toward the fallback, never toward a possibly wrong cached answer.
- Ambiguous acronyms (PE, MS, RA, TB...) are never expanded. They are treated like any other word, so a question containing one
  can only match through the normal safety checks and the gate (in the test sets, none of them matched a wrong entry).
- Local code never generates a patient answer.

**Measured quality** (case bank of three patients, hand-written test sets; details in `scripts/match_review.py`,
`scripts/eval.py`)

- Wrong or false cache hits: **0** on all test sets (103 must-miss questions across the test sets: negations, wrong side, relatives, other drugs, acronyms, multi-intent).
- Questions that have an equivalent in the bank and were matched: 32 of 37 on the set the paraphrase rules were tuned on,
  14 of 23 on a later held-out set. Expect real students to land nearer the held-out figure until more phrasings are added.
- Latency (CPU dev machine, models warm): about 50 to 60 ms median, **about 125 to 150 ms p95 for Phases 1 to 4**, which is over the
  100 ms target. The target hardware is unknown; re-measure there (`uv run pytest tests/benchmarks -s`; the budget is set
  with `PSIM_P95_BUDGET_MS`). The Phase 5 LLM call comes on top of that.

**Known limits and open decisions**

- Hit rate is limited by the gate model, which scores some obvious paraphrases very low. The engine works around it with rewrite
  rules and extra phrasings; fine-tuning the model on in-domain pairs is the larger fix and is not done.
- Unknown wording is safe but misses: words outside `vocab.json` and phrasing not covered by `rewrites.py` fall through to
  the fallback. The miss queue shows what to add.
- `needs_clarification` (an unresolvable "it") is treated as a miss, not a canned "which one do you mean?". Confirm with the owner.
- The per-session memory is in-process. Several workers each keep their own and rebuild it from `previous_conversation`.
  Embedded Qdrant (`--path`) is for one process; use a server for several.
- The Qdrant **server** path was run against the official bare binary (v1.20.2, no Docker; see "Bare server" below):
  server test, ingest of all 6 patients, CLI queries, the full test suite and the eval, all green except the latency
  budget. Payload indexes are only active on a server (embedded storage ignores them).
- The gate score is not calibrated to a probability (the calibrator is the identity), so treat `confidence` as a ranking
  signal, not a percentage.
- Open decisions from CLAUDE.md §9 still to confirm: `null` for `matched_entry_id`/`confidence` on fallback (implemented),
  the neutral error line (implemented, wording is a placeholder), who owns the case-authoring format and the educator
  review tool, target hardware.

**Verifying a deployment**

```
uv run pytest -q                                 # unit + integration (benchmark may fail on slow hardware)
uv run python scripts/eval.py                    # precision must stay 1.000
uv run python scripts/match_review.py            # BAD HITS must be 0
uv run python scripts/review.py                  # scripted human-readable review of a sample patient
```

## Bare server (no Docker)

Download the release for your OS from github.com/qdrant/qdrant/releases (`qdrant-x86_64-unknown-linux-gnu.tar.gz` on Linux),
unpack, and run the single binary from a directory where it may write `./storage`:

```
QDRANT__SERVICE__HOST=127.0.0.1 ./qdrant            # REST 6333, gRPC 6334. Keep it on localhost or behind a firewall: no auth by default
export PSIM_QDRANT_URL=http://127.0.0.1:6333
uv run python scripts/ingest_cases.py
PSIM_TEST_QDRANT_URL=$PSIM_QDRANT_URL uv run pytest      # tests and eval then use the server instead of memory
```

For a long-running server, run the binary under systemd and set an API key (`QDRANT__SERVICE__API_KEY`); the engine
does not pass one yet (shortcut: add `api_key` to `QdrantClient` in `startup.py` when you enable it).
