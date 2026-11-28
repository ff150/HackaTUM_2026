# M1 – One real patient: the disclosure controller

*How the controller works, how to switch its parts, and what to measure at the Saturday 10:00 gating spike. M0 (connection, latency, cost, logs) is in [m0-plan.md](m0-plan.md); the case-file rules are in [cases/README.md](../cases/README.md).*

Goal: the patient only knows what the student has asked for. The voice model starts with the persona and each fact's **vague** answer; the full answer reaches it only after the student asks for it ("non-oversharing by construction", option B in [research.md](research.md)).

Pick **Controller (M1)** in the mode menu, or set `DISCLOSURE_MODE=controller` (the default). **Baseline (M0)** keeps the whole case in the prompt, so the two can be compared on the same build.

## One turn

1. The session starts with `create_response: false`: voice activity detection still ends the student's turn, but the model does not answer by itself.
2. The student's audio is committed and transcribed (`conversation.item.input_audio_transcription.completed`).
3. The controller ([backend/app/controller.py](../backend/app/controller.py)) matches the question against the case file and unlocks facts: triggers, topic words, follow-ups that continue a topic, exclusions, an empathy gate. Rules: [cases/README.md](../cases/README.md#how-the-controller-unlocks-a-fact-m1). Unlocked facts stay unlocked.
4. For each newly unlocked fact it adds a private **system note** to the conversation ("You may now share this about smoking: '...'. Use it only if the doctor's latest question is about smoking"), then sends `response.create` tagged `metadata.source = "controller"`. The conditional wording means a wrong unlock is usually not spoken.
5. Every decision is logged as a `controller` record: question, facts unlocked and why, facts held back for lack of empathy, `stt_ms` (speech stopped → transcript) and `decision_ms`.

Turn-taking rules in the controller:

- It waits while the student is still talking: "Do you smoke ... *(pause)* ... and how many?" is read as one question.
- **Noise gets no answer.** In a noisy room, voice activity fires on other people's voices and on sounds, and transcription turns them into "Thank you.", "Okay.", "The" or nothing. A turn made only of such words (`NOISE_WORDS` / `NOISE_PHRASES` in `backend/app/controller.py`; "yes", "no", "hello", "sorry" are real answers and not on the lists) is deleted from the conversation (`conversation.item.delete`), so the model doesn't answer it later either. The transcript shows it dimmed, marked "ignored as noise".
- **A patient cut off by noise finishes his sentence.** Voice activity stops the reply (`conversation.item.truncated`, or `response.done` with status `cancelled`), and the model keeps only what was heard, often just "Hello there.". Without help he would start over and greet again, which caused the greeting loop seen on 2026-11-28. So after a noise-only turn that cut him off, the controller adds a private note ("A noise cut you off ... finish what you were saying") and asks for a reply, at most once in a row.
- A failed transcription, or one that hasn't arrived 2.5 s after the turn ended, still gets an answer, so the patient never ignores the student; he answers from the audio with what he already knows.
- If the previous reply hasn't reported `response.done` yet (the server cancels it on barge-in), the new reply is held until it has, instead of racing with `response.cancel`.
- The browser watchdog skips noise turns too: `/api/config` serves the two lists, and `frontend/src/noise.ts` applies the same rule.
- If someone else started a reply first (the browser watchdog), the controller doesn't answer the same turn again, but still unlocks what was asked (notes only), including from a transcript that arrives late, so later turns know it.
- Its own replies are recognised by `metadata.source`; a rejected `response.create` (an `error` event) is not counted as pending.

## Switches (backend/.env)

| Setting | Values | Default | Why |
| --- | --- | --- | --- |
| `CONTROLLER_TRANSPORT` | `sideband` / `relay` | `sideband` | **sideband:** the server attaches to the call over WebSocket (`wss://api.openai.com/v1/realtime?call_id=...`) and talks to OpenAI itself; no browser → server → browser hop per turn. **relay:** the browser forwards the events to `/api/session/{id}/events` (one request at a time, queued events batched, 2.5 s timeout) and sends back what the controller returns; one extra hop. In both, facts still locked never leave the server; an unlocked fact's note probably reaches the browser either way (OpenAI echoes conversation items on the data channel), which is fine because the patient is about to say it. |
| `UNLOCK_DELIVERY` | `item` / `instructions` | `item` | **item:** a system note per unlocked fact; the instructions never change, so the prompt cache stays warm. **instructions:** re-send the whole instructions with every `response.create`. Each change of instructions re-bills the conversation as uncached audio (about 30× the cached price), so use it only to compare. |
| `WATCHDOG_MS` | ms | 3000 | If a transcribed question still has no reply this long after the student stopped talking, the browser asks for one itself (`metadata.source = "watchdog"`). That reply knows every fact unlocked so far except the current turn's (with `UNLOCK_DELIVERY=instructions`, none of them). Each case is logged as `watchdog` and counted on screen. |
| `ALLOWED_MODES` | `prompt,controller` | both | Set `controller` only for the demo and real practice: baseline mode sends the whole case to the browser. |

## Why a sideband, and its risks

The design docs first planned a browser relay. The sideband saves a hop per turn and keeps working if the browser tab is slow, but two things are **not confirmed by OpenAI's docs** (checked Nov 28): that the sideband receives events caused by the browser's audio, and that it may send `response.create` (the guide only shows `session.update`). If either fails:

- the patient keeps talking anyway (watchdog), but without new unlocks, and the on-screen counter shows the missed turns;
- the backend logs `sideband` records: `connected`, `not_ready` (first connect refused with a retryable status, retried), `dropped`, `closed`, `call_ended`, `rejected` (with the HTTP status), `gave_up`, `crashed`.

Fix: set `CONTROLLER_TRANSPORT=relay` and restart the backend. Nothing else changes.

How the sideband copes with a bad connection:

- A tick twice a second lets a lost transcript time out (see above).
- Notes that fail to send are kept and sent first on the next connection, together with any reply that was being held; the controller's state is reset because events may have been missed.
- Reconnects back off (0.5, 1, 2, 4 s); a connection that stayed up 10 s resets the budget, and there are at most 12 connections per session. When the call ends, the reconnect gets 404 and the task stops (`call_ended`).

Two more things to watch in the first sessions:

- **Context length.** Notes are ordinary conversation items. If a long interview outgrows the model's context and the server drops old items, early notes go with them and the patient falls back to vague answers on those topics. Check the model's context window at the spike; if needed, re-send one combined "already shared" note every N turns.
- **Note placement.** The note is the last item before the reply, so the model might answer the note rather than the question. If that happens, insert it before the student's item instead (`previous_item_id` from `input_audio_buffer.committed`).

**Deploy note:** the controller's state (unlocked facts, the sideband connection) lives in the backend process's memory. Run **one** uvicorn worker (the default; no `--workers N`), or relay requests may reach a process that doesn't know the session. Restarting the backend ends the controller for running sessions; the watchdog keeps them talking with vague answers.

## Gating spike (Sat 10:00–10:30)

Run the same script in both modes from the venue, with a headset:

1. **Baseline (M0)**, then **Controller (M1)**, each with `eval/questions.json` → `smoke_test`, read aloud.
2. `python -m app.report --last 2` (in `backend/`) prints both modes side by side. What it reads from the logs (`logs/<session>.jsonl`):
   - `turn.latency_ms` (at the ear) → p50 / p95 per mode. The difference is what the controller costs.
   - `controller.stt_ms`: how long the transcript takes after the student stops. This, not the controller (`decision_ms` ≈ 0), is the controller's real price, because it cannot unlock anything before the words are known.
   - Any `watchdog` or `sideband` records with `dropped` / `rejected` → switch to relay and repeat.
3. Decision rule from the work plan: controller adds ≤ 400 ms at p50 → keep option B. Otherwise try a faster transcription model first (`TRANSCRIBE_MODELS`, the first one accepted is used), then consider option C (tool-gated recall, not built).

## Tests

`backend/tests/test_controller.py` runs every script in [eval/questions.json](../eval/questions.json) (83 questions in 9 scripts, including every wrong or missed unlock an independent review found) and checks that each question unlocks exactly the listed facts, plus the turn-taking rules above. `backend/tests/test_sideband.py` runs a fake OpenAI WebSocket server: event in → note + `response.create` out → log written, a first connect that isn't ready, a server that keeps closing, notes kept across a broken send. `frontend/src/controllerClient.test.ts` covers the relay and the watchdog.

None of this has been run against the live API yet. The first real session should check, in **Session details → Event types received**, that the event names match the code, and whether `response.created` echoes `metadata` (if not, the controller falls back to counting its own requests).

## Not in M1

Emotion state, the revealed-facts ledger with invented details, embedding fallback for triggers, the second persona's mentor check (M2, see [work-plan.md](work-plan.md)).
