import { describe, expect, it } from "vitest";
import { Conversation } from "./turns";

function make() {
  let t = 0;
  const clock = { set: (x: number) => (t = x) };
  const conv = new Conversation(() => t, () => 0.001);
  return { conv, clock };
}

const committed = (id: string) => ({ type: "input_audio_buffer.committed", item_id: id });
const transcript = (id: string, text: string) => ({ type: "conversation.item.input_audio_transcription.completed", item_id: id, transcript: text });
const created = (id: string) => ({ type: "response.created", response: { id } });
const outItem = (rid: string, id: string) => ({ type: "response.output_item.added", response_id: rid, item: { id, type: "message", role: "assistant" } });
const said = (rid: string, id: string, text: string) => ({ type: "response.output_audio_transcript.done", response_id: rid, item_id: id, transcript: text });
const done = (id: string, status = "completed") => ({ type: "response.done", response: { id, status, usage: { output_token_details: { audio_tokens: 10 } } } });

describe("Conversation", () => {
  it("keeps the student line above the patient's even when its transcript arrives late", () => {
    const { conv } = make();
    conv.handle(committed("u1"));
    conv.handle(created("r1"));
    conv.handle(outItem("r1", "a1"));
    conv.handle(said("r1", "a1", "Now and then."));
    conv.handle(transcript("u1", "Do you smoke?"));
    expect(conv.lines.map((l) => [l.who, l.text])).toEqual([
      ["student", "Do you smoke?"],
      ["patient", "Now and then."],
    ]);
  });

  it("emits one turn record once reply, transcript and latency are all in", () => {
    const { conv, clock } = make();
    clock.set(100);
    conv.handle({ type: "input_audio_buffer.speech_stopped", item_id: "u1" });
    clock.set(150);
    conv.handle(committed("u1"));
    clock.set(200);
    expect(conv.handle(created("r1"))).toEqual([]);
    conv.handle(outItem("r1", "a1"));
    conv.handle(said("r1", "a1", "Now and then."));
    clock.set(900);
    expect(conv.handle(done("r1"))).toEqual([]); // still waiting for the student transcript + latency
    expect(conv.latency({ ms: 1100, source: "mic", at: 0 }, 950)).toEqual([]);
    clock.set(1000);
    const [rec] = conv.handle(transcript("u1", "Do you smoke?"));
    expect(rec).toMatchObject({
      turn: 1,
      response_id: "r1",
      status: "completed",
      student_items: ["u1"],
      student_text: "Do you smoke?",
      patient_item: "a1",
      patient_text: "Now and then.",
      latency_ms: 1100,
      usd: 0.001,
    });
    expect(rec.t).toEqual({ speech_stopped: 100, committed: 150, response_created: 200, response_done: 900, audible: 950, transcript: 1000 });
  });

  it("marks an interrupted reply and does not wait for its latency", () => {
    const { conv } = make();
    conv.handle(committed("u1"));
    conv.handle(transcript("u1", "Where exactly?"));
    conv.handle(created("r1"));
    conv.handle(outItem("r1", "a1"));
    const [rec] = conv.handle(done("r1", "cancelled"));
    expect(rec.status).toBe("cancelled");
    expect(conv.lines[1]).toMatchObject({ who: "patient", status: "interrupted", text: "(interrupted)" });
  });

  it("gives up waiting for latency after a few seconds", () => {
    const { conv, clock } = make();
    conv.handle(committed("u1"));
    conv.handle(transcript("u1", "Hello"));
    conv.handle(created("r1"));
    clock.set(1000);
    expect(conv.handle(done("r1"))).toEqual([]);
    clock.set(5100);
    expect(conv.flush(false)).toHaveLength(1);
  });

  it("joins several student items answered by one reply, and flushes on stop", () => {
    const { conv } = make();
    conv.handle(committed("u1"));
    conv.handle(transcript("u1", "Does the pain..."));
    conv.handle(committed("u2"));
    conv.handle(created("r1"));
    const [rec] = conv.flush(true);
    expect(rec.student_items).toEqual(["u1", "u2"]);
    expect(rec.student_text).toBe("Does the pain...");
    expect(conv.flush(true)).toEqual([]);
  });

  it("does not wait forever for a transcript that never comes", () => {
    const { conv, clock } = make();
    conv.handle(committed("u1"));
    conv.handle(created("r1"));
    clock.set(1000);
    conv.handle(done("r1"));
    conv.latency({ ms: 900, source: "mic", at: 0 });
    expect(conv.flush(false)).toEqual([]);
    clock.set(5100);
    const [rec] = conv.flush(false);
    expect(rec.student_text).toBe("");
    expect(rec.latency_ms).toBe(900);
  });

  it("logs student speech nobody answered when the session ends", () => {
    const { conv } = make();
    conv.handle(committed("u1"));
    conv.handle(transcript("u1", "Thanks, goodbye"));
    const [rec] = conv.flush(true);
    expect(rec).toMatchObject({ status: "unanswered", student_items: ["u1"], student_text: "Thanks, goodbye", response_id: "" });
  });

  it("records a barge-in after the reply finished generating", () => {
    const { conv } = make();
    conv.handle(committed("u1"));
    conv.handle(transcript("u1", "Tell me about the pain"));
    conv.handle(created("r1"));
    conv.handle(outItem("r1", "a1"));
    conv.handle(said("r1", "a1", "It's a tightness, right here, and it..."));
    conv.handle(done("r1")); // generation finished; playback still running
    conv.handle({ type: "conversation.item.truncated", item_id: "a1", content_index: 0, audio_end_ms: 1800 });
    const [rec] = conv.latency({ ms: 1000, source: "mic", at: 0 }); // completes the turn
    expect(rec.truncated_ms).toBe(1800);
    expect(conv.lines[1].status).toBe("interrupted");
  });

  it("shows failed transcriptions", () => {
    const { conv } = make();
    conv.handle(committed("u1"));
    conv.handle({ type: "conversation.item.input_audio_transcription.failed", item_id: "u1" });
    expect(conv.lines[0]).toMatchObject({ status: "failed", text: "(not understood)" });
  });

  it("knows what each reply took and cost, after the call too", () => {
    const { conv } = make();
    conv.handle(committed("u1"));
    const stt = { ...transcript("u1", "Do you smoke?"), timing: { stt_ms: 600 } };
    conv.noteTiming(stt);
    conv.handle(stt);
    conv.noteCost("u1", 0.0002);
    conv.handle(created("r1"));
    conv.handle(outItem("r1", "a1"));
    conv.handle(said("r1", "a1", "Now and then."));
    const reply = { ...done("r1"), timing: { first_audio_ms: 900, reply_ms: 1800 } };
    conv.noteTiming(reply);
    conv.handle(reply);
    conv.latency({ ms: 2400, source: "mic", at: 0 });
    expect(conv.replyStats("a1")).toEqual({
      latency_ms: 2400,
      latency_source: "mic",
      usd: 0.001,
      stt_usd: 0.0002,
      server: { stt_ms: 600, first_audio_ms: 900, reply_ms: 1800 },
    });
    expect(conv.replyStats("u1")).toBeNull(); // a student line has no reply stats
  });
});
