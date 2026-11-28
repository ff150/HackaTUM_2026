export const FRAME_MS = 20;
export const MAX_QUESTION_MS = 30_000;
export const ROOM_CALIBRATION_MS = 300;

// 120 ms of sound above the threshold starts a question: clicks, knocks and a chair creak are shorter.
const ONSET_FRAMES = 6;
const TAIL_FRAMES = 100 / FRAME_MS;
const MAX_FRAMES = MAX_QUESTION_MS / FRAME_MS;
const CALIBRATION_FRAMES = ROOM_CALIBRATION_MS / FRAME_MS;

export type QuestionEnd = "silence" | "limit";
export type VadOptions = {
  silenceMs?: number;
  prefixMs?: number;
  threshold?: number;
};

/** Level-based VAD over contiguous 20 ms mono PCM frames. */
export class QuestionVad {
  private readonly silenceFrames: number;
  private readonly prefixFrames: number;
  private readonly thresholdSetting: number;
  private threshold = 0.01;
  private roomLevels: number[] = [];
  private preRoll: Float32Array[] = [];
  private question: Float32Array[] | null = null;
  private consecutiveVoice = 0;
  private consecutiveQuiet = 0;
  private waitForQuiet = false;

  constructor({
    silenceMs = 800,
    prefixMs = 300,
    threshold = 0.8,
  }: VadOptions = {}) {
    this.silenceFrames = Math.max(TAIL_FRAMES, Math.ceil(silenceMs / FRAME_MS));
    this.prefixFrames = Math.min(
      MAX_FRAMES - 1,
      Math.max(0, Math.floor(prefixMs / FRAME_MS)) + ONSET_FRAMES,
    );
    this.thresholdSetting = threshold;
  }

  get speaking() {
    return this.question !== null;
  }

  get ready() {
    return this.roomLevels.length === CALIBRATION_FRAMES;
  }

  /** The level (RMS) a sound must pass to count as voice; set once the room is measured. */
  get levelThreshold() {
    return this.threshold;
  }

  push(
    frame: Float32Array,
  ): { frames: Float32Array[]; endedBy: QuestionEnd } | null {
    let energy = 0;
    for (const sample of frame) energy += sample * sample;
    const level = Math.sqrt(energy / frame.length);
    if (!this.ready) {
      this.roomLevels.push(level);
      if (this.ready) {
        this.roomLevels.sort((a, b) => a - b);
        const floor = this.roomLevels[Math.floor(CALIBRATION_FRAMES / 4)];
        // VAD_THRESHOLD 0.9: at least -34 dB, and 4.6x (+13 dB) above the measured room noise.
        // (Was -40 dB and 3x: background voices and typing still started questions.)
        this.threshold = Math.max(
          0.006 + 0.015 * this.thresholdSetting,
          floor * (1 + 4 * this.thresholdSetting),
        );
      }
      return null;
    }

    const voiced = level > this.threshold;
    this.consecutiveQuiet = voiced ? 0 : this.consecutiveQuiet + 1;
    if (this.waitForQuiet) {
      // A single long question must not produce another clip until the student pauses.
      if (this.consecutiveQuiet >= this.silenceFrames)
        this.waitForQuiet = false;
      return null;
    }

    if (!this.question) {
      this.preRoll.push(frame);
      if (this.preRoll.length > this.prefixFrames) this.preRoll.shift();
      this.consecutiveVoice = voiced ? this.consecutiveVoice + 1 : 0;
      if (this.consecutiveVoice === ONSET_FRAMES) {
        this.question = this.preRoll;
        this.preRoll = [];
      }
      return null;
    }

    this.question.push(frame);
    const quiet = this.consecutiveQuiet >= this.silenceFrames;
    if (!quiet && this.question.length < MAX_FRAMES) return null;

    const frames = this.question;
    this.question = null;
    this.consecutiveVoice = 0;
    this.waitForQuiet = !quiet;
    const trim = Math.max(0, this.consecutiveQuiet - TAIL_FRAMES);
    if (trim > 0) {
      const retained = Math.min(trim, this.prefixFrames - ONSET_FRAMES);
      if (quiet && retained > 0) this.preRoll = frames.slice(-retained);
      frames.length -= trim;
    }
    return { frames, endedBy: quiet ? "silence" : "limit" };
  }
}
