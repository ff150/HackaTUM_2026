import { BudgetCutoff, createSession, endSession, submitQuestion, type BudgetSnapshot, type SessionInfo, type SessionParams, type VoiceEvent } from "./api";
import { captureQuestions } from "./questionCapture";
import type { FillerScheduler } from "./filler";
import type { VadOptions } from "./questionVad";

// Turn pipeline: the browser records each question (browser VAD), the server transcribes it and
// returns the patient's whole reply as one audio file, booking every paid call in advance.
// The other pipeline (one streaming WebRTC call) is liveCall.ts.

export type TurnConnection = {
  session: SessionInfo;
  close: () => void;
};

export async function connectTurn(opts: {
  mic: MediaStream;
  params: SessionParams;
  accessCode: string;
  vad: VadOptions;
  audioEl: HTMLAudioElement;
  onEvent: (event: VoiceEvent) => void;
  onReady: () => void;
  onBudget: (budget: BudgetSnapshot) => void;
  onCutoff: () => void;
  onError: (message: string) => void;
  onPlayback: () => void;
  /** Optional: speaks a short filler if the reply takes longer than ~2 s (see filler.ts). */
  filler?: FillerScheduler;
}): Promise<TurnConnection> {
  const ctx = new AudioContext({ sampleRate: 16_000 });
  const controller = new AbortController();
  let session: SessionInfo | undefined;
  let stopCapture: (() => void) | undefined;
  let replyUrl: string | undefined;
  let submitting = false;
  const { audioEl } = opts;

  function clearAudio() {
    audioEl.pause();
    audioEl.removeAttribute("src");
    audioEl.controls = false;
    if (replyUrl) URL.revokeObjectURL(replyUrl);
    replyUrl = undefined;
  }

  function close() {
    controller.abort();
    opts.filler?.end();
    stopCapture?.();
    audioEl.removeEventListener("playing", opts.onPlayback);
    clearAudio();
    void ctx.close();
  }

  try {
    await ctx.resume();
    const interview = await createSession(opts.params, opts.accessCode);
    session = interview;
    stopCapture = await captureQuestions(ctx.createMediaStreamSource(opts.mic), {
      ...opts.vad,
      onReady: opts.onReady,
      shouldCapture: () => !submitting,
      onSpeaking(speaking) {
        if (!speaking) return;
        opts.filler?.end();
        clearAudio();
        opts.onEvent({ type: "input_audio_buffer.speech_started" });
      },
      onError: () => opts.onError("Question capture stopped. Restart the interview to try again."),
      async onQuestion(clip) {
        submitting = true;
        const item_id = clip.turnId;
        opts.onEvent({ type: "input_audio_buffer.speech_stopped", item_id });
        opts.onEvent({ type: "input_audio_buffer.committed", item_id });
        opts.filler?.begin();
        try {
          const turn = await submitQuestion(interview.sessionId, clip.turnId, clip.audio, controller.signal);
          opts.filler?.end(); // the answer is here: a filler never holds it up
          if (controller.signal.aborted) return;
          turn.events.forEach(opts.onEvent);
          opts.onBudget(turn.budget);
          if (turn.budget.cutoff || controller.signal.aborted) return;
          if (turn.error) throw new Error(turn.error);
          if (!turn.audio) return;
          const samples = Uint8Array.from(atob(turn.audio), (char) => char.charCodeAt(0));
          replyUrl = URL.createObjectURL(new Blob([samples], { type: "audio/wav" }));
          audioEl.src = replyUrl;
          void audioEl.play().catch(() => {
            if (replyUrl) audioEl.controls = true;
          });
        } catch (err) {
          opts.filler?.end();
          if (controller.signal.aborted) return;
          if (err instanceof BudgetCutoff) opts.onCutoff();
          else opts.onError(err instanceof Error ? err.message : String(err));
        } finally {
          submitting = false;
        }
      },
    });
    audioEl.addEventListener("playing", opts.onPlayback);
    return { session, close };
  } catch (err) {
    close();
    if (session) void endSession(session.sessionId);
    throw err;
  }
}
