import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createSession, submitQuestion } from "./api";
import { replyMeta } from "./App";
import { FILLER_DELAY_MS, FillerScheduler } from "./filler";
import { EarLatency, type LatencySample } from "./latency";
import { captureQuestions } from "./questionCapture";
import { connectTurn } from "./turnCall";
import { Conversation } from "./turns";

vi.mock("./api", async (importOriginal) => ({
  ...await importOriginal<typeof import("./api")>(),
  createSession: vi.fn(),
  submitQuestion: vi.fn(),
}));
vi.mock("./questionCapture", () => ({ captureQuestions: vi.fn() }));

const SILENCE_MS = 500;
const CLIP = { turnId: "question-1", audio: new Blob(["audio"]), durationMs: 620, endedBy: "silence" } as const;
type TurnResult = Awaited<ReturnType<typeof submitQuestion>>;
const REPLY: TurnResult = {
  events: [
    { type: "conversation.item.input_audio_transcription.completed", item_id: CLIP.turnId, transcript: "How does it feel?", timing: { stt_ms: 200 } },
    { type: "response.created", response: { id: "reply-1" } },
    { type: "response.output_item.added", response_id: "reply-1", item: { id: "patient-1", role: "assistant", type: "message" } },
    { type: "response.output_audio_transcript.done", response_id: "reply-1", item_id: "patient-1", transcript: "It feels tight." },
    { type: "response.done", response: { id: "reply-1", status: "completed" }, usd: 0.002, timing: { reply_ms: 1800 } },
  ],
  audio: "AA==",
  budget: {
    phase: "prototype", spent_usd: 0.002, input_tokens: 0, output_tokens: 0,
    transcription: { spent_usd: 0, audio_seconds: 0, input_tokens: null, output_tokens: null },
    pending_usd: 0, limit_usd: 20, pitch_reserve_usd: 10, warning: false, cutoff: false, can_start: true,
  },
  error: null,
};

function deferredReply() {
  let resolve!: (result: TurnResult) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<TurnResult>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

class TestAudio extends EventTarget {
  src = "";
  controls = false;
  pause = vi.fn();
  play = vi.fn(async () => {});

  removeAttribute(name: string) {
    if (name === "src") this.src = "";
  }
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "performance"] });
  vi.stubGlobal("window", { setTimeout, clearTimeout, setInterval });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function setup() {
  let micLevel = 0;
  vi.stubGlobal("AudioContext", class {
    async resume() {}
    async close() {}
    createMediaStreamSource() { return { connect() {} }; }
    createAnalyser() {
      return { fftSize: 0, getFloatTimeDomainData: (buffer: Float32Array) => buffer.fill(micLevel) };
    }
  });

  const request = deferredReply();
  vi.mocked(submitQuestion).mockReturnValue(request.promise);
  vi.mocked(createSession).mockResolvedValue({ sessionId: "test-session", pipeline: "turn", mode: "controller", transcribeModel: "gpt-transcribe" });
  const stopCapture = vi.fn();
  vi.mocked(captureQuestions).mockResolvedValue(stopCapture);

  const audio = new TestAudio();
  const stopFiller = vi.fn();
  const speak = vi.fn(() => ({ stop: stopFiller }));
  const filler = new FillerScheduler({ voice: { speak }, phrases: ["Hmm..."] });
  const conv = new Conversation(() => performance.now(), () => null);
  const samples: LatencySample[] = [];
  const mic = {} as MediaStream;
  const meter = new EarLatency(mic, {
    silenceMs: SILENCE_MS,
    onSample(sample) {
      samples.push(sample);
      conv.latency(sample, sample.at);
    },
  });
  const onError = vi.fn();
  const connection = await connectTurn({
    mic, audioEl: audio as unknown as HTMLAudioElement, vad: {}, accessCode: "",
    params: { case: "test-case", persona: "test-patient", mode: "controller" },
    filler, onReady: vi.fn(), onBudget: vi.fn(), onCutoff: vi.fn(), onError,
    onPlayback: () => meter.playbackStarted(),
    onEvent(event) {
      if (event.type === "input_audio_buffer.speech_started") meter.speechStarted();
      if (event.type === "input_audio_buffer.speech_stopped") meter.speechStopped();
      conv.noteTiming(event);
      conv.handle(event);
    },
  });
  const capture = vi.mocked(captureQuestions).mock.calls[0][1];

  return {
    audio, speak, stopFiller, stopCapture, samples, conv, request, onError,
    beginQuestion() {
      capture.onSpeaking(true);
      micLevel = 0.1;
      vi.advanceTimersByTime(120);
      micLevel = 0;
      vi.advanceTimersByTime(SILENCE_MS);
      return capture.onQuestion(CLIP);
    },
    close() {
      connection.close();
      meter.stop();
    },
  };
}

describe("turn-by-turn reply latency and filler", () => {
  it("keeps a fast reply silent while the reply audio buffers", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    vi.advanceTimersByTime(FILLER_DELAY_MS - 1);
    session.request.resolve(REPLY);
    await turn;

    vi.advanceTimersByTime(100);
    expect(session.speak).not.toHaveBeenCalled();
    expect(session.audio.play).toHaveBeenCalledOnce();
    expect(session.samples).toEqual([]);
    session.close();
  });

  it("plays one filler on a slow reply, then shows latency to the actual patient audio", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    vi.advanceTimersByTime(FILLER_DELAY_MS - 1);
    expect(session.speak).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(session.speak).toHaveBeenCalledExactlyOnceWith("Hmm...");
    expect(session.samples).toEqual([]);

    vi.advanceTimersByTime(600);
    session.request.resolve(REPLY);
    await turn;
    expect(session.speak).toHaveBeenCalledOnce();
    expect(session.stopFiller).toHaveBeenCalledBefore(session.audio.play);
    expect(session.samples).toEqual([]);

    vi.advanceTimersByTime(200);
    session.audio.dispatchEvent(new Event("playing"));
    session.audio.dispatchEvent(new Event("playing"));
    expect(session.samples).toEqual([{ ms: 3300, source: "mic", at: performance.now() }]);
    expect(replyMeta(session.conv.replyStats("patient-1"))).toMatchObject({
      text: "3.3 s · $0.0020",
      title: expect.stringContaining("heard 3.3 s after you stopped"),
    });
    expect(session.conv.lines.map((line) => line.text)).toEqual(["How does it feel?", "It feels tight."]);
    session.close();
  });

  it("cancels pending filler and playback when the interview ends during a request", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    session.close();
    expect(vi.mocked(submitQuestion).mock.calls[0][3].aborted).toBe(true);

    vi.advanceTimersByTime(FILLER_DELAY_MS + 1);
    session.request.resolve(REPLY);
    await turn;
    expect(session.stopCapture).toHaveBeenCalledOnce();
    expect(session.speak).not.toHaveBeenCalled();
    expect(session.audio.play).not.toHaveBeenCalled();
    expect(session.samples).toEqual([]);
  });

  it("stops a playing filler if the question request fails", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    vi.advanceTimersByTime(FILLER_DELAY_MS);
    session.request.reject(new Error("Connection lost"));
    await turn;
    expect(session.speak).toHaveBeenCalledOnce();
    expect(session.stopFiller).toHaveBeenCalledOnce();
    expect(session.onError).toHaveBeenCalledExactlyOnceWith("Connection lost");
    expect(session.audio.play).not.toHaveBeenCalled();
    session.close();
  });
});
