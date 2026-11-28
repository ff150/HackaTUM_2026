// Backend calls. Everything goes to /api on the page's own origin (Vite proxy in dev).
import type { RealtimePrices, TranscribePrices } from "./cost";

export type Mode = "prompt" | "controller";

export type AppConfig = {
  default_case: string;
  default_mode: Mode;
  modes: Mode[];
  cases: { id: string; title: string; personas: { id: string; name: string; age: number; style: string; voice: string }[] }[];
  case_errors: Record<string, string>;
  has_key: boolean;
  access_code_required: boolean;
  vad_threshold: number;
  vad_prefix_ms: number;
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
  sessionId: string;
  mode: Mode;
  transcribeModel: string;
  budget: BudgetSnapshot;
};

export type BudgetSnapshot = {
  phase: "prototype" | "pitch";
  spent_usd: number;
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
  if (r.status === 502 || r.status === 504) throw new Error("Backend not reachable. Is uvicorn running on :8000?");
  if (!r.ok) throw new Error(`Backend error (${r.status}): ${await errorText(r)}`);
  return r.json();
}

export async function createSession(
  params: { case: string; persona: string; mode: Mode },
  accessCode = "",
): Promise<SessionInfo> {
  const q = new URLSearchParams(params);
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (accessCode) headers["X-Access-Code"] = accessCode;
  const r = await fetch(`/api/session?${q}`, { method: "POST", headers, signal: AbortSignal.timeout(15_000) });
  if (r.status === 401) throw new Error("Wrong or missing access code.");
  if (r.status === 402) throw new BudgetCutoff(await errorText(r));
  if (!r.ok) throw new Error(`Session failed (${r.status}): ${await errorText(r)}`);
  return r.json();
}

export async function getBudget(): Promise<BudgetSnapshot> {
  const r = await fetch("/api/budget", { cache: "no-store", signal: AbortSignal.timeout(2000) });
  if (!r.ok) throw new Error(await errorText(r));
  return r.json();
}

export async function submitQuestion(sessionId: string, turnId: string, audio: Blob, signal: AbortSignal): Promise<{
  events: VoiceEvent[];
  audio: string | null;
  budget: BudgetSnapshot;
  error: string | null;
}> {
  const r = await fetch(`/api/session/${sessionId}/turn/${turnId}`, {
    method: "POST", headers: { "Content-Type": "audio/wav" }, body: audio, signal,
  });
  if (r.status === 402) throw new BudgetCutoff(await errorText(r));
  if (!r.ok) throw new Error(await errorText(r));
  return r.json();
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
