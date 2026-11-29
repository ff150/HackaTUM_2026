import { describe, expect, it } from "vitest";
import { calibrate, countNods, headOffset, isLeaningIn, isLooking, isTurnedAway, noseOffset, poseFromMatrix, summarize, type Calibration, type Frame } from "./bodyLanguage";

const CAL: Calibration = { yaw: 2, pitch: -5, eyesDown: 0.2, eyesSide: 0.1, size: 0.3 };

/** A frame at the calibrated pose, `t` ms into the answer, changed by `over`. */
const frame = (t: number, over: Partial<Frame> = {}): Frame => ({ t, face: true, ...CAL, ...over });

/** Frames every 125 ms (the camera's rate) with the given pitches. */
const pitches = (ps: number[]) => ps.map((p, i) => frame(i * 125, { pitch: p }));

/** A column-major 4x4 matrix turning the head by `yaw` and `pitch` degrees. */
function matrix(yawDeg: number, pitchDeg: number): number[] {
  const y = (yawDeg * Math.PI) / 180;
  const p = (pitchDeg * Math.PI) / 180;
  const ry = [[Math.cos(y), 0, Math.sin(y)], [0, 1, 0], [-Math.sin(y), 0, Math.cos(y)]];
  const rx = [[1, 0, 0], [0, Math.cos(p), -Math.sin(p)], [0, Math.sin(p), Math.cos(p)]];
  const r = ry.map((row) => [0, 1, 2].map((c) => row.reduce((sum, v, k) => sum + v * rx[k][c], 0)));
  const out = new Array(16).fill(0);
  for (let row = 0; row < 3; row++) for (let col = 0; col < 3; col++) out[col * 4 + row] = r[row][col];
  out[15] = 1;
  return out;
}

describe("poseFromMatrix", () => {
  it("reads yaw and pitch back from a rotation", () => {
    const { yaw, pitch } = poseFromMatrix(matrix(25, -10));
    expect(yaw).toBeCloseTo(25, 5);
    expect(pitch).toBeCloseTo(-10, 5);
  });
});

describe("calibrate", () => {
  it("takes the median pose of the frames with a face", () => {
    const frames = [frame(0, { yaw: 0 }), frame(1, { yaw: 4 }), frame(2, { yaw: 2 }), frame(3, { yaw: 3 }), frame(4, { yaw: 1 }), frame(5, { face: false, yaw: 90 })];
    expect(calibrate(frames)?.yaw).toBe(2);
  });

  it("waits until enough frames show a face", () => {
    expect(calibrate([frame(0), frame(1), frame(2, { face: false })])).toBeNull();
  });
});

describe("isLooking / isTurnedAway / isLeaningIn", () => {
  it("counts the calibrated pose as looking at the screen", () => {
    expect(isLooking(frame(0), CAL)).toBe(true);
  });

  it("counts head turns, eyes on the notes and no face as looking away", () => {
    expect(isLooking(frame(0, { yaw: CAL.yaw + 25 }), CAL)).toBe(false);
    expect(isLooking(frame(0, { pitch: CAL.pitch - 20 }), CAL)).toBe(false);
    expect(isLooking(frame(0, { eyesDown: 0.7 }), CAL)).toBe(false);
    expect(isLooking(frame(0, { face: false }), CAL)).toBe(false);
  });

  it("tells a clear turn to the side and leaning in", () => {
    expect(isTurnedAway(frame(0, { yaw: CAL.yaw - 40 }), CAL)).toBe(true);
    expect(isTurnedAway(frame(0, { yaw: CAL.yaw + 25 }), CAL)).toBe(false);
    expect(isLeaningIn(frame(0, { size: 0.36 }), CAL)).toBe(true);
    expect(isLeaningIn(frame(0, { size: 0.31 }), CAL)).toBe(false);
  });
});

describe("countNods", () => {
  it("counts a quick dip and return, in either direction", () => {
    expect(countNods(pitches([-5, -5, 3, -5, -5, -13, -5, -5]), CAL)).toBe(2);
  });

  it("ignores a slow change of posture and a long look down at the notes", () => {
    expect(countNods(pitches([-5, -7, -9, -11, -13, -15, -17, -19]), CAL)).toBe(0);
    expect(countNods(pitches([-5, -5, -20, -20, -20, -20, -20, -20, -20, -20, -20, -5]), CAL)).toBe(0);
  });

  it("ignores pitch changes while the head is turned away", () => {
    const frames = pitches([-5, -5, 3, -5]).map((f) => ({ ...f, yaw: CAL.yaw + 30 }));
    expect(countNods(frames, CAL)).toBe(0);
  });
});

describe("summarize", () => {
  it("weighs each frame by the time until the next one", () => {
    // 2 s in all: 1.5 s looking, then 0.5 s turned away
    const frames = [frame(0), frame(500), frame(1000), frame(1500, { yaw: CAL.yaw + 40 }), frame(2000)];
    expect(summarize(frames, CAL)).toEqual({ seconds: 2, looking: 0.75, turned_away_s: 0.5, nods: 0, leaning: 0 });
  });

  it("caps a long gap between frames (the tab was hidden)", () => {
    expect(summarize([frame(0), frame(10_000), frame(10_500)], CAL).seconds).toBe(1);
  });
});

describe("tracking overlay helpers", () => {
  it("places the nose relative to the face centre, in face widths", () => {
    const off = noseOffset({ x: 0.55, y: 0.6 }, { x: 0.4, y: 0.5 }, { x: 0.6, y: 0.5 });
    expect(off.x).toBeCloseTo(0.25, 9);
    expect(off.y).toBeCloseTo(0.5, 9);
  });

  it("learns the nose position at calibration only when every frame has it", () => {
    const withNose = [0, 1, 2, 3, 4].map((t) => frame(t, { nose: { x: 0.01 * t, y: 0.3 } }));
    expect(calibrate(withNose)?.nose?.x).toBeCloseTo(0.02, 9);
    expect(calibrate([...withNose, frame(5)])?.nose).toBeUndefined();
  });

  it("says how far the head is from the calibrated pose, either way", () => {
    expect(headOffset(frame(0, { yaw: CAL.yaw - 12.4, pitch: CAL.pitch + 4.6 }), CAL)).toEqual({ turn: 12, tilt: 5 });
  });
});
