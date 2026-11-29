// Wording for the optional mood view: what moved the patient's mood, in a teacher's words.

import type { MoodLevels, MoodSignal } from "./api";
import type { NonverbalReport } from "./bodyLanguage";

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
  looked_away: "Looked away while the patient spoke",
  turned_away: "Turned away from the patient",
  nodded: "Nodded while listening",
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
  "nonverbal expression": "Non-verbal expression",
};

/** Name a Berliner Global Rating Scale dimension the way the feedback screen shows it. */
export function criterionLabel(criterion: string): string {
  return CRITERION_LABELS[criterion] ?? criterion;
}

/** Say what the camera saw during one answer, e.g. "eye contact 80% · 2 nods · leaned in". */
export function describeNonverbal(r: Pick<NonverbalReport, "looking" | "nods" | "turned_away_s" | "leaning">): string {
  const parts = [`eye contact ${Math.round(r.looking * 100)}%`];
  if (r.nods > 0) parts.push(`${r.nods} ${r.nods === 1 ? "nod" : "nods"}`);
  if (r.turned_away_s > 0) parts.push(`turned away ${r.turned_away_s.toFixed(1)} s`);
  if (r.leaning >= 0.5) parts.push("leaned in");
  return parts.join(" · ");
}
