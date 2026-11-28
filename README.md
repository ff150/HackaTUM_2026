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
backend/app/       FastAPI: session endpoint, prompt builder, disclosure controller, sideband
backend/tests/     pytest, incl. the question bank and a fake OpenAI WebSocket
frontend/src/      React: WebRTC connection, latency at the ear, cost, transcript, watchdog
cases/             case files (JSON) + how to write one
eval/              question bank (also the controller's test) + metrics file format
logs/              one JSONL per session (gitignored) + example.jsonl
docs/              plan, research, design notes
```

All settings are in `backend/.env` ([.env.example](backend/.env.example) documents each one); patients are edited in `cases/*.json` ([guide](cases/README.md)), not in code.

## Docs

- Plan & research: [docs/research.md](docs/research.md)
- Work plan (tasks by package, milestones, contracts): [docs/work-plan.md](docs/work-plan.md)
- Crosscheck against the challenge brief: [docs/crosscheck.md](docs/crosscheck.md)
- M0, connection, latency, cost, log format, troubleshooting: [docs/m0-plan.md](docs/m0-plan.md)
- M1, the disclosure controller and the gating spike: [docs/m1-controller.md](docs/m1-controller.md)
- Writing a case: [cases/README.md](cases/README.md)
