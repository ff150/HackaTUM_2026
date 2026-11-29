# HackaTUM_2026

**VIP – Virtual Interview Patient** (Avelios challenge, hackaTUM 2026): a voice patient that medical students can practise history-taking on, with feedback and measurable authenticity.

## Quick start (Windows, PowerShell)

Needs Python 3.11+, Node 20+, Chrome and a headset.

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env      # put the OpenAI key in OPENAI_API_KEY
uvicorn app.main:app --reload --port 8000
```

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`, pick a patient and a mode, click **Start**, greet the patient.

Tests: `pytest -q` in `backend/`; `npm test` and `npm run typecheck` in `frontend/`.

## Layout

```
backend/app/       FastAPI: live calls + sideband, interview turns, budget ledger, prompt builder, disclosure controller
backend/tests/     pytest, incl. the question bank and a fake OpenAI WebSocket
frontend/src/      React: live call (liveCall.ts) or turn by turn (turnCall.ts), latency, budget, transcript
cases/             case files (JSON) + how to write one
eval/              question bank (also the controller's test) + metrics file format
logs/              one JSONL per session (gitignored) + example.jsonl
docs/              plan, research, design notes
```

All settings are in `backend/.env` ([.env.example](backend/.env.example) documents each one); patients are edited in `cases/*.json` ([guide](cases/README.md)), not in code.

## Two voice pipelines

The "Voice" picker chooses per interview (`VOICE_PIPELINE` is the default, `ALLOWED_PIPELINES` what the server offers):

- **Live call** (`frontend/src/liveCall.ts`): one WebRTC call with the Realtime model. The model hears the student directly and streams its reply. Students can interrupt mid-reply by speaking. Loud noise can also stop him, in which case the controller lets him finish. Set `LIVE_INTERRUPT_RESPONSE=0` to disable voice interruption. The server's sideband runs the disclosure controller and books every reply's real cost. At the cap it hangs up the call.
- **Turn by turn** (`frontend/src/turnCall.ts`, `backend/app/paid_voice.py`): the browser records each question, the server transcribes it and streams the reply as audio. The browser keeps listening during the reply, and real words in a question stop her mid-sentence (noise does not). Every paid call is reserved in the budget before it starts. Works on networks that block WebRTC.

Both share the case files, the controller, the feedback screen and one budget. Comparing them is the point of having both; see the session details and `python -m app.report`.

With **Turn by turn**, **Controller** mode, and `ANSWER_ENGINE=1`, fallback replies can be saved to Qdrant. A reply qualifies when a standalone clinical question matches one disclosed case fact and the reply matches that patient's approved wording. Later sessions with the same case and persona reuse the saved reply for the same normalized question and send it straight to TTS.

Turn-by-turn can play one short hesitation after two seconds of waiting. To enable it for a voice, add an existing recording of that voice saying “Hmm” as `frontend/src/filler-audio/<voice>.wav` and rebuild the frontend. For example, `cedar.wav` is used for sessions spoken with `cedar`, including when the server selects the voice. Without a matching clip, the app shows the thinking indicator. This playback makes no synthesis request.

## Random patient

"Random patient" asks the server for `case=random&persona=random`: it picks a case and a personality (avoiding the case you just played), logs the pick, and the call screen hides the complaint until the feedback screen, so you find out why they came by asking.

## Cost and latency, everywhere

- **Each patient reply** in the chat: time until you heard it and what it cost; hover for the breakdown (reply, transcription, and on the turn pipeline the server steps).
- **Call screen**: last and typical reply time, cost so far. **Session stats**: p50/p95 at the ear, cost per reply, shared budget.
- **Feedback screen**: one line under the score: voice, duration, replies, reply time, cost (`backend/app/metrics.py`).
- **Server log** (`logs/<id>.jsonl`): the whole conversation as the server saw it (`utterance` records, both pipelines; the feedback fills in turns a closed tab lost), every paid call with its cost (`reply_usage`, `transcription_usage`, `coach_usage`) and a `server_timing` record per reply; live calls via the sideband, turn by turn per step.
- **`python -m app.report`** (in `backend/`): per voice pipeline and mode: latency at the ear and on the server, cost per session and per reply.

## Prototype and pitch budget

The backend stores shared spend in `LOG_DIR/budget.sqlite3`. It warns at $16. On the turn pipeline it reserves the maximum price of each question and reply before sending either to OpenAI, and ends the interview when the next turn cannot fit under $20; pending usage stays reserved if a provider response is lost. A live call can't be reserved per turn (audio flows straight to OpenAI), so its sideband books each reply's real cost as OpenAI reports it and the server hangs up every call once the cap is reached; the overshoot is at most the replies running at that moment. A live call whose sideband can't connect is hung up, since nobody could book its cost.

Use one persistent ledger for each phase's key and route all spending on that key through the budgeted backend. Set `BUDGET_OPENING_USD` to the phase's spend before starting its ledger, including earlier prototype calls. Keep the database across restarts and deployments.

For the pitch, set `BUDGET_PHASE=pitch` in the backend environment and provide `PITCH_OPENAI_API_KEY` from a separate OpenAI project. The pitch ledger has its own $10 allowance. Keep the prototype key on the prototype deployment and use the pitch key only for the presentation.

## Docs

- Plan & research: [docs/research.md](docs/research.md)
- Work plan (tasks by package, milestones, contracts): [docs/work-plan.md](docs/work-plan.md)
- Crosscheck against the challenge brief: [docs/crosscheck.md](docs/crosscheck.md)
- M0, connection, latency, cost, log format, troubleshooting: [docs/m0-plan.md](docs/m0-plan.md)
- M1, the disclosure controller and the gating spike: [docs/m1-controller.md](docs/m1-controller.md)
- Writing a case: [cases/README.md](cases/README.md)
