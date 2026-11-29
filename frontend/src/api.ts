// Backend calls. Everything goes to /api on the page's own origin (Vite proxy in dev).
import type { RealtimePrices, TranscribePrices } from "./cost";
import type { NoiseLists } from "./noise";
import type { NonverbalReport } from "./bodyLanguage";

export type Mode = "prompt" | "controller";
export type Pipeline = "live" | "turn";

export type AppConfig = {
  default_case: string;
  default_mode: Mode;
  modes: Mode[];
  cases: {
    id: string;
    title: string;
    sources: { name: string; url: string; licence: string }[];
    personas: PersonaInfo[];
  }[];
  case_errors: Record<string, string>;
  has_key: boolean;
  access_code_required: boolean;
  vad_threshold: number;
  vad_prefix_ms: number;
  pipelines?: Pipeline[]; // voice pipelines this server allows (older backends: missing)
  persona_options?: PersonaOptions; // allowed values for the personality editor
  voice_override?: string; // VOICE on the server: every persona speaks with it
  default_pipeline?: Pipeline;
  transport?: string; // live pipeline, controller mode: "sideband" or "relay"
  watchdog_ms?: number; // live pipeline: the browser asks for a reply itself after this long
  noise?: NoiseLists;
  vad_silence_ms: number;
  max_session_minutes: number;
  idle_stop_minutes: number;
  feedback_llm?: boolean; // LLM coach on the feedback screen (older backends: missing)
  pricing: {
    realtime_model: string;
    realtime: RealtimePrices | null;
    transcribe: Record<string, TranscribePrices>;
  };
};

export type SessionInfo = {
  sessionId: string;
  mode: Mode;
  pipeline: Pipeline;
  transcribeModel: string;
  voice?: string; // turn pipeline: the server-selected voice, including overrides
  budget?: BudgetSnapshot; // turn pipeline: the budget when the interview started
  callId?: string; // live pipeline
  transport?: string; // live pipeline, controller mode
  case?: string; // what the server started (it picks when asked for "random")
  persona?: string;
  random?: boolean;
};

export type SessionParams = { case: string; persona: string; mode: Mode; avoid?: string; traits?: string };

/** The traits the setup screen may change for one session (backend/app/cases.py EDITABLE_PERSONA_FIELDS). */
export type Traits = {
  hexaco: Record<string, string>;
  humour: string;
  cefr: string;
  style: string;
  voice: string;
  speaking_style: string;
  opening_line: string;
};

export type PersonaInfo = Traits & {
  id: string;
  name: string;
  age: number;
  sex?: "male" | "female";
  mood_start?: { anxiety: number; irritation: number }; // the face on the setup screen (backend/app/main.py)
  styles?: { anxiety: string; irritation: string };
};

export type PersonaOptions = { axes: string[]; levels: string[]; humour: string[]; cefr: string[]; style: string[]; voices: string[] };

/** Only what differs from the case's persona (hexaco: only the changed axes). */
export function traitChanges(base: Traits, edited: Traits): Partial<Traits> {
  const out: Partial<Traits> = {};
  const axes = Object.fromEntries(Object.entries(edited.hexaco).filter(([k, v]) => base.hexaco[k] !== v));
  if (Object.keys(axes).length) out.hexaco = axes;
  for (const k of ["humour", "cefr", "style", "voice", "speaking_style", "opening_line"] as const) {
    if (edited[k] !== base[k]) out[k] = edited[k];
  }
  return out;
}

/** Query string without empty values ("avoid" is optional). */
function query(params: SessionParams): URLSearchParams {
  return new URLSearchParams(Object.entries(params).filter(([, v]) => v) as [string, string][]);
}

export type BudgetSnapshot = {
  phase: "prototype" | "pitch";
  spent_usd: number;
  input_tokens: number;
  output_tokens: number;
  transcription: {
    spent_usd: number;
    audio_seconds: number;
    input_tokens: number | null;
    output_tokens: number | null;
  };
  pending_usd: number;
  limit_usd: number;
  pitch_reserve_usd: number;
  warning: boolean;
  cutoff: boolean;
  can_start: boolean;
};

export type VoiceEvent = { type: string; [key: string]: unknown };

export class BudgetCutoff extends Error {}

async function errorText(r: Response): Promise<string> {
  const body = await r.text();
  try {
    return JSON.parse(body).detail ?? body;
  } catch {
    return body;
  }
}

export async function getConfig(): Promise<AppConfig> {
  let r: Response;
  try {
    r = await fetch("/api/config");
  } catch {
    throw new Error("Backend not reachable. Is uvicorn running on :8000?");
  }
  // The Vite proxy answers 502/504 itself when the backend is down.
  if (r.status === 502 || r.status === 504)
    throw new Error("Backend not reachable. Is uvicorn running on :8000?");
  if (!r.ok)
    throw new Error(`Backend error (${r.status}): ${await errorText(r)}`);
  return r.json();
}

/** Header-safe access code. Browsers refuse header values outside ISO-8859-1 (fetch throws
 *  "String contains non ISO-8859-1 code point"), so check it here and say what's wrong. */
export function accessCodeHeader(code: string): Record<string, string> {
  const c = code.trim();
  if (!c) return {};
  if (/[^\x20-\x7E]/.test(c)) {
    throw new Error(
      "The access code contains a character that can't be sent (an accent like č or ř, an emoji or an invisible character). Retype it using plain letters and digits.",
    );
  }
  return { "X-Access-Code": c };
}

export async function createSession(
  params: SessionParams,
  accessCode = "",
): Promise<SessionInfo> {
  const q = query(params);
  const headers = {
    "Content-Type": "application/json",
    ...accessCodeHeader(accessCode),
  };
  const r = await fetch(`/api/session?${q}`, {
    method: "POST",
    headers,
    signal: AbortSignal.timeout(15_000),
  });
  if (r.status === 401) throw new Error("Wrong or missing access code.");
  if (r.status === 402) throw new BudgetCutoff(await errorText(r));
  if (!r.ok)
    throw new Error(`Session failed (${r.status}): ${await errorText(r)}`);
  return r.json();
}

const LIVE_SESSION_TIMEOUT_MS = 45_000; // the backend may retry OpenAI a few times (transcription fallback)

/** Live pipeline: SDP offer in, OpenAI's SDP answer out; ids come back in headers. */
export async function createLiveSession(
  sdp: string,
  params: SessionParams,
  accessCode = "",
): Promise<{ answer: string; session: SessionInfo }> {
  const q = query(params);
  const headers: Record<string, string> = { "Content-Type": "application/sdp", ...accessCodeHeader(accessCode) };
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), LIVE_SESSION_TIMEOUT_MS);
  let r: Response;
  try {
    r = await fetch(`/api/session?${q}`, { method: "POST", body: sdp, headers, signal: abort.signal });
  } catch (err) {
    throw new Error(abort.signal.aborted ? "Session setup timed out; check the network and try again." : String(err));
  } finally {
    clearTimeout(timer);
  }
  if (r.status === 401) throw new Error("Wrong or missing access code.");
  if (r.status === 402) throw new BudgetCutoff(await errorText(r));
  if (!r.ok) throw new Error(`Session failed (${r.status}): ${await errorText(r)}`);
  return {
    answer: await r.text(),
    session: {
      sessionId: r.headers.get("X-Session-Id") ?? "",
      callId: r.headers.get("X-Call-Id") ?? "",
      mode: (r.headers.get("X-Mode") as Mode) ?? params.mode,
      pipeline: "live",
      transcribeModel: r.headers.get("X-Transcribe-Model") ?? "",
      transport: r.headers.get("X-Transport") ?? "",
      case: r.headers.get("X-Case") ?? params.case,
      persona: r.headers.get("X-Persona") ?? params.persona,
      random: r.headers.get("X-Random") === "1",
    },
  };
}

/** The patient's mood as the server's mood engine sees it (controller mode only). */
export type MoodSignal = { kind: string; quote: string };
export type MoodSnapshot =
  | { available: false }
  | {
      available: true;
      anxiety: number;
      irritation: number;
      opened: boolean;
      max: number;
      baseline: { anxiety: number; irritation: number };
      turn: number;
      signals: MoodSignal[];
      expression?: string[]; // how this persona shows anxiety and irritation, e.g. "covers the worry with jokes"
      styles?: { anxiety: string; irritation: string }; // the same as style keys, for the patient's face
    };

export async function getMood(sessionId: string): Promise<MoodSnapshot> {
  const r = await fetch(`/api/session/${sessionId}/mood`, {
    cache: "no-store",
    signal: AbortSignal.timeout(2000),
  });
  if (!r.ok) throw new Error(await errorText(r));
  return r.json();
}

/** Send what the optional camera saw during one patient answer (numbers only, no video). */
export async function postNonverbal(sessionId: string, report: NonverbalReport): Promise<void> {
  const r = await fetch(`/api/session/${sessionId}/nonverbal`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(report),
    signal: AbortSignal.timeout(2000),
  });
  if (!r.ok) throw new Error(await errorText(r));
}

export async function getBudget(): Promise<BudgetSnapshot> {
  const r = await fetch("/api/budget", {
    cache: "no-store",
    signal: AbortSignal.timeout(2000),
  });
  if (!r.ok) throw new Error(await errorText(r));
  return r.json();
}

export async function submitQuestion(
  sessionId: string,
  turnId: string,
  audio: Blob,
  signal: AbortSignal,
  on: { audio: (pcm: Uint8Array) => void; events: (events: VoiceEvent[]) => void },
  heardMs = 0, // how much of the patient's last reply played before this question cut in
): Promise<{
  events: VoiceEvent[];
  audio: null;
  budget: BudgetSnapshot;
  error: string | null;
}> {
  const r = await fetch(`/api/session/${sessionId}/turn/${turnId}`, {
    method: "POST",
    headers: { "Content-Type": "audio/wav", Accept: "application/x-ndjson", ...(heardMs > 0 ? { "X-Heard-Ms": String(Math.round(heardMs)) } : {}) },
    body: audio,
    signal,
  });
  if (r.status === 402) throw new BudgetCutoff(await errorText(r));
  if (!r.ok || !r.body) throw new Error(await errorText(r));
  // One JSON per line: {"events"} as they exist, {"a": base64 PCM} while the patient is spoken, last {"done": the rest}.
  let done: Awaited<ReturnType<typeof submitQuestion>> | undefined;
  const handle = (line: string) => {
    if (!line.trim()) return;
    const msg = JSON.parse(line);
    if (msg.a) on.audio(Uint8Array.from(atob(msg.a), (c) => c.charCodeAt(0)));
    else if (msg.events) on.events(msg.events);
    else if (msg.done) done = msg.done;
  };
  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { value, done: eof } = await reader.read();
    if (eof) break;
    const lines = (rest + value).split("\n");
    rest = lines.pop() ?? "";
    lines.forEach(handle);
  }
  handle(rest);
  if (!done) throw new Error("The reply was cut off.");
  return done;
}

/** The student started talking: the server opens its connection to OpenAI now, not when the question arrives. */
export async function warmTurn(sessionId: string): Promise<void> {
  await fetch(`/api/session/${sessionId}/warm`, { method: "POST", keepalive: true }).catch(() => undefined);
}

export async function endSession(sessionId: string): Promise<void> {
  await fetch(`/api/session/${sessionId}/end`, {
    method: "POST",
    keepalive: true,
  }).catch(() => undefined);
}

/** On tab close: fetch may be cancelled, a beacon is delivered. */
export function beaconEnd(sessionId: string) {
  navigator.sendBeacon(`/api/session/${sessionId}/end`);
}

// --- feedback (docs/feedback.md) ---------------------------------------------------------

export type Verdict = "correct" | "close" | "wrong";

export type FeedbackFact = {
  id: string;
  label: string;
  category: string;
  category_label: string;
  truth: string;
  answer: string;
  vague: string;
  found: boolean;
  volunteered: boolean;
  red_flag: boolean;
  via: string;
  question: string;
  good_question: string;
};

export type CommItem = {
  id: string;
  label: string;
  points: number;
  max: number;
  detail: string;
  examples: string[];
};

export type FeedbackReport = {
  session_id: string;
  case: { id: string; title: string };
  persona: { id: string; name: string };
  mode: string;
  facts_source: "controller_log" | "replayed";
  score: {
    total: number;
    max: number;
    history: number;
    diagnosis: number;
    communication: number;
  };
  history: {
    points: number;
    max: number;
    found: number;
    total: number;
    red_flags_found: number;
    red_flags_total: number;
  };
  categories: { id: string; label: string; found: number; total: number }[];
  diagnosis: {
    points: number;
    max: number;
    correct: string;
    guesses: {
      rank: number;
      guess: string;
      verdict: Verdict;
      matched: string;
      points: number;
    }[];
  };
  communication: {
    points: number;
    max: number;
    items: CommItem[];
    stats: {
      questions: number;
      open: number;
      closed: number;
      focused: number;
      student_talk_share: number | null;
    };
  };
  facts: FeedbackFact[];
  negatives: string[];
  strengths: string[];
  improve: { text: string; question: string }[];
  transcript: {
    turn: number | null;
    student: string;
    patient: string;
    status: string;
    unlocked: string[];
  }[];
  llm_available: boolean;
  stats?: SessionStats;
  mood?: FeedbackMood; // missing in reports from before the mood engine
  nonverbal?: FeedbackNonverbal; // missing in reports from before the camera
};

/** backend/app/feedback.py nonverbal_summary: what the optional camera saw while the patient spoke (not scored). */
export type FeedbackNonverbal =
  | { available: false }
  | {
      available: true;
      answers: number;
      seconds: number;
      eye_contact: number;
      leaning: number;
      nods: number;
      turned_away_s: number;
      low_eye_contact: { turn: number; question: string; eye_contact: number; mattered: boolean }[];
    };

/** backend/app/feedback.py mood_timeline: how the patient felt and what moved it (not scored). */
export type MoodLevels = { anxiety: number; irritation: number; opened: boolean };
export type FeedbackMood =
  | { available: false }
  | {
      available: true;
      start: MoodLevels;
      end: MoodLevels;
      peak: { anxiety: number; irritation: number };
      opened: boolean;
      changes: { turn: number; question: string; before: MoodLevels; after: MoodLevels; signals: (MoodSignal & { criterion: string })[] }[];
      by_criterion: Record<string, { calming: number; upsetting: number }>;
    };

type Spread = { p50: number | null; p95: number | null; n: number };

/** backend/app/metrics.py session_stats: how long, how fast, how much. */
export type SessionStats = {
  pipeline: Pipeline | "";
  mode: string;
  model: string;
  transcribe_model: string;
  random: boolean;
  duration_s: number | null;
  replies: number;
  cost: { usd: number; replies_usd: number; transcription_usd: number; coach_usd: number; source: "server" | "browser" };
  latency_ear_ms: Spread & { estimated: number };
  server_ms: Record<"stt" | "wait" | "reply" | "first_audio" | "turn", Spread>;
};

export type CoachReport =
  | { enabled: false; reason: string }
  | {
      enabled: true;
      cached: boolean;
      model: string;
      summary: string;
      rubric: {
        id: string;
        label: string;
        rating: 0 | 1 | 2;
        quote: string;
        tip: string;
      }[];
      diagnosis: { guess: string; verdict: Verdict; why: string }[];
    };

async function postJson<T>(
  url: string,
  body: unknown,
  accessCode = "",
): Promise<T> {
  const headers = {
    "Content-Type": "application/json",
    ...accessCodeHeader(accessCode),
  };
  let r: Response;
  try {
    r = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
    });
  } catch {
    throw new Error("Backend not reachable.");
  }
  if (r.status === 401) throw new Error("Wrong or missing access code.");
  if (!r.ok) throw new Error(`${r.status}: ${await errorText(r)}`);
  return r.json();
}

/** Rule-based report; instant and free. `diagnosis`: up to 3 guesses, most likely first. */
export function getFeedback(
  sessionId: string,
  diagnosis: string[],
): Promise<FeedbackReport> {
  return postJson(`/api/session/${sessionId}/feedback`, { diagnosis });
}

/** LLM coach panel; separate call because it takes several seconds and can be switched off. */
export function getCoach(
  sessionId: string,
  diagnosis: string[],
  accessCode = "",
): Promise<CoachReport> {
  return postJson(
    `/api/session/${sessionId}/feedback/llm`,
    { diagnosis },
    accessCode,
  );
}

export type Logger = {
  (kind: string, data?: Record<string, unknown>): Promise<void>;
  /** Resolves when everything logged so far has been sent. */
  drain: () => Promise<void>;
  /** Tab is closing: send synchronously-queued beacons instead of fetches. */
  beacon: (kind: string, data?: Record<string, unknown>) => void;
};

/** Log writer; records are sent one after another so they stay in order. */
export function makeLogger(sessionId: string): Logger {
  let chain = Promise.resolve();
  const bodyOf = (kind: string, data: Record<string, unknown>) =>
    JSON.stringify({ ...data, session_id: sessionId, kind });
  const log = ((kind: string, data: Record<string, unknown> = {}) => {
    const body = bodyOf(kind, data);
    chain = chain
      .then(() =>
        fetch("/api/log", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body,
          keepalive: true,
        }),
      )
      .then((r) => {
        if (!r.ok) console.warn("log rejected", r.status, kind);
      })
      .catch((err) => console.warn("log failed", err));
    return chain;
  }) as Logger;
  log.drain = () => chain;
  log.beacon = (kind, data = {}) => {
    navigator.sendBeacon(
      "/api/log",
      new Blob([bodyOf(kind, data)], { type: "application/json" }),
    );
  };
  return log;
}
