// Filler utterances ("Hmm...", "Let me see...") for a patient who needs a moment to answer.
//
// Pipeline-agnostic: call begin() when the student's question is sent off and end() the moment
// the real answer is available (or the student speaks again). The scheduler only decides *when*
// to say a filler and *which*; a FillerVoice plays audio recorded in the patient's voice.

/** Say something short. stop() must cut it off at once and be safe to call after it ended. */
export interface FillerVoice {
  speak(text: string): { stop(): void };
}

/** Patient-like, short, no assistant phrasing. Kept free of "good question"-style praise. */
export const FILLER_PHRASES = [
  "Hmm...",
  "Well...",
  "Let me see...",
  "Um, let me think...",
  "Hmm, let me think...",
  "Uh... how do I say this...",
  "Oh... let me think.",
  "Er, let me see...",
];

export const FILLER_DELAY_MS = 2000;

export type FillerOptions = {
  voice: FillerVoice;
  delayMs?: number;
  phrases?: string[];
  random?: () => number;
  /** Injectable for tests. */
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
};

/** Picks a phrase other than the last one(s), cycling through the pool before repeating. */
export class PhrasePicker {
  private bag: string[] = [];
  private last: string | null = null;
  constructor(private phrases: string[], private random: () => number) {}

  next(): string {
    if (this.bag.length === 0) {
      this.bag = [...this.phrases];
      // shuffle (Fisher-Yates)
      for (let i = this.bag.length - 1; i > 0; i--) {
        const j = Math.floor(this.random() * (i + 1));
        [this.bag[i], this.bag[j]] = [this.bag[j], this.bag[i]];
      }
      // never start a new round with the phrase that ended the last one
      if (this.bag.length > 1 && this.bag[this.bag.length - 1] === this.last) {
        [this.bag[0], this.bag[this.bag.length - 1]] = [this.bag[this.bag.length - 1], this.bag[0]];
      }
    }
    this.last = this.bag.pop() as string;
    return this.last;
  }
}

export class FillerScheduler {
  private timer: unknown = null;
  private playing: { stop(): void } | null = null;
  private picker: PhrasePicker;
  private readonly delayMs: number;
  private readonly setTimer: (fn: () => void, ms: number) => unknown;
  private readonly clearTimer: (handle: unknown) => void;
  /** Bumped on every begin/end so a stale timer can never speak. */
  private generation = 0;

  constructor(private o: FillerOptions) {
    this.picker = new PhrasePicker(o.phrases ?? FILLER_PHRASES, o.random ?? Math.random);
    this.delayMs = o.delayMs ?? FILLER_DELAY_MS;
    this.setTimer = o.setTimer ?? ((fn, ms) => window.setTimeout(fn, ms));
    this.clearTimer = o.clearTimer ?? ((h) => window.clearTimeout(h as number));
  }

  /** The question is on its way. A filler follows only if the answer takes longer than delayMs. */
  begin(): void {
    this.end();
    const gen = this.generation;
    this.timer = this.setTimer(() => {
      if (gen !== this.generation) return;
      this.timer = null;
      this.playing = this.o.voice.speak(this.picker.next());
    }, this.delayMs);
  }

  /** The answer is available (or the turn was abandoned): cancel a pending filler, cut off a playing one. */
  end(): void {
    this.generation += 1;
    if (this.timer !== null) this.clearTimer(this.timer);
    this.timer = null;
    const playing = this.playing;
    this.playing = null;
    playing?.stop();
  }
}

const voiceClips = import.meta.glob<string>("./filler-audio/*.wav", { eager: true, query: "?url", import: "default" });

/** Only use an existing clip for the voice the server selected for this interview. */
export function recordedFillerVoice(voice?: string): FillerVoice | null {
  const src = voiceClips[`./filler-audio/${voice}.wav`];
  if (!src || typeof Audio === "undefined") return null;
  const audio = new Audio(src);
  audio.preload = "auto";
  return {
    speak() {
      audio.currentTime = 0;
      void audio.play().catch(() => undefined);
      return { stop: () => audio.pause() };
    },
  };
}
