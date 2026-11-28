// The simulation covers history-taking only. When the student asks to examine the patient,
// the patient agrees (prompt rule) and the screen shows a note.
const EXAM =
  /\b(examine|examination|listen to your (chest|heart|lungs)|take your (blood pressure|pulse)|check your (chest|heart|pulse|blood pressure)|feel your (pulse|tummy|belly|abdomen)|have a (look|listen)|lie down on the (couch|bed))\b/i;

export function isExamRequest(text: string): boolean {
  return EXAM.test(text);
}
