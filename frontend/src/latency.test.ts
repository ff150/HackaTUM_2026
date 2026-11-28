import { describe, expect, it } from "vitest";
import { LatencyLogic, percentile } from "./latency";

function run(logic: LatencyLogic, from: number, to: number, mic: number, remote: number) {
  const out = [];
  for (let t = from; t < to; t += 10) {
    const s = logic.tick(t, mic, remote);
    if (s) out.push(s);
  }
  return out;
}

describe("LatencyLogic", () => {
  it("measures from the student's last voiced moment to the patient's first audible audio", () => {
    const l = new LatencyLogic({ startedAt: 0, silenceMs: 500 });
    run(l, 0, 1010, 0.002, 0); // calibration: quiet room (finishes on the first tick at 1000 ms)
    expect(l.micThreshold).toBeCloseTo(0.01); // max(min 0.01, 3 × 0.002)
    l.speechStarted(1300);
    run(l, 1010, 2000, 0.1, 0); // student talks until 2000
    run(l, 2000, 2600, 0.002, 0); // silence; server decides end of turn
    l.speechStopped(2600);
    expect(run(l, 2600, 3000, 0.002, 0)).toEqual([]);
    const [s] = run(l, 3000, 3100, 0.002, 0.2); // patient audible at 3000
    expect(s.source).toBe("mic");
    expect(s.ms).toBe(3000 - 1990);
  });

  it("constant room noise above the threshold falls back to the VAD estimate (not a fake 'mic' value)", () => {
    const l = new LatencyLogic({ startedAt: 0, silenceMs: 500 });
    run(l, 0, 1010, 0.002, 0); // quiet while connecting
    l.speechStarted(1500);
    run(l, 1010, 3000, 0.05, 0); // the venue got loud: the mic never goes quiet
    l.speechStopped(3000);
    const [s] = run(l, 3500, 3510, 0.05, 0.2);
    expect(s.source).toBe("vad-estimate");
    expect(s.ms).toBe(3500 - (3000 - 500));
  });

  it("a cough long before quiet speech is not taken as the end of speech", () => {
    const l = new LatencyLogic({ startedAt: 0, silenceMs: 500 });
    run(l, 0, 1010, 0.002, 0);
    run(l, 2000, 2100, 0.2, 0); // cough
    l.speechStarted(2200);
    run(l, 2100, 6000, 0.005, 0); // quiet speech below the threshold
    l.speechStopped(6000);
    const [s] = run(l, 6800, 6810, 0.002, 0.2);
    expect(s.source).toBe("vad-estimate");
  });

  it("ignores a single click", () => {
    const l = new LatencyLogic({ startedAt: 0, silenceMs: 500 });
    run(l, 0, 1010, 0.002, 0);
    l.tick(4990, 0.5, 0); // one 10 ms click right where speech should end
    l.speechStopped(5500);
    const [s] = run(l, 6000, 6010, 0.002, 0.2);
    expect(s.source).toBe("vad-estimate");
  });

  it("a noisy room raises the mic threshold", () => {
    const l = new LatencyLogic({ startedAt: 0, silenceMs: 500 });
    run(l, 0, 1010, 0.02, 0);
    expect(l.micThreshold).toBeCloseTo(0.06);
  });

  it("speech_started cancels a pending measurement (the student kept talking)", () => {
    const l = new LatencyLogic({ startedAt: 0, silenceMs: 500 });
    run(l, 0, 1000, 0.002, 0);
    l.speechStarted(1000);
    run(l, 1000, 1500, 0.1, 0);
    l.speechStopped(2000);
    l.speechStarted(2100);
    expect(run(l, 2100, 2300, 0.002, 0.2)).toEqual([]);
  });

  it("falls back to a VAD estimate when the mic never crossed the threshold", () => {
    const l = new LatencyLogic({ startedAt: 0, silenceMs: 500 });
    run(l, 0, 1000, 0.002, 0);
    l.speechStarted(5000);
    run(l, 5000, 6000, 0.005, 0); // too quiet for the local threshold
    l.speechStopped(6000);
    const [s] = run(l, 6800, 6810, 0.002, 0.2);
    expect(s.source).toBe("vad-estimate");
    expect(s.ms).toBe(6800 - (6000 - 500));
  });
});

describe("percentile", () => {
  it("nearest rank", () => {
    const xs = [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000];
    expect(percentile(xs, 50)).toBe(500);
    expect(percentile(xs, 95)).toBe(1000);
    expect(percentile([], 50)).toBeNull();
    expect(percentile([42], 95)).toBe(42);
  });
});
