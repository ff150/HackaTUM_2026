# M0 – Hello patient: connection design and M1 sideband proposal

*Companion to the step-by-step build guide ([m0-hello-patient.md](m0-hello-patient.md)): why the unified interface, a ready-made patient prompt, and the proposed M1 controller on a sideband connection.*

Goal: in the browser, click **Start**, talk to a hard-coded case-1 patient by voice, and see the transcript, the reply latency at the ear and the session cost. Target: tonight, ~75 minutes of work for the two developers, with the high-schoolers on the case and the prompt in parallel.

Nothing in M0 is thrown away: M1 adds the disclosure controller on the server without changing the browser connection.

## How the connection works

We use OpenAI's **unified interface** for WebRTC ([guide](https://developers.openai.com/api/docs/guides/voice-webrtc)):

1. The browser creates a WebRTC offer (microphone track + data channel `oai-events`) and POSTs the SDP to our backend `/api/session`.
2. The backend sends `sdp` + `session` (our config, including the patient instructions) as multipart form data to `POST https://api.openai.com/v1/realtime/calls`, using the real API key.
3. OpenAI returns the SDP answer and a `Location: /v1/realtime/calls/<call_id>` header. The backend returns the answer to the browser and keeps the `call_id`.
4. Audio flows browser ↔ OpenAI directly. Events (transcripts, usage) arrive on the data channel.

Why this and not ephemeral keys: the session config, and later the case file, never reach the browser, and the `call_id` lets the server attach a **sideband WebSocket** (`wss://api.openai.com/v1/realtime?call_id=<id>`) to the same session ([server-side controls](https://developers.openai.com/api/docs/guides/voice-server-controls)). M1 uses that sideband for the disclosure controller (see the end of this page).

## Session config (M0)

```json
{
  "type": "realtime",
  "model": "gpt-realtime-2.1-mini",
  "instructions": "<contents of cases/prompts/case1_m0.txt>",
  "audio": {
    "input": {
      "transcription": { "model": "gpt-realtime-whisper", "language": "en" },
      "turn_detection": {
        "type": "server_vad",
        "threshold": 0.8,
        "prefix_padding_ms": 300,
        "silence_duration_ms": 500,
        "create_response": true,
        "interrupt_response": true
      }
    },
    "output": { "voice": "cedar" }
  }
}
```

- If the API rejects the transcription model name, try `gpt-4o-mini-transcribe`; the error message says which models are allowed.
- `voice` is fixed once the patient has spoken, so it belongs in this config, not in a later update. `marin` / `cedar` are OpenAI's recommended voices.
- M0 keeps `create_response: true` (the model answers by itself). M1 switches it to `false`.

## Repo layout

```
backend/
  app/main.py        FastAPI: POST /api/session, POST /api/log, GET /api/health
  app/realtime.py    builds the session config, calls /v1/realtime/calls, returns SDP + call_id
  app/prompt.py      M0: reads cases/prompts/case1_m0.txt (M1: builds instructions from the case file)
  requirements.txt   fastapi, uvicorn, httpx, python-dotenv (M1: websockets)
  .env.example       OPENAI_API_KEY=, REALTIME_MODEL=gpt-realtime-2.1-mini, VOICE=cedar
frontend/
  src/App.tsx        Start / Stop, transcript, latency and cost panels
  src/realtime.ts    RTCPeerConnection, data channel, event dispatch
  src/latency.ts     local mic VAD + remote audio onset → latency samples
  src/cost.ts        response.done usage → dollars
  vite.config.ts     proxy /api → http://localhost:8000
cases/
  case1_chest.json   case-file contract example (tiers, triggers, negatives, persona)
  prompts/case1_m0.txt  hard-coded M0 patient prompt (below)
logs/                gitignored; one JSONL file per session
```

Run locally: `uvicorn app.main:app --reload --port 8000` in `backend/`, `npm run dev` in `frontend/`. The microphone works on `localhost` without HTTPS. Use headphones from the start, or the patient hears itself.

## Backend (T2, ~30–40 min)

- `POST /api/session`: read the SDP from the body (`Content-Type: application/sdp`), build the multipart form with `httpx` (`sdp` and `session` fields), POST to OpenAI with `Authorization: Bearer $OPENAI_API_KEY`. Return the answer SDP with status and `Content-Type: application/sdp`; return our own `session_id` and the `call_id` in a header (e.g. `X-Session-Id`, `X-Call-Id`). Write a `session_started` line to `logs/<session_id>.jsonl`.
- `POST /api/log`: append the browser's JSON records (turns, latency samples, usage) to the session's JSONL file.
- The key lives only in `backend/.env`; `.env` is in `.gitignore`.

## Frontend (T1, ~45–60 min)

- **Connect:** `getUserMedia({audio: true})` from the Start click → `RTCPeerConnection` → add mic track → `createDataChannel("oai-events")` → offer → POST to `/api/session` → set the answer. Remote audio: `pc.ontrack` → `<audio autoplay>`.
- **Events to handle** (data channel): `input_audio_buffer.speech_started` / `speech_stopped`, `conversation.item.input_audio_transcription.completed` (student text), the response audio transcript `done` event (patient text), `response.done` (usage), `error`. Log every event type you receive once, to confirm the exact names for this model.
- **Latency at the ear** (`latency.ts`): two `AnalyserNode`s. Mic: track the last time the student's level was above the noise floor (calibrate the floor for 1 s at start). Remote stream: detect the first moment the patient's audio rises above silence. Latency of a turn = patient onset − student's last voiced moment. Chrome only feeds a remote WebRTC stream into Web Audio if it is also attached to an audio element, so keep the `<audio>` element.
- **Cost** (`cost.ts`): sum `response.done` usage (audio / text, input / cached / output tokens) × the mini prices ($10 / $0.30 / $20 per 1M audio; $0.60 / $0.06 / $2.40 per 1M text) + transcription minutes. Show $ per session.
- **Panels:** transcript (both sides), latency per turn + p50 / p95, cost. No styling work.
- **Logging:** every finished turn and latency sample goes to `/api/log`.

## Case and prompt (H1 + H2, in parallel)

- **H1:** draft `cases/case1_chest.json` in the contract format (vague / full answers, triggers, negatives, concerns, persona). The prompt below is the M0 shortcut; the JSON is what M1 needs.
- **H2:** write 10 test questions from the slides, including 3 follow-ups ("How many a day?", "Does it spread anywhere?") and 2 leading ones ("Any sweating?"), for the smoke test.

### M0 patient prompt (`cases/prompts/case1_m0.txt`)

```text
You are Mike Turner, 58, a city bus driver, at your GP's practice. The person talking to you is a doctor. Stay in character the whole time and speak English only.

Why you came: your wife made you come. Your chest has felt tight since Tuesday.

How you talk: dry humour, you downplay everything. Short answers, one or two sentences, sometimes a few words. Everyday words only. You don't know medical terms; if the doctor uses one, ask what it means. Never use lists. Small hesitations are fine ("uh", "well").

What you know. Only say a fact when the doctor asks about that topic. Give the first answer first; give the full answer only if they ask for more detail.
- Chest: first "a bit tight". Full: like a band round your chest, mostly on the stairs at the depot; it goes away if you stand still for a few minutes.
- Spreading: only if asked whether it goes anywhere: "Sometimes into my left arm. I blame the steering wheel."
- Started: Tuesday. "Maybe Monday, if I'm honest."
- Smoking: first "Now and then." If asked how much or how long: "Twenty a day. Thirty years. I'm very good at it."
- Medication: first "Nothing special." If asked about tablets or blood pressure: "Blood-pressure tablets. I forget them half the time."
- Alcohol: a couple of pints at the weekend.
- Allergies: none.
- Family: only if asked about family, or if the doctor asks what worries you: your dad died of a heart attack at 61. That is what you are really worried about, but you don't bring it up yourself.
- You do NOT have: sweating, feeling sick, breathlessness at rest, fever, cough, pain right now. If asked about these, say no. If asked about anything not listed here, say no or that you're not sure. Never invent symptoms, numbers or medicines.

Never say you are an AI or a simulation, never give medical advice, never name a diagnosis. If the doctor wants to examine you, agree.
```

## Done when

- [ ] Clone + README steps → runs on two laptops
- [ ] Start → allow mic → greet the patient → he answers by voice, in character
- [ ] Transcript panel shows both sides
- [ ] Latency per turn + p50 / p95 visible
- [ ] Session cost in $ visible
- [ ] `logs/<session>.jsonl` written
- [ ] API key absent from the browser (check the network tab and the built bundle)
- [ ] 3-minute smoke test with H2's questions: first latency baseline written down; "Do you smoke?" → "Now and then"; "Any sweating?" → "No"

## Risks tonight

| Risk | Fallback |
| --- | --- |
| Avelios key not here yet | A teammate's own key with a small spend limit (team decision) |
| Transcription model name rejected | `gpt-4o-mini-transcribe`, or leave transcription off for M0 |
| Patient hears itself | Headphones; turn the speaker volume down |
| Remote audio silent in Web Audio (Chrome) | Keep the stream attached to the `<audio>` element too |
| Venue network blocks WebRTC | Phone hotspot |

## M1 preview: the controller on a sideband

After M0, the controller moves onto the **server**, not the browser relay described in research.md:

1. `/api/session` already has the `call_id`. The backend opens `wss://api.openai.com/v1/realtime?call_id=<id>` with the API key.
2. Session config: `create_response: false`.
3. On `conversation.item.input_audio_transcription.completed`, the controller matches triggers, updates the ledger and emotion state, and sends `response.create` with per-response `instructions` over the sideband.
4. The sideband also receives every transcript and `response.done`, so the server writes the transcript + controller log itself.

Why: the hidden case facts never pass through the browser (students can't read them in dev tools), and each turn skips the browser → server → browser hop. Known risks from developer reports: sideband 404s for calls created with ephemeral keys (we don't use them) and a sideband dropping after long silence (send keep-alives, reconnect). Test the sideband first thing Saturday as part of the gating spike; the browser relay stays as the fallback.
