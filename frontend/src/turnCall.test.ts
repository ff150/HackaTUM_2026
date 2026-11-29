import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createSession, submitQuestion } from "./api";
import { replyMeta } from "./App";
import { FILLER_DELAY_MS, recordedFillerVoice } from "./filler";
import { EarLatency, type LatencySample } from "./latency";
import { captureQuestions } from "./questionCapture";
import { connectTurn } from "./turnCall";
import { Conversation } from "./turns";

const players = vi.hoisted(() => [] as Array<{ push: ReturnType<typeof vi.fn>; finish: ReturnType<typeof vi.fn>; stop: ReturnType<typeof vi.fn>; started: boolean }>);
vi.mock("./pcmPlayer", () => ({
  PcmPlayer: class {
    started = false;
    push = vi.fn(() => {
      if (!this.started) {
        this.started = true;
        this.cb.onStart();
      }
    });
    finish = vi.fn();
    stop = vi.fn(() => { this.started = false; });
    playedMs = vi.fn(() => 2400);
    get playing() { return this.started; }
    close = vi.fn();
    constructor(private cb: { onStart: () => void; onEnd: () => void }) {
      players.push(this);
    }
  },
}));
vi.mock("./api", async (importOriginal) => ({
  ...await importOriginal<typeof import("./api")>(),
  createSession: vi.fn(),
  submitQuestion: vi.fn(),
  warmTurn: vi.fn(),
}));
vi.mock("./questionCapture", () => ({ captureQuestions: vi.fn() }));
vi.mock("./filler", async (importOriginal) => ({
  ...await importOriginal<typeof import("./filler")>(),
  recordedFillerVoice: vi.fn(),
}));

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
  audio: null,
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

beforeEach(() => {
  vi.resetAllMocks();
  players.length = 0;
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval", "performance"] });
  vi.stubGlobal("window", { setTimeout, clearTimeout, setInterval });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function setup(hasClip = true) {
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
  let onAudio: (pcm: Uint8Array) => void = () => {};
  let onEvents: (events: TurnResult["events"]) => void = () => {};
  vi.mocked(submitQuestion).mockImplementation((_s, _t, _a, _signal, on) => {
    onAudio = on.audio;
    onEvents = on.events;
    return request.promise;
  });
  vi.mocked(createSession).mockResolvedValue({ sessionId: "test-session", pipeline: "turn", mode: "controller", transcribeModel: "gpt-transcribe", voice: "cedar" });
  const stopCapture = vi.fn();
  vi.mocked(captureQuestions).mockResolvedValue(stopCapture);

  const stopFiller = vi.fn();
  const speak = vi.fn(() => ({ stop: stopFiller }));
  vi.mocked(recordedFillerVoice).mockReturnValue(hasClip ? { speak } : null);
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
    mic, vad: {}, accessCode: "",
    params: { case: "test-case", persona: "test-patient", mode: "controller" },
    onReady: vi.fn(), onBudget: vi.fn(), onCutoff: vi.fn(), onError,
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
    player: () => players[0], sendAudio: () => onAudio(new Uint8Array(2)),
    sendEvents: (events: TurnResult["events"]) => onEvents(events), speak, stopFiller, stopCapture, samples, conv, request, onError,
    capture,
    repeatQuestion: () => capture.onQuestion(CLIP),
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
    session.sendAudio();
    session.request.resolve(REPLY);
    await turn;

    vi.advanceTimersByTime(100);
    expect(session.speak).not.toHaveBeenCalled();
    expect(session.player().push).toHaveBeenCalledOnce();
    expect(session.player().finish).toHaveBeenCalledOnce();
    session.close();
  });

  it("plays one filler on a slow reply, then shows latency to the actual patient audio", async () => {
    const session = await setup();
    expect(recordedFillerVoice).toHaveBeenCalledExactlyOnceWith("cedar");
    const turn = session.beginQuestion();
    vi.advanceTimersByTime(FILLER_DELAY_MS - 1);
    expect(session.speak).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(session.speak).toHaveBeenCalledExactlyOnceWith("Hmm...");
    expect(session.samples).toEqual([]);

    vi.advanceTimersByTime(800);
    session.sendEvents(REPLY.events.slice(0, 4));
    expect(session.speak).toHaveBeenCalledOnce();
    expect(session.samples).toEqual([]);
    session.sendAudio();
    session.sendAudio();
    expect(session.stopFiller).toHaveBeenCalled();
    session.request.resolve({ ...REPLY, events: REPLY.events.slice(4) });
    await turn;
    expect(session.samples).toEqual([{ ms: 3300, source: "mic", at: performance.now() }]);
    expect(replyMeta(session.conv.replyStats("patient-1"))).toMatchObject({
      text: "3.3 s · $0.0020",
      title: expect.stringContaining("heard 3.3 s after you stopped"),
    });
    expect(session.conv.lines.map((line) => line.text)).toEqual(["How does it feel?", "It feels tight."]);
    session.close();
  });

  it("keeps a slow turn quiet when the patient has no matching recording", async () => {
    const session = await setup(false);
    const turn = session.beginQuestion();
    vi.advanceTimersByTime(FILLER_DELAY_MS + 1000);
    expect(session.speak).not.toHaveBeenCalled();
    session.request.resolve(REPLY);
    session.sendAudio();
    await turn;
    expect(session.player().push).toHaveBeenCalledOnce();
    session.close();
  });

  it("ignores duplicate captures both while waiting and after the answer starts playing", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    await session.repeatQuestion();
    vi.advanceTimersByTime(FILLER_DELAY_MS);
    session.request.resolve(REPLY);
    await turn;
    session.sendAudio();
    await session.repeatQuestion();
    vi.advanceTimersByTime(FILLER_DELAY_MS + 1000);
    expect(submitQuestion).toHaveBeenCalledOnce();
    expect(session.speak).toHaveBeenCalledOnce();
    expect(session.player().push).toHaveBeenCalledOnce();
    session.close();
  });

  it("cancels pending filler and playback when the interview ends during a request", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    session.close();
    expect(vi.mocked(submitQuestion).mock.calls[0][3].aborted).toBe(true);

    vi.advanceTimersByTime(FILLER_DELAY_MS + 1);
    session.sendAudio();
    session.request.resolve(REPLY);
    await turn;
    expect(session.stopCapture).toHaveBeenCalledOnce();
    expect(session.speak).not.toHaveBeenCalled();
    expect(session.player().push).not.toHaveBeenCalled();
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
    expect(session.player().push).not.toHaveBeenCalled();
    session.close();
  });
});

describe("speaking over the patient", () => {
  it("stops her at once on a loud, sustained voice and sends the question once the server is free", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    session.sendAudio();
    expect(session.player().push).toHaveBeenCalledOnce();
    session.capture.onReady?.(0.02); // loud = 0.05
    for (let i = 0; i < 7; i++) session.capture.onLevel?.(0.1);
    expect(session.player().stop).toHaveBeenCalledTimes(1); // only beginQuestion's re-arm so far
    session.capture.onLevel?.(0.1);
    expect(session.player().stop).toHaveBeenCalledTimes(2);

    session.sendAudio(); // chunks still streaming in are dropped
    expect(session.player().push).toHaveBeenCalledOnce();

    vi.mocked(submitQuestion).mockClear();
    session.capture.onQuestion({ ...CLIP, turnId: "question-2" }); // the server is still busy: it waits
    expect(submitQuestion).not.toHaveBeenCalled();
    session.request.resolve(REPLY);
    await turn;
    expect(submitQuestion).toHaveBeenCalledOnce();
    expect(vi.mocked(submitQuestion).mock.calls[0][5]).toBe(2400); // what she had said when the student cut in
    session.close();
  });

  it("ignores a quiet or short sound while she speaks", async () => {
    const session = await setup();
    const turn = session.beginQuestion();
    session.sendAudio();
    session.capture.onReady?.(0.02);
    for (let i = 0; i < 20; i++) session.capture.onLevel?.(0.03); // above the voice threshold, below loud
    for (let i = 0; i < 7; i++) session.capture.onLevel?.(0.1);
    session.capture.onLevel?.(0.01); // a cough, not speech
    for (let i = 0; i < 7; i++) session.capture.onLevel?.(0.1);
    expect(session.player().stop).toHaveBeenCalledTimes(1);
    session.request.resolve(REPLY);
    await turn;
    session.close();
  });
});
