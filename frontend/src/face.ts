// The patient's face: brows, eyes and mouth from the mood engine (backend/app/mood.py), shown the way
// this persona shows feelings. The downplayer hides the worry until the mask slips, the joker keeps
// smiling, the polite one frowns less. Plain numbers here; PatientFace.tsx draws them.

export type FaceMood = { anxiety: number; irritation: number; opened: boolean };
export type FaceStyles = { anxiety: string; irritation: string }; // mood.py expression_of

/** Where the features sit: offsets in the face's own units (viewBox 0 0 120 120). */
export type Face = {
  browInner: number; // inner brow ends: negative = raised (worry), positive = pulled down (annoyance)
  browOuter: number;
  eyeOpen: number; // 1 = normal, more = wide (scared), less = narrowed (annoyed)
  mouthCurve: number; // positive = smile, negative = down-turned
  mouthWidth: number;
  sweat: boolean; // a drop on the forehead when clearly scared
  lookDown: boolean; // eyes lowered: he has just admitted what worries him
};

/** How much of a feeling shows on the face, by the persona's style (0 to 4). */
export function shownAnxiety(level: number, style: string): number {
  if (style === "masking") return Math.max(0, level - 2); // hidden until 3, the mask slips at 4
  if (style === "composed") return level * 0.6;
  return level; // open, withdrawn, joking
}

export function shownIrritation(level: number, style: string): number {
  return style === "polite" ? level * 0.6 : level; // stays polite: frowns less
}

const clamp = (x: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, x));

/** Place brows, eyes and mouth for this mood. */
export function faceFor(mood: FaceMood, styles: FaceStyles): Face {
  const a = shownAnxiety(mood.anxiety, styles.anxiety);
  const r = shownIrritation(mood.irritation, styles.irritation);
  const joking = styles.anxiety === "joking" && mood.anxiety < 3; // the jokes stop at 3
  let curve = 3 - 2 * a - 2.5 * r + (joking ? 3 : 0);
  if (mood.opened) curve = Math.min(curve, 0); // serious, not smiling, once he admits it
  return {
    browInner: clamp(-2.5 * a + 3 * r, -9, 9),
    browOuter: clamp(0.8 * a - 1.5 * r, -5, 5),
    eyeOpen: clamp(1 + 0.1 * a - 0.12 * r, 0.6, 1.4),
    mouthCurve: clamp(curve, -8, 7),
    mouthWidth: clamp(22 - 1.5 * a - r, 14, 24),
    sweat: a >= 3,
    lookDown: mood.opened,
  };
}

/** Pick the hair: grey from 60, greying from 45, otherwise one of a few colours fixed per name. */
export function hairFor(age: number, name: string): string {
  if (age >= 60) return "#c8c8c8";
  if (age >= 45) return "#8a8178";
  const colours = ["#4a3426", "#2b2420", "#7a4a2a", "#a87b4f"];
  const hash = [...name].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) >>> 0, 7);
  return colours[hash % colours.length];
}
