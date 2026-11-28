// Browser side of the M1 controller (controller mode only).
//
// - relay transport: forward the events the controller needs to /api/session/{id}/events, in
//   order (queued events go out together), and send back whatever it returns (notes +
//   response.create) on the data channel. The fallback if the sideband doesn't work.
// - sideband transport: the server talks to OpenAI itself; nothing to forward.
// - watchdog (both): while a transcribed question has no reply, and the student isn't
//   talking, wait watchdogMs and then ask for a reply ourselves, so the patient never goes
//   silent. That reply lacks the current turn's unlock, so it is logged and counted.
//   Noise turns ("Thank you.", "Okay.") are skipped by the controller on purpose, so the
//   watchdog skips them too (same rule, lists from /api/config).

const RELAY_EVENTS = new Set([
  "input_audio_buffer.speech_started",
  "input_audio_buffer.speech_stopped",
  "input_audio_buffer.committed",
  "conversation.item.input_audio_transcription.completed",
  "conversation.item.input_audio_transcription.failed",
  "response.created",
  "response.done",
  "response.output_audio_transcript.done",
  "conversation.item.truncated", // noise cut the patient off: the controller lets him finish
  "error",
]);

const RELAY_TIMEOUT_MS = 2500;
const RELAY_BATCH = 20; // the endpoint's limit

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Event = any;

/** Only the fields the controller reads; keeps relay requests small. */
export function trimForRelay(e: Event): Event {
  const out: Event = { type: e.type };
  if (e.item_id) out.item_id = e.item_id;
  if (typeof e.transcript === "string") out.transcript = e.transcript;
  if (e.response) {
    out.response = { id: e.response.id, status: e.response.status };
    if (e.response.metadata) out.response.metadata = e.response.metadata;
  }
  if (e.type === "error" && e.error) out.error = { type: e.error.type, code: e.error.code, message: e.error.message, event_id: e.error.event_id };
  return out;
}

export type ControllerClientOptions = {
  sessionId: string;
  transport: string;
  watchdogMs: number;
  send: (event: object) => boolean;
  log: (kind: string, data?: Record<string, unknown>) => unknown;
  onFallback: (count: number) => void;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
  post?: (url: string, body: unknown) => Promise<{ client_events?: object[] }>;
  /** The controller's noise rule (noise.ts); default: only an empty transcript is noise. */
  isNoise?: (text: string) => boolean;
};

async function defaultPost(url: string, body: unknown) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), RELAY_TIMEOUT_MS);
  try {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: abort.signal,
    });
    if (!r.ok) throw new Error(`relay ${r.status}`);
    return await r.json();
  } finally {
    clearTimeout(timer);
  }
}

export class ControllerClient {
  fallbacks = 0;
  private speaking = false;
  private unanswered: string | null = null; // item id of a transcribed question with no reply yet
  private timer: unknown = null;
  private armedAt = 0;
  private queue: Event[] = [];
  private inFlight = false;
  private stopped = false;
  private readonly setTimer: NonNullable<ControllerClientOptions["setTimer"]>;
  private readonly clearTimer: NonNullable<ControllerClientOptions["clearTimer"]>;
  private readonly post: NonNullable<ControllerClientOptions["post"]>;
  private readonly isNoise: NonNullable<ControllerClientOptions["isNoise"]>;

  constructor(private o: ControllerClientOptions) {
    this.setTimer = o.setTimer ?? ((fn, ms) => window.setTimeout(fn, ms));
    this.clearTimer = o.clearTimer ?? ((h) => window.clearTimeout(h as number));
    this.post = o.post ?? defaultPost;
    this.isNoise = o.isNoise ?? ((text) => !text.trim());
  }

  onEvent(e: Event) {
    if (this.stopped) return;
    switch (e.type) {
      case "input_audio_buffer.speech_started":
        this.speaking = true;
        this.disarm();
        break;
      case "input_audio_buffer.speech_stopped":
        this.speaking = false;
        if (this.unanswered) this.arm(); // the student paused or coughed: the question still waits
        break;
      case "conversation.item.input_audio_transcription.completed":
        if (!this.isNoise(e.transcript ?? "")) this.unanswered = e.item_id ?? "?";
        if (this.unanswered && !this.speaking) this.arm();
        break;
      case "conversation.item.input_audio_transcription.failed":
        this.unanswered = e.item_id ?? "?";
        if (!this.speaking) this.arm();
        break;
      case "response.created":
        this.unanswered = null;
        this.disarm();
        break;
      case "conversation.item.deleted": // the controller dropped it as noise
        if (e.item_id && e.item_id === this.unanswered) {
          this.unanswered = null;
          this.disarm();
        }
        break;
    }
    if (this.o.transport === "relay" && RELAY_EVENTS.has(e.type)) this.relay(e);
  }

  stop() {
    this.stopped = true;
    this.disarm();
  }

  private relay(e: Event) {
    this.queue.push(trimForRelay(e));
    if (!this.inFlight) void this.pump();
  }

  /** One request at a time keeps the order; whatever queued up meanwhile goes in the next one. */
  private async pump() {
    this.inFlight = true;
    while (this.queue.length > 0 && !this.stopped) {
      const batch = this.queue.splice(0, RELAY_BATCH);
      try {
        const res = await this.post(`/api/session/${this.o.sessionId}/events`, { events: batch });
        for (const ev of res.client_events ?? []) this.o.send(ev);
      } catch (err) {
        console.warn("relay failed", err);
        void this.o.log("client", { relay_error: String(err), events: batch.map((x) => x.type) });
      }
    }
    this.inFlight = false;
  }

  private arm() {
    this.disarm();
    this.armedAt = Date.now();
    this.timer = this.setTimer(() => this.fire(), this.o.watchdogMs);
  }

  private disarm() {
    if (this.timer !== null) this.clearTimer(this.timer);
    this.timer = null;
  }

  private fire() {
    this.timer = null;
    if (this.stopped || this.speaking || !this.unanswered) return; // re-armed on speech_stopped
    const sent = this.o.send({ type: "response.create", response: { metadata: { source: "watchdog" } } });
    if (!sent) return;
    this.fallbacks += 1;
    void this.o.log("watchdog", { item_id: this.unanswered, waited_ms: Date.now() - this.armedAt, transport: this.o.transport });
    this.o.onFallback(this.fallbacks);
    this.unanswered = null;
  }
}
