// The setup screen's rules: the personality picker and what practice and exam mode show during the call.

/** Practice: pick case and personality, with hints. Exam: a random patient and no help, like the real exam. */
export type Training = "practice" | "exam";

export const RANDOM = "random"; // the personality picker's last choice: the server picks one of the case's

export type PersonaChoice = { id: string; label: string; hint: string };

/** List the personalities to step through: the case's own, then a random one. */
export function personaChoices(personas: { id: string; style: string }[], styleLabels: Record<string, string>): PersonaChoice[] {
  const own = personas.map((p) => ({
    id: p.id,
    label: p.id.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()),
    hint: styleLabels[p.style] ?? p.style,
  }));
  return own.length > 1 ? [...own, { id: RANDOM, label: "Random", hint: "a surprise personality" }] : own;
}

/** Step to the previous (-1) or next (+1) choice, wrapping around; an unknown id starts from the first. */
export function stepChoice(choices: PersonaChoice[], current: string, delta: number): string {
  if (choices.length === 0) return current;
  const at = Math.max(0, choices.findIndex((c) => c.id === current));
  return choices[(at + delta + choices.length) % choices.length].id;
}

/** Decide what the student sees during the call. Exam mode turns off the transcript and the mood meter
 *  and hides the camera view; the camera still measures, so the patient reacts and the feedback shows it. */
export function duringCall(
  training: Training,
  prefs: { transcript: boolean; moodMeter: boolean; bodyLanguage: boolean },
): { transcript: boolean; moodMeter: boolean; bodyLanguage: boolean; selfView: boolean } {
  const exam = training === "exam";
  return {
    transcript: prefs.transcript && !exam,
    moodMeter: prefs.moodMeter && !exam,
    bodyLanguage: prefs.bodyLanguage,
    selfView: prefs.bodyLanguage && !exam,
  };
}
