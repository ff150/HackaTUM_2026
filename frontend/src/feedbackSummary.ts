// The one-sentence verdict on top of the feedback: did the student find why the patient came, and the red flags.
import type { FeedbackReport } from "./api";

type Part = { text: string; good: boolean };

/** Say whether the student found the reason for the visit (or how many facts, if the case has none). */
function reasonPart(r: FeedbackReport, name: string): Part {
  const reason = r.facts.filter((f) => f.category === "presenting_complaint");
  if (reason.length === 0) return { text: `You found ${r.history.found} of ${r.history.total} facts`, good: r.history.found > 0 };
  return reason.some((f) => f.found || f.volunteered)
    ? { text: `You found why ${name} came`, good: true }
    : { text: `You didn't find out why ${name} came`, good: false };
}

/** Say how many red flags the student caught; null when the case has none. */
function redFlagPart(found: number, total: number): Part | null {
  if (total === 0) return null;
  if (found === total) return { text: total === 1 ? "caught the red flag" : "caught every red flag", good: true };
  if (found > 0) return { text: `missed ${total - found} of ${total} red flags`, good: false };
  return { text: total === 1 ? "missed the red flag" : total === 2 ? "missed both red flags" : `missed all ${total} red flags`, good: false };
}

/** Split the verdict into the plain first half and the highlighted second half (empty if there is none). */
export function verdict(r: FeedbackReport, name: string): [string, string] {
  const first = reasonPart(r, name);
  const second = redFlagPart(r.history.red_flags_found, r.history.red_flags_total);
  if (!second) return [`${first.text}.`, ""];
  return [`${first.text}, `, `${first.good === second.good ? "and" : "but"} ${second.text}.`];
}

/** Rank a "next time" tip: a missed red flag, another missed fact, or a communication tip. */
export function tipKind(text: string): "red" | "missed" | "tip" {
  if (text.startsWith("Red flag missed")) return "red";
  if (text.startsWith("Missed")) return "missed";
  return "tip";
}
