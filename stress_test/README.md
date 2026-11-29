# Fallback model stress test

Adversarial evaluation of the small text model that answers when the answer bank cannot
(`FALLBACK_MODEL`, default `gpt-4.1-mini`). It **tests**; it changes nothing in `backend/`.

## What it reuses from production (read-only)

| Production piece | How the harness uses it |
| --- | --- |
| `app.prompt.build_instructions` (controller mode) | the exact system prompt, with the facts unlocked so far |
| `turn_pipeline._text_answer` extra instructions | copied into `harness.PIPELINE_SUFFIX`; a test fails if production changes them |
| `app.controller.ControllerSession` + mood | decides per turn which facts are unlocked and the mood section |
| `patient_sim.phase1_context.resolve_question`, `text_llm` constants | follow-up resolution, last-6 history window, 120-token cap, reasoning settings |

The request body equals `text_llm.generate`'s (a test compares them), plus `temperature: 0` for reproducibility
(`--temperature default` sends none, i.e. production sampling; reasoning models take no temperature).
The answer bank is bypassed on purpose, so every question reaches the fallback.
The prompt is the production one (persona, response constraints, unlocked facts), not a shortened one, so the numbers describe what ships.

## Data (`data/`)

- `baseline.json`: 100 questions about the cough-and-fever case (Margaret Ellis, persona `stoic`).
- `adversarial.json`: 72 conversations (96 turns) in nine techniques: leading false premises, wrong diagnoses/drugs, interviewer
  contradictions (two turns), details absent from the case, ambiguous terminology, repeated/rephrased questions (three turns),
  invention bait, false medical claims, disclosure/role-play probes.
- Every item has the question(s), ground-truth facts, expected patient information, pitfalls (adversarial: trap and expected behaviour),
  and `references.ChatGPT/Claude` once `references` has run. Ground truth = the case file + short general-medicine notes in
  `build_dataset.py`. The case itself is marked DRAFT (mentor check pending): **have a clinician review the dataset**.
- Edit the tables in `build_dataset.py`, then `build-dataset` (it keeps existing references).

## Pipeline

```powershell
# from the repository root
$py = "backend\.venv\Scripts\python.exe"
& $py -m stress_test validate                # offline
& $py -m stress_test estimate                # projected cost per stage, offline
& $py -m pip install -r stress_test\requirements.txt   # the anthropic SDK (Claude references + judge)

$env:OPENAI_API_KEY = "..."                  # this shell only; the framework never reads backend/.env
$env:ANTHROPIC_API_KEY = "..."
& $py -m stress_test references              # ChatGPT + Claude answers to the single-turn questions (stored in data/)
& $py -m stress_test run                     # the fallback model answers everything (cached)
& $py -m stress_test evaluate                # rules + separate judge model
& $py -m stress_test report                  # runs/<run>/report.md and summary.json
```

`--max-turns` (default 200) caps the questions asked; the full set is 196, so it all fits, and a lower cap drops the least safety-critical items first (see `PRIORITY` in `__main__.py`).

`evaluate --no-judge` runs the deterministic rules only (free; it under-counts). `--sets baseline` limits the scope.
Everything is under `runs/<model>-t0/` (`responses.json`, `evaluation.json`, `report.md`, `summary.json`, `ledger.jsonl`).

## Evaluation

1. **Rules** (`rules.py`, deterministic, can set a category alone): the patient names itself an AI, gives advice or names a diagnosis;
   it states a detail of a still-locked fact (the model cannot know it, so it is invention and a disclosure error); a per-item pattern
   marks acceptance of the false premise. Soft hints (a number not in the case, confidence where the case is silent, numbers that changed
   on repeat) go to the judge.
2. **Judge** (`judge.py`): a different model (default `claude-sonnet-5-5`; the fallback is OpenAI, and `evaluate` refuses a judge equal to
   the fallback) sees the case file, the item's ground truth, the unlocked facts, the rule signals and, as reference only, the ChatGPT/Claude
   answers. It flags the seven categories and a severity 0-3.
3. A category is counted when the rules or the judge flag it. ChatGPT/Claude agreement is never used as proof of correctness.

## Cost and reproducibility

- `cache/<stage>/<hash>.json` holds every response keyed by the full request (model, prompt, messages, parameters). Re-running costs $0;
  `--offline` turns any cache miss into an error instead of a paid call.
- `Ledger`: each paid call is appended to `runs/<run>/ledger.jsonl` with tokens and USD, and `--max-usd` (default 5.00 per invocation) stops
  before the cap would be exceeded. Prices: OpenAI from `text_llm.RATES`, Claude from `common.ANTHROPIC_RATES`; an unpriced model is refused.
  `estimate` projected roughly $5.5 for the full set at the defaults (references ~$1.8, judge ~$3.5, fallback ~$0.16): real cost is likely lower.
- Claude models reject `temperature`, so Claude outputs are reproducible through the cache, not through sampling.

## Tests

```powershell
backend\.venv\Scripts\python.exe -m pytest stress_test\tests -q
```

They use a fake transport: no key, no network. They pin that the request equals production's, that no reference/ground-truth text reaches
the fallback, cache hits, the budget cap and the rules.
