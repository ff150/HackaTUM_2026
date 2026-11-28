// Transcript in conversation order + one record per turn for the log.
//
// Student transcription runs alongside the reply, so its text can arrive after the
// patient's. Lines are therefore created when the item first appears
// (input_audio_buffer.committed / response.output_item.added) and filled in later.

import type { LatencySample } from "./latency";

export type Line = {
  id: string;
  who: "student" | "patient";
  text: string;
  status: "pending" | "done" | "failed" | "interrupted";
};

/** Milliseconds since the session started, as seen by the browser. */
export type TurnTimes = {
  speech_stopped?: number;
  committed?: number;
  transcript?: number;
  response_created?: number;
  audible?: number;
  response_done?: number;
};

export type TurnRecord = {
  turn: number;
  response_id: string;
  status: string;
  student_items: string[];
  student_text: string;
  patient_item: string | null;
  patient_text: string;
  latency_ms: number | null;
  latency_source: LatencySample["source"] | null;
  /** Barge-in after generation finished: how much of the reply was played (ms). */
  truncated_ms: number | null;
  usage: unknown;
  usd: number | null;
  t: TurnTimes;
};

type PendingTurn = TurnRecord & { done: boolean; emitted: boolean };

/** What one patient reply took and cost, for the chat (see replyStats). */
export type ReplyStats = {
  latency_ms: number | null; // end of the student's speech -> heard (browser)
  latency_source: LatencySample["source"] | null;
  usd: number | null; // the reply
  stt_usd: number | null; // transcribing the question(s) it answers
  server: Record<string, number | null>; // turn pipeline: stt_ms, connect_ms, first_audio_ms, reply_ms
};

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Event = any;

// After response.done, wait at most this long for the student transcript and the latency
// sample, then log the turn with whatever has arrived.
const WAIT_AFTER_DONE_MS = 4000;

export class Conversation {
  lines: Line[] = [];
  private byId = new Map<string, Line>();
  private openItems: string[] = []; // student items not yet answered by a response
  private openTimes: TurnTimes = {};
  private turns: PendingTurn[] = [];
  private turnNo = 0;
  private itemCost = new Map<string, number>(); // student item -> transcription cost
  private itemTiming = new Map<string, Record<string, number | null>>(); // student item -> server timing
  private replyTiming = new Map<string, Record<string, number | null>>(); // response id -> server timing

  constructor(
    private now: () => number,
    private cost: (usage: unknown) => number | null,
  ) {}

  /** Feed a Realtime server event; returns turn records that just completed. */
  handle(e: Event): TurnRecord[] {
    const t = this.now();
    switch (e.type) {
      case "input_audio_buffer.speech_stopped":
        this.openTimes.speech_stopped = t;
        break;
      case "input_audio_buffer.committed":
        if (e.item_id) {
          this.addLine(e.item_id, "student");
          this.openItems.push(e.item_id);
          this.openTimes.committed = t;
        }
        break;
      case "conversation.item.input_audio_transcription.completed": {
        const line = this.addLine(e.item_id, "student");
        line.text = (e.transcript ?? "").trim();
        line.status = "done";
        this.timesFor(e.item_id).transcript = t;
        if (e.ignored) {
          this.openItems = this.openItems.filter((id) => id !== e.item_id);
          if (!this.openItems.length) this.openTimes = {};
        }
        break;
      }
      case "conversation.item.input_audio_transcription.failed": {
        const line = this.addLine(e.item_id, "student");
        line.text = "(not understood)";
        line.status = "failed";
        this.timesFor(e.item_id).transcript = t;
        break;
      }
      case "response.created": {
        const id = e.response?.id ?? `resp_${this.turnNo + 1}`;
        this.turns.push({
          turn: ++this.turnNo,
          response_id: id,
          status: "in_progress",
          student_items: this.openItems.splice(0),
          student_text: "",
          patient_item: null,
          patient_text: "",
          latency_ms: null,
          latency_source: null,
          truncated_ms: null,
          usage: null,
          usd: null,
          t: { ...this.openTimes, response_created: t },
          done: false,
          emitted: false,
        });
        this.openTimes = {};
        break;
      }
      case "response.output_item.added": {
        const item = e.item;
        if (item?.type === "message" && item.role === "assistant" && item.id) {
          this.addLine(item.id, "patient");
          const turn = this.turnFor(e.response_id);
          if (turn && !turn.patient_item) turn.patient_item = item.id;
        }
        break;
      }
      case "response.output_audio_transcript.done": {
        const line = this.addLine(e.item_id, "patient");
        line.text = (e.transcript ?? "").trim();
        if (line.status === "pending") line.status = "done";
        const turn = this.turnFor(e.response_id);
        if (turn) {
          turn.patient_item ??= e.item_id;
          turn.patient_text = line.text;
        }
        break;
      }
      case "response.done": {
        const r = e.response ?? {};
        const turn = this.turnFor(r.id);
        if (turn) {
          turn.status = r.status ?? "unknown";
          turn.usage = r.usage ?? null;
          turn.usd = typeof e.usd === "number" ? e.usd : r.usage ? this.cost(r.usage) : null;
          turn.t.response_done = t;
          turn.done = true;
          if (turn.status !== "completed" && turn.patient_item) {
            const line = this.byId.get(turn.patient_item);
            if (line) {
              line.status = "interrupted";
              if (!line.text) line.text = "(interrupted)";
            }
          }
        }
        break;
      }
      case "conversation.item.truncated": {
        // The student interrupted while the reply was still playing (generation may have
        // finished long before): the model now remembers only what was heard.
        const line = this.byId.get(e.item_id);
        if (line) line.status = "interrupted";
        const turn = this.turns.find((x) => x.patient_item === e.item_id);
        if (turn) turn.truncated_ms = e.audio_end_ms ?? 0;
        break;
      }
    }
    return this.flush(false);
  }

  /** The App prices each transcription (the live pipeline sends usage, the turn pipeline usd). */
  noteCost(itemId: string, usd: number) {
    this.itemCost.set(itemId, (this.itemCost.get(itemId) ?? 0) + usd);
  }

  /** Server-side timing the turn pipeline sends with its events. */
  noteTiming(e: Event) {
    if (!e?.timing || typeof e.timing !== "object") return;
    if (e.type === "conversation.item.input_audio_transcription.completed" && e.item_id) this.itemTiming.set(e.item_id, e.timing);
    if (e.type === "response.done" && e.response?.id) this.replyTiming.set(e.response.id, e.timing);
  }

  /** Reply time, cost and server timing behind one patient line. */
  replyStats(lineId: string): ReplyStats | null {
    const turn = this.turns.find((x) => x.patient_item === lineId);
    if (!turn) return null;
    const stt = turn.student_items.reduce((sum, id) => sum + (this.itemCost.get(id) ?? 0), 0);
    const sttTiming = turn.student_items.map((id) => this.itemTiming.get(id)).find((t) => t) ?? {};
    return {
      latency_ms: turn.latency_ms,
      latency_source: turn.latency_source,
      usd: turn.usd,
      stt_usd: stt > 0 ? stt : null,
      server: { ...sttTiming, ...(this.replyTiming.get(turn.response_id) ?? {}) },
    };
  }

  /** A latency sample belongs to the newest turn that has none yet. */
  latency(sample: LatencySample, at = this.now()): TurnRecord[] {
    const turn = [...this.turns].reverse().find((x) => !x.emitted);
    if (turn && turn.latency_ms === null) {
      turn.latency_ms = sample.ms;
      turn.latency_source = sample.source;
      turn.t.audible = at;
    }
    return this.flush(false);
  }

  /** Emit finished turns. force: emit everything, incl. student speech nobody answered (session end). */
  flush(force: boolean): TurnRecord[] {
    const now = this.now();
    const out: TurnRecord[] = [];
    if (force && this.openItems.length > 0) {
      this.turns.push({
        turn: ++this.turnNo,
        response_id: "",
        status: "unanswered",
        student_items: this.openItems.splice(0),
        student_text: "",
        patient_item: null,
        patient_text: "",
        latency_ms: null,
        latency_source: null,
        truncated_ms: null,
        usage: null,
        usd: null,
        t: { ...this.openTimes },
        done: true,
        emitted: false,
      });
      this.openTimes = {};
    }
    for (const turn of this.turns) {
      if (turn.emitted) continue;
      const studentResolved = turn.student_items.every((id) => this.byId.get(id)?.status !== "pending");
      const latencyResolved = turn.latency_ms !== null || turn.status !== "completed";
      const timedOut = now - (turn.t.response_done ?? now) > WAIT_AFTER_DONE_MS;
      const ready = turn.done && (timedOut || (studentResolved && latencyResolved));
      if (!ready && !force) continue;
      turn.student_text = turn.student_items
        .map((id) => this.byId.get(id))
        .filter((l): l is Line => !!l && l.status === "done")
        .map((l) => l.text)
        .join(" ");
      turn.emitted = true;
      const { done: _d, emitted: _e, ...record } = turn;
      out.push(record);
    }
    return out;
  }

  private addLine(id: string, who: Line["who"]): Line {
    let line = this.byId.get(id);
    if (!line) {
      line = { id, who, text: "", status: "pending" };
      this.byId.set(id, line);
      this.lines.push(line);
    }
    return line;
  }

  private turnFor(responseId: string | undefined): PendingTurn | undefined {
    if (responseId) {
      const found = this.turns.find((x) => x.response_id === responseId);
      if (found) return found;
    }
    return this.turns[this.turns.length - 1];
  }

  private timesFor(itemId: string): TurnTimes {
    const turn = this.turns.find((x) => x.student_items.includes(itemId));
    return turn ? turn.t : this.openTimes;
  }
}
