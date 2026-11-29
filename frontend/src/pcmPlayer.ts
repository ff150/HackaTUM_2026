// Plays the turn pipeline's streamed reply: 24 kHz 16-bit mono PCM chunks, scheduled back to back as they arrive,
// so the patient starts speaking at the first chunk instead of after the whole file.

const RATE = 24_000;
const LEAD_S = 0.05; // a little head start, so the first chunks do not underrun

export class PcmPlayer {
  private ctx = new AudioContext({ sampleRate: RATE }); // made with the player, inside the click that starts the call
  private nextAt = 0;
  private firstAt = 0;
  private sources = new Set<AudioBufferSourceNode>();
  private started = false;
  private done = false;
  private ended = false;

  constructor(private cb: { onStart: () => void; onEnd: () => void }) {
    void this.ctx.resume();
  }

  /** `pcm` must hold whole samples (the server sends them that way). */
  push(pcm: Uint8Array) {
    if (this.ended || pcm.byteLength < 2) return;
    const ctx = this.ctx;
    void ctx.resume();
    const view = new DataView(pcm.buffer, pcm.byteOffset, pcm.byteLength - (pcm.byteLength % 2));
    const buffer = ctx.createBuffer(1, view.byteLength / 2, RATE);
    const samples = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    this.nextAt = Math.max(this.nextAt, ctx.currentTime + LEAD_S);
    if (!this.started) this.firstAt = this.nextAt;
    source.start(this.nextAt);
    this.nextAt += buffer.duration;
    this.sources.add(source);
    source.onended = () => {
      this.sources.delete(source);
      this.maybeEnd();
    };
    if (!this.started) {
      this.started = true;
      this.cb.onStart();
    }
  }

  /** No more chunks will come. */
  finish() {
    this.done = true;
    this.maybeEnd();
  }

  /** How much of the reply has been heard so far (ms). */
  playedMs() {
    if (!this.started) return 0;
    return Math.max(0, Math.min(this.ctx.currentTime, this.nextAt) - this.firstAt) * 1000;
  }

  /** Cut the reply off (the student talks, or the interview ends). */
  stop() {
    for (const source of this.sources) {
      source.onended = null;
      try {
        source.stop();
      } catch {
        // already stopped
      }
    }
    this.sources.clear();
    this.done = true;
    this.maybeEnd();
    this.reset();
  }

  /** Ready for the next reply. */
  reset() {
    this.nextAt = 0;
    this.started = false;
    this.done = false;
    this.ended = false;
  }

  close() {
    this.stop();
    this.ended = true;
    void this.ctx.close();
  }

  get playing() {
    return this.started && !this.ended;
  }

  private maybeEnd() {
    if (!this.done || this.sources.size || !this.started || this.ended) return;
    this.ended = true;
    this.cb.onEnd();
  }
}
