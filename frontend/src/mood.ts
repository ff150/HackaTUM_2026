// Wording for the optional mood view: what moved the patient's mood, in a teacher's words.

import type { MoodLevels, MoodSignal } from "./api";

const SIGNAL_LABELS: Record<string, string> = {
  alarm: "Alarming word",
  empathy: "Empathy",
  jargon: "Medical jargon",
  repeat: "Question repeated",
  ignored: "Their question was ignored",
  interrupted: "Cut the patient off",
  abrupt_topic: "Sensitive topic without warning",
  ice: "Asked about their worries",
  rushed: "Spoke in a rush",
  hesitant: "Sounded unsure",
  no_greeting: "No greeting or introduction",
  greeted: "Greeted and introduced themselves",
  name: "Used the patient's name",
  summary: "Summarised",
  opened: "Opened up about the real worry",
};

/** Describe what last moved the mood, e.g. `Alarming word: "heart attack"`. */
export function describeSignals(signals: MoodSignal[]): string {
  if (signals.length === 0) return "No change yet";
  return signals
    .map((s) => {
      const label = SIGNAL_LABELS[s.kind] ?? s.kind;
      return s.kind === "opened" || !s.quote ? label : `${label}: "${s.quote}"`;
    })
    .join(" · ");
}

/** Name a level so the bar can be read without counting segments. */
export function levelWord(level: number): string {
  return ["calm", "slightly", "clearly", "strongly", "very strongly"][Math.max(0, Math.min(4, level))];
}

/** Say what one question did to the mood, e.g. "anxiety 0→1, irritation 1→2"; only what changed. */
export function describeChange(before: MoodLevels, after: MoodLevels): string {
  const parts: string[] = [];
  if (before.anxiety !== after.anxiety) parts.push(`anxiety ${before.anxiety}→${after.anxiety}`);
  if (before.irritation !== after.irritation) parts.push(`irritation ${before.irritation}→${after.irritation}`);
  if (!before.opened && after.opened) parts.push("opened up");
  return parts.length ? parts.join(", ") : "no change";
}

const CRITERION_LABELS: Record<string, string> = {
  empathy: "Empathy",
  "verbal expression": "Verbal expression",
  structure: "Structure",
};

/** Name a Berliner Global Rating Scale dimension the way the feedback screen shows it. */
export function criterionLabel(criterion: string): string {
  return CRITERION_LABELS[criterion] ?? criterion;
}
