// Small helpers for the microphone check (pure, so they're testable).

export function rmsToDb(rms: number): number {
  return rms > 0 ? 20 * Math.log10(rms) : -Infinity;
}

/** 0..1 for a level bar: -60 dBFS (or quieter) is empty, 0 dBFS is full. */
export function levelFraction(rms: number): number {
  const db = rmsToDb(rms);
  if (!Number.isFinite(db)) return 0;
  return Math.min(1, Math.max(0, (db + 60) / 60));
}

export function fmtDb(rms: number | null): string {
  if (rms == null) return "–";
  const db = rmsToDb(rms);
  return Number.isFinite(db) ? `${Math.round(db)} dB` : "silent";
}

export type EchoResult = "heard" | "not-heard";

/** Did the mic pick up the test sound? Compares the loudest mic level while the sound played
 *  with the voice threshold (3 × the room's noise floor). */
export function echoVerdict(maxDuringTone: number, threshold: number): EchoResult {
  return maxDuringTone > threshold ? "heard" : "not-heard";
}
