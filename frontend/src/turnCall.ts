import { BudgetCutoff, createSession, endSession, submitQuestion, warmTurn, type BudgetSnapshot, type SessionInfo, type SessionParams, type VoiceEvent } from "./api";
import { captureQuestions } from "./questionCapture";
import { FillerScheduler, recordedFillerVoice } from "./filler";
import { PcmPlayer } from "./pcmPlayer";
import type { VadOptions } from "./questionVad";

// Turn pipeline: the browser records each question (browser VAD), the server transcribes it and
// streams the patient's reply back as PCM that plays while it is still being spoken, booking every paid call in advance.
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
  onEvent: (event: VoiceEvent) => void;
  onReady: () => void;
  onBudget: (budget: BudgetSnapshot) => void;
  onCutoff: () => void;
  onError: (message: string) => void;
  onPlayback: () => void;
  onPlaybackEnd?: () => void;
}): Promise<TurnConnection> {
  const ctx = new AudioContext({ sampleRate: 16_000 });
  const controller = new AbortController();
  let session: SessionInfo | undefined;
  let stopCapture: (() => void) | undefined;
  let filler: FillerScheduler | undefined;
  let lastTurnId: string | undefined;
  let submitting = false;
  const player = new PcmPlayer({
    onStart() {
      filler?.end();
      opts.onPlayback();
    },
    onEnd: () => opts.onPlaybackEnd?.(),
  });

  function close() {
    controller.abort();
    filler?.end();
    stopCapture?.();
    player.close();
    void ctx.close();
  }

  try {
    await ctx.resume();
    const interview = await createSession(opts.params, opts.accessCode);
    session = interview;
    const voice = recordedFillerVoice(interview.voice);
    if (voice) filler = new FillerScheduler({ voice, phrases: ["Hmm..."] });
    stopCapture = await captureQuestions(ctx.createMediaStreamSource(opts.mic), {
      ...opts.vad,
      onReady: opts.onReady,
      shouldCapture: () => !submitting,
      onSpeaking(speaking) {
        if (!speaking || submitting || controller.signal.aborted) return;
        filler?.end();
        void warmTurn(interview.sessionId);
        // A sound alone must not cut the patient off: she stops once the transcript shows real words (below).
        if (!player.playing) opts.onEvent({ type: "input_audio_buffer.speech_started" });
      },
      onError: () => opts.onError("Question capture stopped. Restart the interview to try again."),
      async onQuestion(clip) {
        if (submitting || controller.signal.aborted || clip.turnId === lastTurnId) return;
        submitting = true;
        lastTurnId = clip.turnId;
        const item_id = clip.turnId;
        opts.onEvent({ type: "input_audio_buffer.speech_stopped", item_id });
        opts.onEvent({ type: "input_audio_buffer.committed", item_id });
        if (!player.playing) {
          player.stop(); // also re-arms a player whose last reply ended (push() ignores chunks until then)
          filler?.begin();
        }
        try {
          const turn = await submitQuestion(interview.sessionId, clip.turnId, clip.audio, controller.signal, {
            audio: (pcm) => {
              if (!controller.signal.aborted) player.push(pcm);
            },
            events: (events) => {
              if (controller.signal.aborted) return;
              for (const e of events) {
                // Real words (not noise, not empty) interrupt a patient who is still talking.
                if (e.type === "conversation.item.input_audio_transcription.completed" && !e.ignored && String(e.transcript ?? "").trim()) {
                  const interrupted = player.playing;
                  player.stop(); // also re-arms the player for the new reply
                  if (interrupted) {
                    opts.onEvent({ type: "input_audio_buffer.speech_started" });
                    filler?.begin();
                  }
                }
                opts.onEvent(e);
              }
            },
          });
          player.finish();
          filler?.end();
          if (controller.signal.aborted) return;
          turn.events.forEach(opts.onEvent);
          opts.onBudget(turn.budget);
          if (turn.budget.cutoff || controller.signal.aborted) return;
          if (turn.error) throw new Error(turn.error);
        } catch (err) {
          player.stop();
          filler?.end();
          if (controller.signal.aborted) return;
          if (err instanceof BudgetCutoff) opts.onCutoff();
          else opts.onError(err instanceof Error ? err.message : String(err));
        } finally {
          submitting = false;
        }
      },
    });
    return { session, close };
  } catch (err) {
    close();
    if (session) void endSession(session.sessionId);
    throw err;
  }
}
