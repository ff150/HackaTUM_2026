import { describe, expect, it } from "vitest";
import { ControllerClient, trimForRelay } from "./controllerClient";
import { makeIsNoise } from "./noise";

function make(
  transport = "sideband",
  post?: (url: string, body: unknown) => Promise<{ client_events?: object[] }>,
  isNoise?: (text: string) => boolean,
) {
  const sent: object[] = [];
  const logs: [string, unknown][] = [];
  const timers: { fn: () => void; ms: number; cleared: boolean }[] = [];
  let fallbacks = 0;
  const c = new ControllerClient({
    sessionId: "s1",
    transport,
    watchdogMs: 3000,
    send: (e) => (sent.push(e), true),
    log: (k, d) => logs.push([k, d]),
    onFallback: (n) => (fallbacks = n),
    setTimer: (fn, ms) => {
      const t = { fn, ms, cleared: false };
      timers.push(t);
      return t;
    },
    clearTimer: (h) => ((h as { cleared: boolean }).cleared = true),
    post,
    isNoise,
  });
  const fireLive = () => timers.filter((t) => !t.cleared).forEach((t) => t.fn());
  return { c, sent, logs, timers, fireLive, fallbacks: () => fallbacks };
}

const transcript = (id: string, text = "Do you smoke?") => ({ type: "conversation.item.input_audio_transcription.completed", item_id: id, transcript: text });

describe("watchdog", () => {
  it("asks for a response when the controller stays silent", () => {
    const w = make();
    w.c.onEvent(transcript("u1"));
    expect(w.timers[0].ms).toBe(3000);
    w.fireLive();
    expect(w.sent).toEqual([{ type: "response.create", response: { metadata: { source: "watchdog" } } }]);
    expect(w.fallbacks()).toBe(1);
    expect(w.logs[0][0]).toBe("watchdog");
  });

  it("stands down when the controller answers in time", () => {
    const w = make();
    w.c.onEvent(transcript("u1"));
    w.c.onEvent({ type: "response.created", response: { id: "r1" } });
    w.fireLive();
    expect(w.sent).toEqual([]);
  });

  it("stands down when the student keeps talking", () => {
    const w = make();
    w.c.onEvent(transcript("u1"));
    w.c.onEvent({ type: "input_audio_buffer.speech_started" });
    w.fireLive();
    expect(w.sent).toEqual([]);
  });

  it("does not answer an empty transcript (noise)", () => {
    const w = make();
    w.c.onEvent(transcript("u1", "  "));
    expect(w.timers).toHaveLength(0);
  });

  it("does not answer what the controller ignores as noise", () => {
    const w = make("sideband", undefined, makeIsNoise({ words: ["okay"], phrases: ["thank you"] }));
    w.c.onEvent(transcript("u1", "Thank you."));
    w.c.onEvent(transcript("u2", "Okay."));
    expect(w.timers).toHaveLength(0);
    w.c.onEvent(transcript("u3", "Okay, do you smoke?"));
    expect(w.timers).toHaveLength(1);
  });

  it("stands down when the controller deletes the turn as noise", () => {
    const w = make();
    w.c.onEvent(transcript("u1", "Hm, the"));
    w.c.onEvent({ type: "conversation.item.deleted", item_id: "u1" });
    w.fireLive();
    expect(w.sent).toEqual([]);
  });

  it("re-arms when the student pauses or coughs while a question still waits", () => {
    const w = make();
    w.c.onEvent(transcript("u1"));
    w.c.onEvent({ type: "input_audio_buffer.speech_started" }); // a cough
    w.c.onEvent({ type: "input_audio_buffer.speech_stopped" });
    w.c.onEvent(transcript("u2", "")); // empty transcript
    w.fireLive();
    expect(w.sent).toHaveLength(1);
  });

  it("firing while the student talks waits for them to stop", () => {
    const w = make();
    w.c.onEvent(transcript("u1"));
    const t = w.timers[0];
    w.c.onEvent({ type: "input_audio_buffer.speech_started" });
    t.fn(); // the timer fires anyway (race)
    expect(w.sent).toEqual([]);
    w.c.onEvent({ type: "input_audio_buffer.speech_stopped" });
    w.fireLive();
    expect(w.sent).toHaveLength(1);
  });
});

describe("relay", () => {
  it("forwards events in order and sends back the controller's client events", async () => {
    const bodies: unknown[] = [];
    const w = make("relay", async (_url, body) => {
      bodies.push(body);
      return { client_events: (body as { events: { type: string }[] }).events[0].type.includes("transcription") ? [{ type: "response.create" }] : [] };
    });
    w.c.onEvent({ type: "input_audio_buffer.committed", item_id: "u1" });
    w.c.onEvent(transcript("u1"));
    w.c.onEvent({ type: "response.output_audio.delta", delta: "xx" }); // not forwarded
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
    expect(bodies).toEqual([
      { events: [{ type: "input_audio_buffer.committed", item_id: "u1" }] },
      { events: [{ type: "conversation.item.input_audio_transcription.completed", item_id: "u1", transcript: "Do you smoke?" }] },
    ]);
    expect(w.sent).toEqual([{ type: "response.create" }]);
  });

  it("sends whatever queued up during a request in one batch", async () => {
    const bodies: { events: { type: string }[] }[] = [];
    let release: () => void = () => undefined;
    const w = make("relay", (_url, body) => {
      bodies.push(body as { events: { type: string }[] });
      if (bodies.length === 1) return new Promise((r) => (release = () => r({}))); // slow first request
      return Promise.resolve({});
    });
    w.c.onEvent({ type: "input_audio_buffer.speech_started" });
    w.c.onEvent({ type: "input_audio_buffer.speech_stopped" });
    w.c.onEvent({ type: "input_audio_buffer.committed", item_id: "u1" });
    release();
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
    expect(bodies.map((b) => b.events.map((e) => e.type))).toEqual([
      ["input_audio_buffer.speech_started"],
      ["input_audio_buffer.speech_stopped", "input_audio_buffer.committed"],
    ]);
  });

  it("a failed request doesn't stop later ones", async () => {
    let n = 0;
    const w = make("relay", async () => {
      n += 1;
      if (n === 1) throw new Error("timeout");
      return { client_events: [{ type: "response.create" }] };
    });
    w.c.onEvent({ type: "input_audio_buffer.committed", item_id: "u1" });
    await new Promise((r) => setTimeout(r, 0));
    w.c.onEvent(transcript("u1"));
    await new Promise((r) => setTimeout(r, 0));
    expect(w.sent).toEqual([{ type: "response.create" }]);
    expect(w.logs[0][0]).toBe("client");
  });

  it("keeps response metadata so the controller can tell its replies from the watchdog's", () => {
    expect(trimForRelay({ type: "response.created", response: { id: "r", status: "in_progress", metadata: { source: "watchdog" } } })).toEqual({
      type: "response.created",
      response: { id: "r", status: "in_progress", metadata: { source: "watchdog" } },
    });
  });

  it("forwards truncation, so the controller can let a cut-off patient finish", async () => {
    const bodies: unknown[] = [];
    const w = make("relay", async (_url, body) => (bodies.push(body), {}));
    w.c.onEvent({ type: "conversation.item.truncated", item_id: "a1", content_index: 0, audio_end_ms: 900 });
    await new Promise((r) => setTimeout(r, 0));
    expect(bodies).toEqual([{ events: [{ type: "conversation.item.truncated", item_id: "a1" }] }]);
  });

  it("sideband transport forwards nothing", () => {
    let called = false;
    const w = make("sideband", async () => ((called = true), {}));
    w.c.onEvent(transcript("u1"));
    expect(called).toBe(false);
  });

  it("trims events to what the controller reads", () => {
    expect(trimForRelay({ type: "response.done", response: { id: "r1", status: "completed", usage: { big: 1 }, output: [] } })).toEqual({
      type: "response.done",
      response: { id: "r1", status: "completed" },
    });
  });
});
