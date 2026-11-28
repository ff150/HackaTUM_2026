// Dollars from Realtime usage. Prices come from the backend (/api/config), per 1M tokens.

export type RealtimePrices = {
  audio_in: number;
  audio_in_cached: number | null;
  audio_out: number;
  text_in: number;
  text_in_cached: number | null;
  text_out: number;
};

export type TranscribePrices = { per_minute?: number; audio_in?: number; text_out?: number };

type Usage = {
  input_token_details?: {
    text_tokens?: number;
    audio_tokens?: number;
    cached_tokens?: number;
    cached_tokens_details?: { text_tokens?: number; audio_tokens?: number };
  };
  output_token_details?: { text_tokens?: number; audio_tokens?: number };
};

/** Cost of one response.done usage block, or null if the model has no known price. */
export function responseCost(usage: Usage | null | undefined, p: RealtimePrices | null | undefined): number | null {
  if (!usage || !p) return null;
  const inD = usage.input_token_details ?? {};
  const outD = usage.output_token_details ?? {};
  const audioIn = inD.audio_tokens ?? 0;
  const textIn = inD.text_tokens ?? 0;
  let cachedAudio: number;
  let cachedText: number;
  if (inD.cached_tokens_details) {
    cachedAudio = inD.cached_tokens_details.audio_tokens ?? 0;
    cachedText = inD.cached_tokens_details.text_tokens ?? 0;
  } else {
    // Only a total: count it as text first. The audio discount is much bigger, so this
    // errs towards over-estimating, never under-estimating.
    const cached = inD.cached_tokens ?? 0;
    cachedText = Math.min(cached, textIn);
    cachedAudio = Math.min(cached - cachedText, audioIn);
  }
  const audioCachedPrice = p.audio_in_cached ?? p.audio_in;
  const textCachedPrice = p.text_in_cached ?? p.text_in;
  return (
    (Math.max(0, audioIn - cachedAudio) * p.audio_in +
      cachedAudio * audioCachedPrice +
      Math.max(0, textIn - cachedText) * p.text_in +
      cachedText * textCachedPrice +
      (outD.audio_tokens ?? 0) * p.audio_out +
      (outD.text_tokens ?? 0) * p.text_out) /
    1e6
  );
}

type TranscriptionUsage =
  | { type: "duration"; seconds?: number }
  | { type: "tokens"; input_tokens?: number; output_tokens?: number; input_token_details?: { audio_tokens?: number } };

/** Cost of the usage on conversation.item.input_audio_transcription.completed, or null if unknown. */
export function transcriptionCost(usage: TranscriptionUsage | null | undefined, p: TranscribePrices | null | undefined): number | null {
  if (!usage || !p) return null;
  if (usage.type === "duration" && p.per_minute != null) return ((usage.seconds ?? 0) / 60) * p.per_minute;
  if (usage.type === "tokens" && p.audio_in != null) {
    const audio = usage.input_token_details?.audio_tokens ?? usage.input_tokens ?? 0;
    return (audio * p.audio_in + (usage.output_tokens ?? 0) * (p.text_out ?? 0)) / 1e6;
  }
  return null;
}
