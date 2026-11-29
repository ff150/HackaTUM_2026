import processorUrl from "./questionPcm.worklet.js?url&no-inline";
import { FRAME_MS, QuestionVad, type QuestionEnd, type VadOptions } from "./questionVad";

export type QuestionClip = {
  turnId: string;
  audio: Blob;
  durationMs: number;
  endedBy: QuestionEnd;
};

export function encodeWav(frames: Float32Array[], sampleRate: number): Blob {
  const dataBytes = frames.reduce((count, frame) => count + frame.length * 2, 0);
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);
  const bytes = new Uint8Array(buffer);
  bytes.set([82, 73, 70, 70], 0); // RIFF
  view.setUint32(4, 36 + dataBytes, true);
  bytes.set([87, 65, 86, 69, 102, 109, 116, 32], 8); // WAVEfmt
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  bytes.set([100, 97, 116, 97], 36); // data
  view.setUint32(40, dataBytes, true);

  let offset = 44;
  for (const frame of frames) {
    for (const sample of frame) {
      const clipped = Math.max(-1, Math.min(1, sample));
      view.setInt16(offset, Math.round(clipped * (clipped < 0 ? 32768 : 32767)), true);
      offset += 2;
    }
  }
  return new Blob([buffer], { type: "audio/wav" });
}

/** Attaches capture to an existing microphone. The caller owns the stream and context. */
export async function captureQuestions(
  source: MediaStreamAudioSourceNode,
  opts: VadOptions & {
    onReady: (threshold: number) => void; // the voice threshold the room measurement produced
    onQuestion: (clip: QuestionClip) => void;
    onSpeaking: (speaking: boolean) => void;
    onError: () => void;
    shouldCapture?: () => boolean;
    onLevel?: (rms: number) => void; // every 20 ms frame, also while shouldCapture says no
  },
): Promise<() => void> {
  const ctx = source.context as AudioContext;
  if (!ctx.audioWorklet) throw new Error("Question capture needs a secure page and AudioWorklet support.");
  await ctx.audioWorklet.addModule(processorUrl);
  const frameSamples = Math.floor((ctx.sampleRate * FRAME_MS) / 1000);
  const node = new AudioWorkletNode(ctx, "question-pcm", {
    channelCount: 1,
    channelCountMode: "explicit",
    processorOptions: { frameSamples },
  });
  const vad = new QuestionVad(opts);
  node.port.onmessage = ({ data }: MessageEvent<Float32Array>) => {
    if (opts.onLevel) {
      let energy = 0;
      for (const sample of data) energy += sample * sample;
      opts.onLevel(Math.sqrt(energy / data.length));
    }
    if (opts.shouldCapture?.() === false) return;
    const wasReady = vad.ready;
    const wasSpeaking = vad.speaking;
    const question = vad.push(data);
    if (!wasReady && vad.ready) opts.onReady(vad.levelThreshold);
    if (wasSpeaking !== vad.speaking) opts.onSpeaking(vad.speaking);
    if (question) {
      opts.onQuestion({
        turnId: crypto.randomUUID(),
        audio: encodeWav(question.frames, ctx.sampleRate),
        durationMs: (question.frames.length * frameSamples * 1000) / ctx.sampleRate,
        endedBy: question.endedBy,
      });
    }
  };
  node.onprocessorerror = opts.onError;
  source.connect(node).connect(ctx.destination); // The processor outputs only silence; the mic isn't played back.
  return () => {
    node.port.onmessage = null;
    node.port.close();
    node.onprocessorerror = null;
    source.disconnect(node);
    node.disconnect();
  };
}
