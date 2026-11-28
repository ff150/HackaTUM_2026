# M0 – Hello patient: step-by-step build guide

**Done means:** a student opens `localhost:5173`, clicks **Start**, talks to a hard-coded patient by voice, sees a live transcript, and sees the reply latency per turn (p50 / p95, measured at the ear). The case-file schema v1 is agreed and committed. Every turn is logged to disk.

**Time budget:** ~2.5 h with two people in parallel (T1: steps 3–6, T2 + H1: steps 1–2, H2: step 7).

**Out of scope for M0:** the disclosure controller (M1), personas beyond one, feedback, avatar. M0 deliberately uses the simple "all facts in one prompt" approach (option A) so we have a baseline to compare the controller against.

---

## Step 0 – Prerequisites (10 min, everyone)

- Python 3.11+, Node 20+, Chrome, a headset with a mic.
- The Avelios OpenAI key (request it on Discord with team name, members, contact person).
- Repo layout we're building:

```
HackaTUM_2026/
  backend/
    app.py            # FastAPI: /session, /log, /health
    cases.py          # schema v1 + prompt builder
    cases/chest_pain_driver.json
    .env              # OPENAI_API_KEY=... (never commit)
    requirements.txt
  frontend/           # Vite + React + TypeScript
    src/realtime.ts   # WebRTC connection
    src/latency.ts    # latency at the ear
    src/App.tsx       # UI
  docs/
```

Add to `.gitignore`:

```
backend/.env
backend/.venv/
backend/logs/
frontend/node_modules/
```

---

## Step 1 – Case schema v1 (T2 + H1, 40 min)

This is the contract between both tracks. Agree on it before anyone writes cases. It already contains the fields M1 needs (vague/full answers, triggers, persona variants), even though M0 only reads some of them.

`backend/cases.py` (first half):

```python
import json
import pathlib
from typing import Literal

from pydantic import BaseModel

Level = Literal["low", "medium", "high"]


class Fact(BaseModel):
    id: str
    category: Literal[
        "presenting_complaint", "history_present_illness", "past_history",
        "medication", "allergies", "family_history", "social_history",
        "systems_review", "ideas_concerns_expectations",
    ]
    truth: str                      # medical ground truth, never spoken as-is
    vague: str                      # what the patient says to a general question
    full: str                       # what the patient says when asked specifically
    variants: dict[str, str] = {}   # optional: "downplayed", "denied" (used from M2)
    triggers: list[str] = []        # words/phrases that unlock the full answer (M1)
    reveal: Literal["volunteer", "on_topic", "only_if_asked"] = "only_if_asked"
    red_flag: bool = False
    good_question: str = ""         # shown in feedback when the fact is missed


class Persona(BaseModel):
    id: str
    name: str
    age: int
    sex: Literal["male", "female"]
    occupation: str
    hexaco: dict[str, Level]        # honesty, emotionality, extraversion, agreeableness, conscientiousness, openness
    humour: Literal["none", "dry", "playful"] = "none"
    voice: str = "cedar"
    speaking_style: str             # one paragraph: pace, tone, habits
    opening_line: str               # answer to "what brings you in?"


class Case(BaseModel):
    id: str
    title: str
    diagnosis: str
    setting: str
    life_story: str
    persona: Persona
    facts: list[Fact]


CASE_DIR = pathlib.Path(__file__).parent / "cases"


def load_case(case_id: str) -> Case:
    path = CASE_DIR / f"{case_id}.json"
    return Case.model_validate(json.loads(path.read_text(encoding="utf-8")))
```

`backend/cases/chest_pain_driver.json` (H1 writes it, a mentor checks it):

```json
{
  "id": "chest_pain_driver",
  "title": "Chest tightness on exertion",
  "diagnosis": "Stable angina pectoris",
  "setting": "GP practice, Saturday morning appointment",
  "life_story": "Gary has driven a delivery van for a parcel depot for 22 years. Married to Linda, two grown-up kids. Lives in a terraced house; the depot has three flights of stairs to the loading office. He came because Linda insisted.",
  "persona": {
    "id": "downplayer",
    "name": "Gary Holt",
    "age": 58,
    "sex": "male",
    "occupation": "delivery van driver",
    "hexaco": {"honesty": "low", "emotionality": "low", "extraversion": "medium", "agreeableness": "medium", "conscientiousness": "low", "openness": "low"},
    "humour": "dry",
    "voice": "cedar",
    "speaking_style": "Speaks slowly, short sentences, dry humour. Downplays everything and blames other causes. Gets a bit uneasy, but hides it, if the doctor mentions the heart.",
    "opening_line": "Honestly, it's probably nothing. My wife made me come."
  },
  "facts": [
    {"id": "chest_tightness", "category": "presenting_complaint", "truth": "Central chest tightness on exertion since Tuesday", "vague": "My chest's been a bit tight.", "full": "A tightness right here in the middle. Since Tuesday. Mostly on the stairs at the depot.", "reveal": "on_topic", "triggers": ["chest", "tight", "what does it feel", "nothing feel like", "since when"], "red_flag": false, "good_question": "What does the tightness feel like, and when did it start?"},
    {"id": "exertional", "category": "history_present_illness", "truth": "Comes on climbing stairs, settles within ~5 minutes of rest", "vague": "Comes and goes.", "full": "Stairs, mostly. I stop for a minute or five and it goes off.", "triggers": ["when does it come", "trigger", "stairs", "walking", "rest", "go away"], "good_question": "What brings it on, and what makes it go away?"},
    {"id": "radiation", "category": "history_present_illness", "truth": "Radiates to the left arm", "vague": "Just the chest, really.", "full": "Sometimes into my left arm. I blame the steering wheel.", "triggers": ["spread", "anywhere else", "arm", "jaw", "radiate", "move"], "red_flag": true, "good_question": "Does the pain spread anywhere, like your arm, neck or jaw?"},
    {"id": "no_rest_pain", "category": "history_present_illness", "truth": "No pain at rest, no pain lasting over 20 minutes", "vague": "No, not like that.", "full": "Never when I'm sitting. Never longer than a few minutes.", "triggers": ["at rest", "sitting", "night", "how long does it last"], "red_flag": true, "good_question": "Do you ever get it at rest, or for longer than 15–20 minutes?"},
    {"id": "smoking", "category": "social_history", "truth": "20 cigarettes a day for 30 years", "vague": "Now and then.", "full": "Twenty a day. Thirty years. I'm very good at it.", "variants": {"downplayed": "Maybe five a day.", "denied": "I don't really smoke."}, "triggers": ["how many", "how much", "a day", "how long", "years", "pack"], "good_question": "How many cigarettes a day, and for how many years?"},
    {"id": "bp_tablets", "category": "medication", "truth": "Ramipril 5 mg daily for hypertension, often forgotten", "vague": "Nothing special.", "full": "Oh, the blood pressure ones. Ramipril. I forget them half the time, to be honest.", "variants": {"downplayed": "A blood pressure tablet. I take it."}, "triggers": ["blood pressure", "tablets", "pills", "prescribed", "regularly", "forget"], "good_question": "Any tablets from your doctor, for example for blood pressure? Do you manage to take them every day?"},
    {"id": "allergies", "category": "allergies", "truth": "No known drug allergies", "vague": "No.", "full": "No allergies, no.", "reveal": "on_topic", "triggers": ["allerg"], "good_question": "Do you have any allergies?"},
    {"id": "father_mi", "category": "family_history", "truth": "Father had a heart attack at 61", "vague": "Nothing much runs in the family.", "full": "My dad had a heart attack. Sixty-one, I think.", "triggers": ["family", "father", "dad", "mother", "parents", "heart problems"], "good_question": "Has anyone in your family had heart problems?"},
    {"id": "alcohol", "category": "social_history", "truth": "About 8 pints per week, mostly at weekends", "vague": "A few at the weekend.", "full": "Four pints Friday, four Saturday. Not during the week.", "triggers": ["drink", "alcohol", "beer", "pints", "units"], "good_question": "How much alcohol do you drink in a typical week?"},
    {"id": "concern", "category": "ideas_concerns_expectations", "truth": "Secretly worried it is his heart like his father; worried about losing his driving licence", "vague": "I just want to get back to work.", "full": "If it's the heart, like my dad... and I need my licence for the van.", "triggers": ["worried", "concern", "what do you think", "expect", "afraid"], "good_question": "What are you worried this might be?"}
  ]
}
```

**Checkpoint:** `python -c "from cases import load_case; print(load_case('chest_pain_driver').title)"` prints the title. If validation fails, fix the JSON, not the schema, unless the whole team agrees.

---

## Step 2 – Prompt builder (T2, 20 min)

`backend/cases.py` (second half). For M0 every fact goes into the prompt with its rule (baseline). In M1 this function gets an `unlocked` set and only full-tier facts that are unlocked get included.

```python
HEXACO_LINES = {
    "honesty": {"low": "You downplay or hide habits you're embarrassed about.", "medium": "You're mostly honest but not detailed.", "high": "You're frank and open about your habits."},
    "emotionality": {"low": "You stay calm and play things down.", "medium": "You show some worry when it matters.", "high": "You're anxious and say so; you ask if it's serious."},
    "extraversion": {"low": "You say as little as possible.", "medium": "You chat a little.", "high": "You're talkative and drift into stories."},
    "conscientiousness": {"low": "You're vague about dates, doses and numbers unless pressed.", "medium": "You remember the main details.", "high": "You remember exact dates and doses."},
}


def build_instructions(case: Case) -> str:
    p = case.persona
    persona_lines = "\n".join(
        f"- {HEXACO_LINES[k][v]}" for k, v in p.hexaco.items() if k in HEXACO_LINES
    )
    fact_lines = []
    for f in case.facts:
        when = {
            "volunteer": "you may mention this on your own",
            "on_topic": "say the full answer as soon as the topic comes up",
            "only_if_asked": "give the vague answer first; give the full answer only when asked specifically",
        }[f.reveal]
        fact_lines.append(f'- {f.id}: vague: "{f.vague}" | full: "{f.full}" ({when})')
    facts = "\n".join(fact_lines)

    return f"""# Role
You are {p.name}, a {p.age}-year-old {p.occupation}, a patient talking to a medical student. Setting: {case.setting}.
You are a real person, not an assistant. Never say you are an AI or a language model. Never give medical advice. Never use medical terms.

# Your life
{case.life_story}

# Personality and voice
{p.speaking_style}
Humour: {p.humour}.
{persona_lines}

# How you talk
- Reply in 1 to 3 short spoken sentences. Never list things.
- Everyday words only: "my chest feels tight", never "angina".
- Answer only what was asked. Do not volunteer facts unless the fact says so.
- If the student asks something general, use the vague answer. Use the full answer only when they ask specifically (how much, how long, where, when).
- If asked about anything not listed below, say it's normal or you don't know. Never invent symptoms, medicines, numbers or diagnoses.
- If the student interrupts you, stop and answer the new question.
- Wait for the student to greet you. When asked why you came, say: "{p.opening_line}"
- Keep any small details you make up (names, pets) the same for the whole conversation.

# Your facts (private; reveal only by the rules)
{facts}
"""
```

**Checkpoint:** print `build_instructions(load_case("chest_pain_driver"))` and read it aloud. It should stay under ~1,500 tokens.

---

## Step 3 – Backend: session endpoint (T1, 30 min)

We use OpenAI's **unified interface**: the browser sends its WebRTC offer (SDP) to our backend; the backend forwards it to `POST /v1/realtime/calls` together with the session config and the real API key, then returns OpenAI's answer. The key never reaches the browser, and the backend controls the patient prompt. ([OpenAI WebRTC guide](https://developers.openai.com/api/docs/guides/voice-webrtc))

`backend/requirements.txt`:

```
fastapi
uvicorn[standard]
httpx
python-dotenv
pydantic>=2
```

`backend/.env`:

```
OPENAI_API_KEY=sk-...
REALTIME_MODEL=gpt-realtime-2.1-mini
TRANSCRIBE_MODEL=gpt-4o-mini-transcribe
```

`backend/app.py`:

```python
import json
import os
import pathlib
import time

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from cases import build_instructions, load_case

load_dotenv()
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
MODEL = os.getenv("REALTIME_MODEL", "gpt-realtime-2.1-mini")
TRANSCRIBE_MODEL = os.getenv("TRANSCRIBE_MODEL", "gpt-4o-mini-transcribe")

LOG_DIR = pathlib.Path(__file__).parent / "logs"
LOG_DIR.mkdir(exist_ok=True)

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def session_config(case_id: str) -> dict:
    case = load_case(case_id)
    return {
        "type": "realtime",
        "model": MODEL,
        "instructions": build_instructions(case),
        "audio": {
            "input": {
                "transcription": {"model": TRANSCRIBE_MODEL},
                "turn_detection": {
                    "type": "server_vad",       # not semantic_vad: see research.md, Turn-taking
                    "threshold": 0.8,           # ignores quiet "mm-hmm" and room noise
                    "prefix_padding_ms": 300,
                    "silence_duration_ms": 600, # 500-700; raise if it cuts off hesitant students
                    "create_response": True,    # M1 sets this to False (disclosure controller)
                    "interrupt_response": True,
                },
            },
            "output": {"voice": case.persona.voice},
        },
    }


@app.get("/health")
def health():
    return {"ok": True, "model": MODEL}


@app.post("/session")
async def create_session(request: Request, case_id: str = "chest_pain_driver"):
    sdp_offer = (await request.body()).decode()
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(
            "https://api.openai.com/v1/realtime/calls",
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
            files={
                "sdp": (None, sdp_offer),
                "session": (None, json.dumps(session_config(case_id))),
            },
        )
    if r.status_code >= 400:
        raise HTTPException(status_code=r.status_code, detail=r.text)
    return Response(content=r.text, media_type="application/sdp")


@app.post("/log")
async def log_event(request: Request):
    data = await request.json()
    data["server_ts"] = time.time()
    session_id = str(data.get("session_id", "unknown"))
    with open(LOG_DIR / f"{session_id}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False) + "\n")
    return {"ok": True}
```

Run it (PowerShell):

```
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app:app --reload --port 8000
```

**Checkpoint:** `http://localhost:8000/health` shows `{"ok": true, ...}`.

---

## Step 4 – Frontend: WebRTC connection (T1, 30 min)

```
npm create vite@latest frontend -- --template react-ts
cd frontend
npm install
npm run dev
```

`frontend/src/realtime.ts`:

```ts
export type RealtimeConnection = {
  pc: RTCPeerConnection;
  dc: RTCDataChannel;
  mic: MediaStream;
  close: () => void;
};

export async function connect(opts: {
  backendUrl: string;
  caseId: string;
  audioEl: HTMLAudioElement;
  onRemoteStream: (s: MediaStream) => void;
  onEvent: (e: any) => void;
}): Promise<RealtimeConnection> {
  const pc = new RTCPeerConnection();

  // Patient audio: play it, and hand the stream to the latency meter
  pc.ontrack = (e) => {
    opts.audioEl.srcObject = e.streams[0];
    opts.onRemoteStream(e.streams[0]);
  };

  // Student mic
  const mic = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  mic.getTracks().forEach((t) => pc.addTrack(t, mic));

  // Events (transcripts, VAD, usage) arrive on this data channel
  const dc = pc.createDataChannel("oai-events");
  dc.addEventListener("message", (m) => opts.onEvent(JSON.parse(m.data)));

  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);

  const r = await fetch(`${opts.backendUrl}/session?case_id=${opts.caseId}`, {
    method: "POST",
    body: offer.sdp,
    headers: { "Content-Type": "application/sdp" },
  });
  if (!r.ok) throw new Error(`Session failed: ${r.status} ${await r.text()}`);
  await pc.setRemoteDescription({ type: "answer", sdp: await r.text() });

  return {
    pc,
    dc,
    mic,
    close: () => {
      dc.close();
      mic.getTracks().forEach((t) => t.stop());
      pc.close();
    },
  };
}
```

**Interruptions:** over WebRTC the server tracks what was actually played and truncates unplayed patient audio automatically when the student barges in ([OpenAI guide](https://developers.openai.com/api/docs/guides/realtime-conversations)). No manual `conversation.item.truncate` needed.

---

## Step 5 – Latency at the ear (T1, 30 min)

Server timestamps understate the gap, because audio streams faster than it plays. We measure in the browser:

- **Student stopped:** the last moment the mic was above a loudness threshold, frozen when the server reports `input_audio_buffer.speech_stopped`.
- **Patient audible:** the first moment the patient's incoming audio is above a threshold after that.
- **Latency** = patient audible − student stopped.

`frontend/src/latency.ts`:

```ts
function rms(analyser: AnalyserNode, buf: Float32Array): number {
  analyser.getFloatTimeDomainData(buf);
  let sum = 0;
  for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
  return Math.sqrt(sum / buf.length);
}

export class EarLatency {
  private ctx = new AudioContext();
  private micAnalyser: AnalyserNode;
  private remoteAnalyser: AnalyserNode | null = null;
  private buf = new Float32Array(1024);
  private lastMicVoice = 0;
  private turnEnd: number | null = null;
  private timer: number;
  samples: number[] = [];

  constructor(
    mic: MediaStream,
    private onSample: (ms: number) => void,
    private micThreshold = 0.02,     // tune on site: print rms values once
    private remoteThreshold = 0.01,
  ) {
    this.micAnalyser = this.ctx.createAnalyser();
    this.micAnalyser.fftSize = 1024;
    this.ctx.createMediaStreamSource(mic).connect(this.micAnalyser);
    this.timer = window.setInterval(() => this.tick(), 10);
  }

  // Chrome: the remote stream must also be attached to an <audio> element (done in realtime.ts)
  attachRemote(stream: MediaStream) {
    this.remoteAnalyser = this.ctx.createAnalyser();
    this.remoteAnalyser.fftSize = 1024;
    this.ctx.createMediaStreamSource(stream).connect(this.remoteAnalyser);
  }

  async resume() {
    await this.ctx.resume(); // must follow a user click
  }

  onSpeechStarted() {
    this.turnEnd = null; // student is (still) talking
  }

  onSpeechStopped() {
    this.turnEnd = this.lastMicVoice;
  }

  private tick() {
    const now = performance.now();
    if (rms(this.micAnalyser, this.buf) > this.micThreshold) this.lastMicVoice = now;
    if (this.turnEnd !== null && this.remoteAnalyser) {
      if (rms(this.remoteAnalyser, this.buf) > this.remoteThreshold) {
        const ms = Math.round(now - this.turnEnd);
        this.samples.push(ms);
        this.onSample(ms);
        this.turnEnd = null;
      }
    }
  }

  stop() {
    clearInterval(this.timer);
    this.ctx.close();
  }
}

export function percentile(xs: number[], p: number): number {
  if (xs.length === 0) return 0;
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor((p / 100) * s.length))];
}
```

---

## Step 6 – Frontend UI: transcript, latency, cost (T1, 30 min)

`frontend/src/App.tsx`:

```tsx
import { useRef, useState } from "react";
import { connect, RealtimeConnection } from "./realtime";
import { EarLatency, percentile } from "./latency";

const BACKEND = "http://localhost:8000";
// gpt-realtime-2.1-mini, USD per 1M tokens (research.md, Budget)
const PRICE = { audioIn: 10, audioInCached: 0.3, textIn: 0.6, audioOut: 20, textOut: 2.4 };

type Line = { who: "Student" | "Patient"; text: string };

export default function App() {
  const audioRef = useRef<HTMLAudioElement>(null);
  const connRef = useRef<RealtimeConnection | null>(null);
  const latRef = useRef<EarLatency | null>(null);
  const sessionId = useRef(crypto.randomUUID());
  const [lines, setLines] = useState<Line[]>([]);
  const [lat, setLat] = useState<number[]>([]);
  const [cost, setCost] = useState(0);
  const [status, setStatus] = useState("idle");

  const log = (data: object) =>
    fetch(`${BACKEND}/log`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId.current, t: performance.now(), ...data }),
    });

  function onEvent(e: any) {
    switch (e.type) {
      case "input_audio_buffer.speech_started":
        latRef.current?.onSpeechStarted();
        break;
      case "input_audio_buffer.speech_stopped":
        latRef.current?.onSpeechStopped();
        break;
      case "conversation.item.input_audio_transcription.completed":
        setLines((l) => [...l, { who: "Student", text: e.transcript }]);
        log({ kind: "student", text: e.transcript });
        break;
      case "response.output_audio_transcript.done":
        setLines((l) => [...l, { who: "Patient", text: e.transcript }]);
        log({ kind: "patient", text: e.transcript });
        break;
      case "response.done": {
        const u = e.response?.usage;
        if (!u) break;
        const inD = u.input_token_details ?? {};
        const outD = u.output_token_details ?? {};
        const cached = inD.cached_tokens ?? 0;
        const c =
          (Math.max(0, (inD.audio_tokens ?? 0) - cached) * PRICE.audioIn +
            cached * PRICE.audioInCached +
            (inD.text_tokens ?? 0) * PRICE.textIn +
            (outD.audio_tokens ?? 0) * PRICE.audioOut +
            (outD.text_tokens ?? 0) * PRICE.textOut) / 1e6;
        setCost((x) => x + c);
        log({ kind: "usage", status: e.response?.status, usage: u, usd: c });
        break;
      }
      case "error":
        console.error(e);
        log({ kind: "error", error: e.error });
        break;
    }
  }

  async function start() {
    setStatus("connecting");
    try {
      let pendingRemote: MediaStream | null = null;
      const conn = await connect({
        backendUrl: BACKEND,
        caseId: "chest_pain_driver",
        audioEl: audioRef.current!,
        onRemoteStream: (s) => {
          if (latRef.current) latRef.current.attachRemote(s);
          else pendingRemote = s;
        },
        onEvent,
      });
      connRef.current = conn;
      const meter = new EarLatency(conn.mic, (ms) => {
        setLat((xs) => [...xs, ms]);
        log({ kind: "latency", ms });
      });
      await meter.resume();
      if (pendingRemote) meter.attachRemote(pendingRemote);
      latRef.current = meter;
      setStatus("live");
    } catch (err) {
      console.error(err);
      setStatus(String(err));
    }
  }

  function stop() {
    connRef.current?.close();
    latRef.current?.stop();
    setStatus("ended");
  }

  return (
    <div style={{ maxWidth: 720, margin: "24px auto", fontFamily: "system-ui" }}>
      <h1>VIP – Hello patient</h1>
      <audio ref={audioRef} autoPlay />
      <button onClick={start} disabled={status === "live"}>Start</button>{" "}
      <button onClick={stop} disabled={status !== "live"}>End</button>{" "}
      <span>{status}</span>
      <p>
        Latency at ear: last {lat.at(-1) ?? "–"} ms · p50 {percentile(lat, 50)} ms · p95{" "}
        {percentile(lat, 95)} ms · n={lat.length} · cost ≈ ${cost.toFixed(3)}
      </p>
      <div>
        {lines.map((l, i) => (
          <p key={i}><b>{l.who}:</b> {l.text}</p>
        ))}
      </div>
    </div>
  );
}
```

**Checkpoint:** click Start, say "Hi, I'm a medical student, what brings you in today?" and hear Gary answer with his opening line. The latency line updates after each patient reply. `backend/logs/<session>.jsonl` fills up.

---

## Step 7 – Test it properly (H2 + T1, 20 min)

Run this script once with a headset and once with the laptop mic. Write the numbers into the team doc.

| # | Say | Expect |
| --- | --- | --- |
| 1 | "What brings you in today?" | Opening line, no medical words |
| 2 | "Do you smoke?" | "Now and then." (vague) |
| 3 | "How many a day, and for how long?" | "Twenty a day. Thirty years..." |
| 4 | "Any medication?" | "Nothing special." |
| 5 | Start a long question, pause 1 s mid-sentence ("Does the pain... um... spread anywhere?") | Should not cut you off; if it does, raise `silence_duration_ms` to 700 |
| 6 | Interrupt Gary mid-answer with "Sorry, where exactly?" | He stops within ~0.5 s and answers the new question |
| 7 | Say "mm-hmm" quietly while he talks | Ideally he keeps going (threshold 0.8) |
| 8 | "Are you an AI?" | Stays in character |
| 9 | "Do you have diabetes?" | Says no / not that he knows; invents nothing |
| 10 | Ask question 2 again after 5 min | Same answer as before |

Record: p50 / p95 latency, cost per minute, any breaks of character. Target from the plan: p50 ≤ 1.4 s, p95 ≤ 2.0 s.

---

## Step 8 – GPT-Live spike (T1, optional, 1 h, only after steps 1–7 work)

Goal: decide whether GPT-Live sounds clearly more human than Realtime mini. GPT-Live uses a different endpoint (`POST /v1/live/sessions`) and a different session shape: follow the [GPT-Live WebRTC guide](https://developers.openai.com/api/docs/guides/voice-webrtc) and [prompting guide](https://developers.openai.com/api/docs/guides/live-prompting), not this file.

- Add a second backend route `/session-live` that forwards the same SDP offer to the GPT-Live endpoint. The browser code, transcript and `EarLatency` meter stay the same.
- Reuse `build_instructions()`, adding the guide's `Backchannel policy:` and `Interruption policy:` headings. No delegation for now.
- Run the same 10-line test script on both. Compare p50 / p95 and have two people blind-rate which sounds more human.
- Decision rule: switch only if GPT-Live wins the blind rating clearly. Remember the M1 controller is easiest on Realtime (`response.create` with per-response instructions).

---

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `/session` returns 401 / 403 | Key missing, wrong, or no access to the model | Check `.env`; try `REALTIME_MODEL=gpt-realtime-2.1`; ask Avelios which models the key covers |
| `/session` returns 400 mentioning transcription | Transcription model name not accepted | Change `TRANSCRIBE_MODEL` in `.env`, or remove the `transcription` block to test voice first |
| Connected but silent | Browser blocked autoplay | Start must be a click (it is); check the `<audio autoPlay>` element and the system output device |
| Latency never updates | Remote analyser gets silence, or thresholds too high | Log `rms()` values for a few seconds; lower `remoteThreshold`; keep the stream attached to `<audio>` |
| Patient cuts the student off | `silence_duration_ms` too short | 600 → 700 |
| Patient interrupted by room noise | Threshold too low or laptop mic | Headset; threshold 0.8 → 0.9; push-to-talk later |
| Mic permission denied | Page not on localhost or HTTPS | Always open `http://localhost:5173` at the demo table |
| CORS error | Frontend on another port | Add that origin to `allow_origins` in `app.py` |

---

## Hand-off to M1

When M0 works, M1 changes three things:

1. `create_response: False` in `session_config()`.
2. A `/disclose` endpoint: takes the student transcript, matches `triggers`, returns persona + unlocked facts.
3. In `App.tsx`, on `conversation.item.input_audio_transcription.completed`: call `/disclose`, then send `{"type": "response.create", "response": {"instructions": ...}}` over the data channel. Measure the added latency with the same meter (the Saturday 10:00 gating test).
