// Backend calls. Everything goes to /api on the page's own origin (Vite proxy in dev).
import type { RealtimePrices, TranscribePrices } from "./cost";
import type { NoiseLists } from "./noise";

export type Mode = "prompt" | "controller";

export type AppConfig = {
  default_case: string;
  default_mode: Mode;
  modes: Mode[];
  cases: {
    id: string;
    title: string;
    sources: { name: string; url: string; licence: string }[];
    personas: { id: string; name: string; age: number; style: string; voice: string }[];
  }[];
  case_errors: Record<string, string>;
  has_key: boolean;
  access_code_required: boolean;
  watchdog_ms: number;
  noise?: NoiseLists; // the controller's noise rule (older backends: missing)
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
  answer: string;
  sessionId: string;
  callId: string;
  mode: Mode;
  transcribeModel: string;
  transport: string;
};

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
  if (r.status === 502 || r.status === 504) throw new Error("Backend not reachable. Is uvicorn running on :8000?");
  if (!r.ok) throw new Error(`Backend error (${r.status}): ${await errorText(r)}`);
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

const SESSION_TIMEOUT_MS = 45_000; // the backend may retry OpenAI a few times (transcription fallback)

export async function createSession(
  sdp: string,
  params: { case: string; persona: string; mode: Mode },
  accessCode = "",
): Promise<SessionInfo> {
  const q = new URLSearchParams(params);
  const headers: Record<string, string> = { "Content-Type": "application/sdp", ...accessCodeHeader(accessCode) };
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), SESSION_TIMEOUT_MS);
  let r: Response;
  try {
    r = await fetch(`/api/session?${q}`, { method: "POST", body: sdp, headers, signal: abort.signal });
  } catch (err) {
    throw new Error(abort.signal.aborted ? "Session setup timed out; check the network and try again." : String(err));
  } finally {
    clearTimeout(timer);
  }
  if (r.status === 401) throw new Error("Wrong or missing access code.");
  if (!r.ok) throw new Error(`Session failed (${r.status}): ${await errorText(r)}`);
  return {
    answer: await r.text(),
    sessionId: r.headers.get("X-Session-Id") ?? "",
    callId: r.headers.get("X-Call-Id") ?? "",
    mode: (r.headers.get("X-Mode") as Mode) ?? params.mode,
    transcribeModel: r.headers.get("X-Transcribe-Model") ?? "",
    transport: r.headers.get("X-Transport") ?? "",
  };
}

export async function endSession(sessionId: string): Promise<void> {
  await fetch(`/api/session/${sessionId}/end`, { method: "POST", keepalive: true }).catch(() => undefined);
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

export type CommItem = { id: string; label: string; points: number; max: number; detail: string; examples: string[] };

export type FeedbackReport = {
  session_id: string;
  case: { id: string; title: string };
  persona: { id: string; name: string };
  mode: string;
  facts_source: "controller_log" | "replayed";
  score: { total: number; max: number; history: number; diagnosis: number; communication: number };
  history: { points: number; max: number; found: number; total: number; red_flags_found: number; red_flags_total: number };
  categories: { id: string; label: string; found: number; total: number }[];
  diagnosis: {
    points: number;
    max: number;
    correct: string;
    guesses: { rank: number; guess: string; verdict: Verdict; matched: string; points: number }[];
  };
  communication: {
    points: number;
    max: number;
    items: CommItem[];
    stats: { questions: number; open: number; closed: number; focused: number; student_talk_share: number | null };
  };
  facts: FeedbackFact[];
  negatives: string[];
  strengths: string[];
  improve: { text: string; question: string }[];
  transcript: { turn: number | null; student: string; patient: string; status: string; unlocked: string[] }[];
  llm_available: boolean;
};

export type CoachReport =
  | { enabled: false; reason: string }
  | {
      enabled: true;
      cached: boolean;
      model: string;
      summary: string;
      rubric: { id: string; label: string; rating: 0 | 1 | 2; quote: string; tip: string }[];
      diagnosis: { guess: string; verdict: Verdict; why: string }[];
    };

async function postJson<T>(url: string, body: unknown, accessCode = ""): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json", ...accessCodeHeader(accessCode) };
  let r: Response;
  try {
    r = await fetch(url, { method: "POST", headers, body: JSON.stringify(body) });
  } catch {
    throw new Error("Backend not reachable.");
  }
  if (r.status === 401) throw new Error("Wrong or missing access code.");
  if (!r.ok) throw new Error(`${r.status}: ${await errorText(r)}`);
  return r.json();
}

/** Rule-based report; instant and free. `diagnosis`: up to 3 guesses, most likely first. */
export function getFeedback(sessionId: string, diagnosis: string[]): Promise<FeedbackReport> {
  return postJson(`/api/session/${sessionId}/feedback`, { diagnosis });
}

/** LLM coach panel; separate call because it takes several seconds and can be switched off. */
export function getCoach(sessionId: string, diagnosis: string[], accessCode = ""): Promise<CoachReport> {
  return postJson(`/api/session/${sessionId}/feedback/llm`, { diagnosis }, accessCode);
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
  const bodyOf = (kind: string, data: Record<string, unknown>) => JSON.stringify({ ...data, session_id: sessionId, kind });
  const log = ((kind: string, data: Record<string, unknown> = {}) => {
    const body = bodyOf(kind, data);
    chain = chain
      .then(() => fetch("/api/log", { method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: true }))
      .then((r) => {
        if (!r.ok) console.warn("log rejected", r.status, kind);
      })
      .catch((err) => console.warn("log failed", err));
    return chain;
  }) as Logger;
  log.drain = () => chain;
  log.beacon = (kind, data = {}) => {
    navigator.sendBeacon("/api/log", new Blob([bodyOf(kind, data)], { type: "application/json" }));
  };
  return log;
}
