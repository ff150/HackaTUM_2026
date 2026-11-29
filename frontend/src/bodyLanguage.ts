// Body language from the optional camera, as plain numbers (camera.ts feeds the frames in).
// Only gaze and head movement, each compared with how the student sat while looking at the screen at the
// start (calibration), so the camera's position doesn't matter. No video leaves the browser, and nothing
// here judges the student's feelings (EU AI Act Art. 5(1)(f)). All limits are first guesses: tune them.

/** One camera frame, reduced to what the body-language rules need. */
export type Frame = {
  t: number; // ms
  face: boolean; // false: no face in the picture (left the seat, looked far away)
  yaw: number; // head turned left/right, degrees
  pitch: number; // head tilted up/down, degrees
  eyesDown: number; // 0-1: eyes looking down (taking notes)
  eyesSide: number; // 0-1: eyes looking to the side
  size: number; // face width in the picture: grows when the student leans in
  nose?: Point; // nose tip relative to the face centre, in face widths (only for the tracking overlay)
};

export type Point = { x: number; y: number };

/** How the student sat while looking at the screen. */
export type Calibration = Omit<Frame, "t" | "face">;

/** What the camera saw during one patient answer; the shape POST /api/session/{id}/nonverbal takes. */
export type NonverbalReport = {
  seconds: number;
  looking: number; // share of the answer spent looking at the screen
  turned_away_s: number;
  nods: number;
  leaning: number; // share of the answer spent leaning in
};

export const LIMITS = {
  awayYaw: 20, // degrees off the calibrated pose that no longer look at the screen
  awayPitch: 15,
  turnedYaw: 35, // head clearly turned to the side
  eyesDown: 0.35, // more than at calibration
  eyesSide: 0.4,
  leanIn: 1.15, // face this much wider than at calibration
  nodDeg: 6, // a nod moves the head at least this far...
  nodBackDeg: 2.5, // ...and comes back this close...
  nodMaxMs: 1000, // ...within this time (longer: a new posture, not a nod)
  nodGapMs: 300, // two nods at least this far apart
  maxFrameMs: 500, // a frame never stands for more than this (the tab was hidden)
  minCalibrationFrames: 5,
};

const toDeg = (rad: number) => (rad * 180) / Math.PI;

/** Read yaw and pitch from MediaPipe's facial transformation matrix (4x4, column-major). */
export function poseFromMatrix(data: ArrayLike<number>): { yaw: number; pitch: number } {
  const r = (row: number, col: number) => data[col * 4 + row];
  const yaw = toDeg(Math.asin(Math.max(-1, Math.min(1, -r(2, 0)))));
  const pitch = toDeg(Math.atan2(r(2, 1), r(2, 2)));
  return { yaw, pitch };
}

const median = (xs: number[]) => {
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

/** Learn how the student sits while looking at the screen; null until enough frames show a face. */
export function calibrate(frames: Frame[]): Calibration | null {
  const faces = frames.filter((f) => f.face);
  if (faces.length < LIMITS.minCalibrationFrames) return null;
  return {
    yaw: median(faces.map((f) => f.yaw)),
    pitch: median(faces.map((f) => f.pitch)),
    eyesDown: median(faces.map((f) => f.eyesDown)),
    eyesSide: median(faces.map((f) => f.eyesSide)),
    size: median(faces.map((f) => f.size)),
    nose: faces.every((f) => f.nose)
      ? { x: median(faces.map((f) => f.nose!.x)), y: median(faces.map((f) => f.nose!.y)) }
      : undefined,
  };
}

/** Place the nose tip relative to the face centre, in face widths: it moves when the head turns or tilts. */
export function noseOffset(nose: Point, left: Point, right: Point): Point {
  const width = Math.hypot(right.x - left.x, right.y - left.y) || 1;
  return { x: (nose.x - (left.x + right.x) / 2) / width, y: (nose.y - (left.y + right.y) / 2) / width };
}

/** Say how far the head is from the calibrated pose, in whole degrees, for the live tracking line. */
export function headOffset(f: Frame, c: Calibration): { turn: number; tilt: number } {
  return { turn: Math.round(Math.abs(f.yaw - c.yaw)), tilt: Math.round(Math.abs(f.pitch - c.pitch)) };
}

/** Tell whether the student looks at the screen, where the patient is. */
export function isLooking(f: Frame, c: Calibration): boolean {
  if (!f.face) return false;
  return (
    Math.abs(f.yaw - c.yaw) <= LIMITS.awayYaw &&
    Math.abs(f.pitch - c.pitch) <= LIMITS.awayPitch &&
    f.eyesDown - c.eyesDown <= LIMITS.eyesDown &&
    f.eyesSide - c.eyesSide <= LIMITS.eyesSide
  );
}

/** Tell whether the head is clearly turned to the side, away from the patient. */
export function isTurnedAway(f: Frame, c: Calibration): boolean {
  return f.face && Math.abs(f.yaw - c.yaw) >= LIMITS.turnedYaw;
}

/** Tell whether the student leans towards the screen. */
export function isLeaningIn(f: Frame, c: Calibration): boolean {
  return f.face && c.size > 0 && f.size / c.size >= LIMITS.leanIn;
}

/** Count nods: the head dips (up or down) and comes back quickly, while still facing the screen. */
export function countNods(frames: Frame[], c: Calibration): number {
  let nods = 0;
  let ref: number | null = null; // the head's resting pitch, following slow posture changes
  let start: number | null = null; // when the current dip began
  let lastNod = -Infinity;
  for (const f of frames) {
    if (!f.face || Math.abs(f.yaw - c.yaw) > LIMITS.awayYaw) {
      start = null;
      continue;
    }
    if (ref === null) {
      ref = f.pitch;
      continue;
    }
    const off = Math.abs(f.pitch - ref);
    if (start === null) {
      if (off >= LIMITS.nodDeg) start = f.t;
      else ref = ref * 0.7 + f.pitch * 0.3;
    } else if (off <= LIMITS.nodBackDeg) {
      if (f.t - start <= LIMITS.nodMaxMs && f.t - lastNod >= LIMITS.nodGapMs) {
        nods += 1;
        lastNod = f.t;
      }
      start = null;
    } else if (f.t - start > LIMITS.nodMaxMs) {
      start = null; // a new posture (notes, leaning back): rest there
      ref = f.pitch;
    }
  }
  return nods;
}

/** Sum up one patient answer; each frame counts until the next one. */
export function summarize(frames: Frame[], c: Calibration): NonverbalReport {
  let total = 0;
  let looking = 0;
  let turned = 0;
  let leaning = 0;
  frames.forEach((f, i) => {
    const next = frames[i + 1];
    const dt = next ? Math.min(Math.max(next.t - f.t, 0), LIMITS.maxFrameMs) : 0;
    total += dt;
    if (isLooking(f, c)) looking += dt;
    if (isTurnedAway(f, c)) turned += dt;
    if (isLeaningIn(f, c)) leaning += dt;
  });
  const share = (ms: number) => (total > 0 ? Math.round((ms / total) * 100) / 100 : 0);
  return {
    seconds: Math.round(total / 100) / 10,
    looking: share(looking),
    turned_away_s: Math.round(turned / 100) / 10,
    nods: countNods(frames, c),
    leaning: share(leaning),
  };
}

/** Pick a blendshape score by name (MediaPipe's face blendshapes), 0 when missing. */
export function blendshape(categories: { categoryName: string; score: number }[], name: string): number {
  return categories.find((cat) => cat.categoryName === name)?.score ?? 0;
}
