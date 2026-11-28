// Turns the controller ignores as noise: what transcription writes for room noise, a cough or a
// voice in the background ("Thank you.", "...") and back-channel sounds ("Okay.", "Mm-hmm").
// Same rule as is_noise() in backend/app/controller.py; the word lists come from /api/config,
// so there is one list to edit.

export type NoiseLists = { words: string[]; phrases: string[] };

/** Lowercase words, punctuation dropped; "dad's" -> "dad", "Mm-hmm" -> ["mm", "hmm"]. */
export function words(text: string): string[] {
  return (text ?? "")
    .toLowerCase()
    .replace(/[’‘]/g, "'")
    .replace(/'s\b/g, "")
    .split(/[^a-z0-9']+/)
    .map((w) => w.replace(/^'+|'+$/g, ""))
    .filter(Boolean);
}

export function makeIsNoise(lists?: NoiseLists | null): (text: string) => boolean {
  // An older backend without the lists: only an empty transcript counts, as before.
  if (!lists) return (text) => words(text).length === 0;
  const noiseWords = new Set(lists.words);
  const phrases = new Set(lists.phrases);
  return (text) => {
    const w = words(text);
    return w.length === 0 || phrases.has(w.join(" ")) || w.every((x) => noiseWords.has(x));
  };
}
