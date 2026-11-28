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

const SESSION_TIMEOUT_MS = 45_000; // the backend may retry OpenAI a few times (transcription fallback)

export async function createSession(
  sdp: string,
  params: { case: string; persona: string; mode: Mode },
  accessCode = "",
): Promise<SessionInfo> {
  const q = new URLSearchParams(params);
  const headers: Record<string, string> = { "Content-Type": "application/sdp" };
  if (accessCode) headers["X-Access-Code"] = accessCode;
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
