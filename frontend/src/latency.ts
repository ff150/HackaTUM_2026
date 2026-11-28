// Reply latency at the ear: from the moment the student stopped talking (local mic level)
// to the moment the patient's audio becomes audible. Server timestamps understate this,
// because audio streams faster than it plays.

export type LatencySample = {
  ms: number;
  /** "mic": end of speech from the local mic level. "vad-estimate": the mic's end of speech
   *  didn't fit the server's timing (room noise, a cough, too quiet), so end of speech =
   *  speech_stopped arrival − silence_duration_ms (slightly under-counts the network delay). */
  source: "mic" | "vad-estimate";
  at: number;
};

// The server sends speech_stopped about silence_duration_ms (+ network) after speech ended,
// so the mic's last voiced moment must fall in this window around (arrival − silenceMs).
const WINDOW_BEFORE_MS = 700;
const WINDOW_AFTER_MS = 100;
const MIN_VOICED_TICKS = 3; // ~30 ms above threshold: ignores clicks

export type LatencyOptions = {
  startedAt: number;
  silenceMs: number;
  calibrationMs?: number;
  minMicThreshold?: number;
  remoteThreshold?: number;
};

/** Pure logic, fed with RMS levels; EarLatency below wires it to Web Audio. */
export class LatencyLogic {
  micThreshold: number;
  private floor: number[] = [];
  private calibrated = false;
  private lastMicVoice = -Infinity;
  private voicedTicks = 0;
  private turnEnd: number | null = null;
  private turnSource: LatencySample["source"] = "mic";
  private readonly o: Required<LatencyOptions>;

  constructor(opts: LatencyOptions) {
    this.o = { calibrationMs: 1000, minMicThreshold: 0.01, remoteThreshold: 0.01, ...opts };
    this.micThreshold = 0.02; // until calibrated
  }

  tick(now: number, micRms: number, remoteRms: number): LatencySample | null {
    if (!this.calibrated) {
      if (now - this.o.startedAt < this.o.calibrationMs) this.floor.push(micRms);
      else this.finishCalibration();
    }
    if (micRms > this.micThreshold) {
      this.voicedTicks += 1;
      if (this.voicedTicks >= MIN_VOICED_TICKS) this.lastMicVoice = now;
    } else {
      this.voicedTicks = 0;
    }
    if (this.turnEnd !== null && remoteRms > this.o.remoteThreshold) {
      const sample = { ms: Math.round(now - this.turnEnd), source: this.turnSource, at: now };
      this.turnEnd = null;
      return sample;
    }
    return null;
  }

  speechStarted(_now: number) {
    this.turnEnd = null; // the student is (still) talking
  }

  speechStopped(now: number) {
    const expected = now - this.o.silenceMs;
    const mic = this.lastMicVoice;
    if (mic >= expected - WINDOW_BEFORE_MS && mic <= expected + WINDOW_AFTER_MS) {
      this.turnEnd = mic;
      this.turnSource = "mic";
    } else {
      this.turnEnd = expected;
      this.turnSource = "vad-estimate";
    }
  }

  private finishCalibration() {
    this.calibrated = true;
    if (this.floor.length === 0) return;
    const sorted = [...this.floor].sort((a, b) => a - b);
    const median = sorted[Math.floor(sorted.length / 2)];
    this.micThreshold = Math.max(this.o.minMicThreshold, median * 3);
  }
}

function rms(analyser: AnalyserNode, buf: Float32Array): number {
  analyser.getFloatTimeDomainData(buf);
  let sum = 0;
  for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
  return Math.sqrt(sum / buf.length);
}

export class EarLatency {
  private ctx = new AudioContext();
  private mic: AnalyserNode;
  private remote: AnalyserNode | null = null; // live pipeline: the patient's WebRTC stream
  private buf = new Float32Array(1024);
  private timer: number;
  private logic: LatencyLogic;

  constructor(micStream: MediaStream, private opts: { silenceMs: number; onSample: (s: LatencySample) => void }) {
    this.logic = new LatencyLogic({ startedAt: performance.now(), silenceMs: opts.silenceMs });
    this.mic = this.ctx.createAnalyser();
    this.mic.fftSize = 1024;
    this.ctx.createMediaStreamSource(micStream).connect(this.mic);
    this.timer = window.setInterval(() => {
      const sample = this.logic.tick(performance.now(), rms(this.mic, this.buf), this.remote ? rms(this.remote, this.buf) : 0);
      if (sample) this.opts.onSample(sample);
    }, 10);
  }

  resume() {
    return this.ctx.resume(); // must follow a user click
  }

  speechStarted() {
    this.logic.speechStarted(performance.now());
  }

  speechStopped() {
    this.logic.speechStopped(performance.now());
  }

  /** Live pipeline. Chrome only feeds a remote WebRTC stream into Web Audio if it also plays in an <audio> element. */
  attachRemote(stream: MediaStream) {
    this.remote = this.ctx.createAnalyser();
    this.remote.fftSize = 1024;
    this.ctx.createMediaStreamSource(stream).connect(this.remote);
  }

  /** Turn pipeline: the reply file started playing. */
  playbackStarted() {
    const sample = this.logic.tick(performance.now(), 0, 1);
    if (sample) this.opts.onSample(sample);
  }

  get micThreshold() {
    return this.logic.micThreshold;
  }

  stop() {
    clearInterval(this.timer);
    void this.ctx.close();
  }
}

/** Nearest-rank percentile. With fewer than 20 samples p95 is simply the slowest turn. */
export function percentile(xs: number[], p: number): number | null {
  if (xs.length === 0) return null;
  const s = [...xs].sort((a, b) => a - b);
  const rank = Math.ceil((p / 100) * s.length);
  return s[Math.min(s.length - 1, Math.max(0, rank - 1))];
}
