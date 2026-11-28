# Feedback screen

After "End", the student names up to three diagnoses (most likely first), then sees a score out of 100, what went well, what they missed, the full answer key and how they communicated. An optional AI coach adds a rubric with quotes in a separate panel. Built Sat Nov 28; tested offline (`backend/tests/test_feedback.py`), *needs a live test*.

It only reads the session log, so it works the same for live sessions, bot runs and any future voice stack.

## Flow

1. **End** → the browser shows the diagnosis form (3 boxes; "Skip the diagnosis" allowed).
2. `POST /api/session/{id}/feedback` with `{"diagnosis": ["stable angina", "GERD"]}` → rule-based report, instant, free. Logged as a `feedback` record.
3. If the coach is on: `POST /api/session/{id}/feedback/llm` with the same body → AI coach panel a few seconds later. Logged as `feedback_llm`; asking again with the same guesses returns the cached result (no second charge).

## Score (100)

| Part | Points | How (all rules, `backend/app/feedback.py`) |
| --- | --- | --- |
| History | 40 | Facts the student asked for ÷ all facts; red flags weigh double. Facts the persona volunteers don't count. Found = unlocked by the controller (its log says which question unlocked what), or told by an approved bank answer (turn pipeline with `ANSWER_ENGINE=1`: logged as `controller_bank`; a vague bank line for a fact the case already allows is skipped, so the score always matches what she said). Prompt-mode sessions replay the controller's rules over the questions instead. |
| Diagnosis | 40 | Ranked top 3: 1st place = full, 2nd = 2/3, 3rd = 1/3; a *close* answer gets half of that; the best placement counts. Matched against the case's `diagnosis_accepts` / `diagnosis_close` / `diagnosis_not` lists. |
| Communication | 20 | Open questions 6 (40% open of open + closed = full), one question at a time 4, lay language 4 (−1 per medical term used), empathy 3 (any empathic phrase), summary / closing 3 ("summarise", "anything else?"). |

Examples for case 1: "angina" first = 40; "GERD, angina" = 27; "heart attack" first = 20 (close); "unstable angina" = close (the `not` word).

## What the screen shows

- Score with three bars
- What went well (up to 3, picked from: all red flags found, first diagnosis right, complete sections, empathy, open questions, summary, lay language)
- Diagnosis: the right answer, each guess with *correct / close / not it* and its points
- Try next time: missed red flags first, then other missed facts with the case's `good_question`, then communication tips
- History coverage per section, then the **answer key**: for every fact the truth, what the patient would have said (persona variant), the vague answer, the student's question that unlocked it or the question to try; symptoms he did *not* have
- Communication: each rule's points, detail and quoted examples; number of questions and the student's share of words
- AI coach (if on): 2–3 sentence summary, six rubric items rated 0–2 with a verbatim quote and a tip, its view on each diagnosis. Labelled as a second opinion; it never changes the score
- Transcript with the facts each question unlocked

## AI coach

- `backend/app/feedback_llm.py`, OpenAI Responses API with a strict JSON schema; model `FEEDBACK_MODEL` (default `gpt-5-mini`).
- Rubric: opening, empathy, ideas / concerns / expectations, signposting, summary, structure and language.
- Switch off: `FEEDBACK_LLM=0` in `backend/.env` (the panel disappears; the score is unchanged).
- On a server with `ACCESS_CODE` it needs the same code as starting a session (it spends the key).
- Cost: one short text call per interview, roughly a cent or less with a mini model (check the real usage once).

## Case file fields

```json
"diagnosis": "New-onset exertional angina (suspected stable angina)",
"diagnosis_accepts": ["angina", "stable angina", "exertional angina"],
"diagnosis_close": ["coronary artery disease", "heart attack", "unstable angina"],
"diagnosis_not": ["unstable", "prinzmetal"]
```

Same phrase syntax as triggers (`word*` = any ending, plurals match). The `diagnosis` text itself always counts as correct. All three cases have lists (mentor check pending).

## Open points

- Mentors' checklist: if they give us one, map its items onto the case `category` fields.
- Jargon list is a short starter list in `feedback.py`; replace with CHV later.
- Pertinent negatives (asking about sweating, breathlessness) are not scored yet.
- Check the open-question classifier on real transcripts (H2), and whether students find the weights fair.
