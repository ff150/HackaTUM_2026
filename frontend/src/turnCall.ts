import { BudgetCutoff, createSession, endSession, submitQuestion, warmTurn, type BudgetSnapshot, type SessionInfo, type SessionParams, type VoiceEvent } from "./api";
import { captureQuestions, type QuestionClip } from "./questionCapture";
import { FillerScheduler, recordedFillerVoice } from "./filler";
import { PcmPlayer } from "./pcmPlayer";
import type { VadOptions } from "./questionVad";

// Turn pipeline: the browser records each question (browser VAD), the server transcribes it and
// streams the patient's reply back as PCM that plays while it is still being spoken, booking every paid call in advance.
// The other pipeline (one streaming WebRTC call) is liveCall.ts.

// Speaking over the patient: a sound this many times louder than the voice threshold, held this many
// 20 ms frames (160 ms), stops her at once, without waiting for the transcript (which follows and decides
// nothing more). Quieter sounds still need real words in the transcript to stop her.
const LOUD_FACTOR = 2.5;
const LOUD_FRAMES = 8;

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
  let muted = false; // the student talked over the reply: drop the chunks still streaming in
  let loudAbove = Infinity; // set once the room is measured
  let loudRun = 0;
  let heardAtCut = 0; // how much of her reply had played when the student started talking over it (ms)
  const markCut = () => {
    if (player.playing && !heardAtCut) heardAtCut = player.playedMs();
  };
  let queued: QuestionClip | undefined; // a question asked over a reply, sent when the server is free again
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
    async function ask(clip: QuestionClip) {
      muted = false;
      const heardMs = heardAtCut;
      heardAtCut = 0;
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
            if (!controller.signal.aborted && !muted) player.push(pcm);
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
        }, heardMs);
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
        const next = queued;
        queued = undefined;
        if (next && !controller.signal.aborted) void ask(next);
      }
    }

    stopCapture = await captureQuestions(ctx.createMediaStreamSource(opts.mic), {
      ...opts.vad,
      onReady(threshold) {
        loudAbove = threshold * LOUD_FACTOR;
        opts.onReady();
      },
      // The detector also listens while the reply streams and plays, so a question asked over her is recorded from its first word.
      shouldCapture: () => !controller.signal.aborted,
      onLevel(rms) {
        if (!player.playing || muted) {
          loudRun = 0;
          return;
        }
        loudRun = rms > loudAbove ? loudRun + 1 : 0;
        if (loudRun < LOUD_FRAMES) return;
        loudRun = 0;
        muted = true;
        markCut();
        player.stop();
        opts.onEvent({ type: "input_audio_buffer.speech_started" });
      },
      onSpeaking(speaking) {
        if (speaking) markCut();
        if (!speaking || submitting || controller.signal.aborted) return;
        filler?.end();
        void warmTurn(interview.sessionId);
        // A sound alone must not cut the patient off: she stops once the transcript shows real words (or the sound is loud, above).
        if (!player.playing) opts.onEvent({ type: "input_audio_buffer.speech_started" });
      },
      onError: () => opts.onError("Question capture stopped. Restart the interview to try again."),
      onQuestion(clip) {
        if (controller.signal.aborted || clip.turnId === lastTurnId) return;
        if (submitting) {
          if (muted) queued = clip; // she was cut off by this question; it goes once the server finishes her reply
          return;
        }
        void ask(clip);
      },
    });
    return { session, close };
  } catch (err) {
    close();
    if (session) void endSession(session.sessionId);
    throw err;
  }
}
