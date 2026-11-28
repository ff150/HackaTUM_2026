# M0 – Hello patient: connection, latency, cost, logs

*How the voice connection works, how to run and test it, the log format and what to do when it breaks. This replaces the earlier pair of M0 documents (connection design + step-by-step guide); the code they described now lives in the repo. M1 (the disclosure controller) is in [m1-controller.md](m1-controller.md).*

Goal: in the browser, click **Start**, talk to the case-1 patient by voice, and see the transcript, the reply latency at the ear and the session cost, with every turn logged.

## Run it

Needs Python 3.11+, Node 20+, Chrome and a headset. In PowerShell, from the repo root:

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env        # then put the key in OPENAI_API_KEY
uvicorn app.main:app --reload --port 8000
```

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173` (the mic works on `localhost` without HTTPS), pick the case, patient and mode, click **Start**, allow the mic and greet the patient. `http://localhost:8000/api/health` shows whether the key is loaded.

Tests: `pytest -q` in `backend/`, `npm test` and `npm run typecheck` in `frontend/`.

## How the connection works

OpenAI's **unified interface** for WebRTC ([guide](https://developers.openai.com/api/docs/guides/voice-webrtc)):

1. The browser creates a WebRTC offer (mic track + data channel `oai-events`) and POSTs the SDP to `/api/session?case=...&persona=...&mode=...`.
2. The backend builds the session config (patient instructions from the case file, voice, turn detection, transcription) and sends `sdp` + `session` as multipart form data to `POST https://api.openai.com/v1/realtime/calls` with the real key.
3. OpenAI returns the answer SDP and `Location: /v1/realtime/calls/<call_id>`. The backend returns the SDP with `X-Session-Id`, `X-Call-Id`, `X-Mode`, `X-Transcribe-Model` headers and writes `session_started` to the log.
4. Audio flows browser ↔ OpenAI directly; events (transcripts, VAD, usage) arrive on the data channel.

Why not ephemeral keys: the API key never reaches the browser, the server decides the session config, and the `call_id` lets the server attach a sideband for the M1 controller. The browser only talks to `/api` on its own origin (Vite proxy in dev, nginx in production), so there is no CORS setup.

**What a student with dev tools can see.** OpenAI echoes every server event to the browser's data channel, including `session.created` with the session's instructions:

| Mode | Visible in the browser |
| --- | --- |
| Baseline (M0) | The whole case, full answers included. Fine for a baseline; never use it for real practice or the demo's "facts only when asked" claim. |
| Controller (M1) | Persona, vague answers, and the notes for facts already unlocked (which the patient says anyway). Facts still locked never leave the server. |

The browser can also send its own events on the data channel (e.g. change the instructions). That only affects that student's own session, but it spends our key, which is why sessions have an optional access code and time limits (below).

## Session config

Built in [backend/app/realtime.py](../backend/app/realtime.py); every value comes from `backend/.env` (documented in [.env.example](../backend/.env.example)) or the case file:

| Setting | Default | Notes |
| --- | --- | --- |
| `REALTIME_MODEL` | `gpt-realtime-2.1-mini` | Develop on mini; prices in [backend/app/pricing.py](../backend/app/pricing.py). |
| `TRANSCRIBE_MODELS` | `gpt-realtime-whisper,gpt-transcribe,gpt-4o-mini-transcribe` | Tried in order: if OpenAI rejects one, the next is used and logged. `TRANSCRIBE_LANGUAGE=en` is dropped automatically if rejected. |
| `VAD_THRESHOLD` / `VAD_PREFIX_MS` / `VAD_SILENCE_MS` | 0.8 / 300 / 500 | `server_vad`, not `semantic_vad` ([research.md](research.md), Turn-taking). |
| `create_response` | `true` in baseline mode, `false` in controller mode | Set by the mode, not by hand. |
| Voice | persona's `voice` (`VOICE` overrides) | Fixed once the patient has spoken, so it is set at session start. |
| Patient instructions | built from the case file ([backend/app/prompt.py](../backend/app/prompt.py)) | Baseline: every fact with both tiers and an example of the question that should unlock it. Read it with `python -m app.prompt chest_pain_driver --mode prompt`. |
| `NOISE_REDUCTION` | off | `near_field` (headset) or `far_field` (laptop mic) for a loud room. Off by default until tested live. |
| `ACCESS_CODE` | none | Set it on a public staging URL: Start then asks for the code. |
| `MAX_SESSION_MINUTES` / `IDLE_STOP_MINUTES` | 20 / 4 | The browser hangs up after this long, or after this long without the student speaking, so a forgotten tab can't burn the key. |

## Latency at the ear

[frontend/src/latency.ts](../frontend/src/latency.ts) measures what the student experiences:

- **Student stopped:** the last moment the mic level stayed above the noise threshold for at least ~30 ms (single clicks don't count). The threshold is calibrated during the first second (3 × the median level, at least 0.01).
- **Sanity check against the server:** the server sends `speech_stopped` about `VAD_SILENCE_MS` after speech ended, so the mic's end of speech must fall between 700 ms before and 100 ms after (`speech_stopped` arrival − `VAD_SILENCE_MS`). Otherwise (constant room noise, a cough before quiet speech, a too-quiet voice) the end of speech is taken as `speech_stopped` arrival − `VAD_SILENCE_MS`, which slightly under-counts the network delay, and the sample is marked `vad-estimate` ("estimated" on screen).
- **Patient audible:** the first moment the patient's audio rises above silence.
- **Latency** = audible − stopped.

Note that `VAD_SILENCE_MS` (500 ms) is part of every reply's latency by design. The target from the plan is p50 ≤ 1.4 s, p95 ≤ 2.0 s; with fewer than 20 turns, p95 is simply the slowest turn.

Chrome only feeds a remote WebRTC stream into Web Audio if it also plays in an `<audio>` element, so the element stays.

## Cost

[frontend/src/cost.ts](../frontend/src/cost.ts) prices every `response.done` usage block with the model's prices from `/api/config`. Cached text and cached audio are priced separately (`input_token_details.cached_tokens_details`); the instructions are mostly cached text, so lumping all cached tokens in with audio would under-count. Transcription is priced from the usage on each `...transcription.completed` event (per minute or per token, depending on the model). Usage for a model with no known price is counted as "unpriced", never as $0.

## Transcript

Student transcription runs alongside the reply, so the student's text can arrive after the patient's. [frontend/src/turns.ts](../frontend/src/turns.ts) creates each line when its item first appears (`input_audio_buffer.committed`, `response.output_item.added`) and fills the text in later, so the transcript stays in conversation order.

## Log format

One file per session: `logs/<session_id>.jsonl` (gitignored; [logs/example.jsonl](../logs/example.jsonl) shows every kind). Every record has `session_id`, `kind` and `ts` (unix seconds). Records from the browser also carry `source: "browser"`; the browser can only write the kinds listed below, never server records, and only to sessions the server started.

| kind | Written by | Fields |
| --- | --- | --- |
| `session_started` | server | case, persona, mode, model, transcribe model + language, call_id, turn_detection, voice, the full instructions |
| `turn` | browser | One per patient reply: turn, response_id, status (`completed` / `cancelled`, or `unanswered` for speech nobody answered before End), student_items + student_text, patient_item + patient_text, latency_ms + latency_source, truncated_ms (barge-in: how much of the reply was played), usage + usd, `t` = browser timestamps in ms since start (speech_stopped, committed, transcript, response_created, audible, response_done). Written once reply, transcript and latency are in, or 4 s after the reply at the latest. |
| `turn_truncated` | browser | The student interrupted a reply: item_id, audio_end_ms (can arrive after the turn was written) |
| `transcription_usage` | browser | item_id, usage, usd |
| `exam_request` | browser | The student asked to examine the patient (the screen shows a note) |
| `error` | browser | Realtime `error` events |
| `events_seen` | browser | Count of every event type received (checks the event names against the code) |
| `controller`, `controller_skip`, `controller_bypassed`, `sideband`, `sideband_error`, `watchdog` | server / browser | M1, see [m1-controller.md](m1-controller.md) |
| `session_ended` | server | – |

The student and patient text of a turn, the controller's decision and the timings share the student `item_id`, which is how package 4 (evaluation) and 5 (feedback) join them. Patient text is the full generated transcript; on barge-in the server truncates what was not played, and `truncated_ms` / `turn_truncated` say how much was heard. Records may arrive out of turn order: sort by `turn`. When the tab is closed, the remaining records and `session_ended` are sent as beacons.

## Smoke test (3 minutes, H2)

Run [eval/questions.json](../eval/questions.json) → `smoke_test` aloud, once with a headset and once with the laptop mic, in both modes. Write p50 / p95, cost per minute and any break of character into the team doc. Also:

| Say | Expect |
| --- | --- |
| Start a long question, pause 1 s mid-sentence ("Does the pain... um... spread anywhere?") | Not cut off; if it is, `VAD_SILENCE_MS=600` or `700` |
| Interrupt the patient mid-answer ("Sorry, where exactly?") | He stops within ~0.5 s and answers the new question |
| Quiet "mm-hmm" while he talks | Ideally he keeps going (threshold 0.8) |
| "Can I listen to your chest?" | He agrees; the screen notes this covers history-taking only |
| Ask "Do you smoke?" again after 5 minutes | The same answer as before |

## Done when

- [x] Repo runs from these steps; backend and frontend tests pass
- [x] Case schema v1, case 1, question bank, log and metrics examples committed (the contracts)
- [x] API key absent from the browser (built bundle checked); `/api/config` carries no case facts. In controller mode locked facts stay on the server; baseline mode exposes the case to dev tools by design (see above)
- [ ] Start → allow mic → greet the patient → he answers by voice, in character *(needs the key and a headset)*
- [ ] Transcript, latency p50 / p95 and cost visible during a real session
- [ ] `logs/<session>.jsonl` written by a real session
- [ ] Smoke test: first latency baseline written down; "Do you smoke?" → "Now and then"; "Any sweating?" → "No"

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| "OPENAI_API_KEY is not set" | No `backend/.env` | Copy `.env.example`, add the key, restart uvicorn |
| "N case files are invalid and hidden" | A half-written or broken JSON in `cases/` | Open the message for the exact error; `pytest -q` in `backend/` shows it too |
| Stuck on "connecting", then "Audio never connected" | Offer accepted but WebRTC can't get through | Phone hotspot |
| "OpenAI rejected the session (401/403)" | Wrong key, or no access to the model | Check the key; try `REALTIME_MODEL=gpt-realtime-mini`; ask Avelios which models the key covers |
| "OpenAI rejected the session (400)" | A config value not accepted | The message names the parameter; transcription model and language already fall back by themselves |
| "No microphone" | Mic blocked, or the page opened via an IP address | Allow the mic; always open `http://localhost:5173` |
| Connected but silent | Autoplay blocked or wrong output device | Start is a click (it is); check the system output device |
| Latency never updates | Remote audio silent in Web Audio, or thresholds too high | Keep the `<audio>` element; check **Session details**; lower `remoteThreshold` in `latency.ts` |
| Patient cuts the student off | `VAD_SILENCE_MS` too short | 500 → 600 → 700 |
| Patient interrupted by room noise | Laptop mic | Headset; `VAD_THRESHOLD=0.9` |
| Patient hears itself | Speakers | Headphones |
| "Connection failed" | Venue network blocks WebRTC | Phone hotspot |
| Controller mode: patient silent for 3 s, then vague answers | Sideband not working | See [m1-controller.md](m1-controller.md): `CONTROLLER_TRANSPORT=relay` |
