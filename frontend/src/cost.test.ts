import { describe, expect, it } from "vitest";
import { responseCost, transcriptionCost, type RealtimePrices } from "./cost";

const MINI: RealtimePrices = { audio_in: 10, audio_in_cached: 0.3, audio_out: 20, text_in: 0.6, text_in_cached: 0.06, text_out: 2.4 };

describe("responseCost", () => {
  it("prices cached text and cached audio separately", () => {
    // Turn ~10: instructions (text) and earlier audio both cached.
    const usage = {
      input_token_details: {
        text_tokens: 1600,
        audio_tokens: 3000,
        cached_tokens: 4200,
        cached_tokens_details: { text_tokens: 1500, audio_tokens: 2700 },
      },
      output_token_details: { text_tokens: 30, audio_tokens: 150 },
    };
    const expected = (300 * 10 + 2700 * 0.3 + 100 * 0.6 + 1500 * 0.06 + 150 * 20 + 30 * 2.4) / 1e6;
    expect(responseCost(usage, MINI)).toBeCloseTo(expected, 12);
  });

  it("regression: the old formula subtracted all cached tokens from audio and under-counted", () => {
    const usage = {
      input_token_details: { text_tokens: 1600, audio_tokens: 3000, cached_tokens: 4200, cached_tokens_details: { text_tokens: 1500, audio_tokens: 2700 } },
      output_token_details: { text_tokens: 0, audio_tokens: 0 },
    };
    const old = (Math.max(0, 3000 - 4200) * 10 + 4200 * 0.3 + 1600 * 0.6) / 1e6;
    expect(responseCost(usage, MINI)!).toBeGreaterThan(old * 1.5);
  });

  it("without the cached split it never under-estimates", () => {
    const withSplit = responseCost(
      { input_token_details: { text_tokens: 1600, audio_tokens: 3000, cached_tokens: 4200, cached_tokens_details: { text_tokens: 1500, audio_tokens: 2700 } } },
      MINI,
    )!;
    const totalOnly = responseCost({ input_token_details: { text_tokens: 1600, audio_tokens: 3000, cached_tokens: 4200 } }, MINI)!;
    expect(totalOnly).toBeGreaterThanOrEqual(withSplit);
  });

  it("falls back to the uncached price when no cached price is known", () => {
    const p = { ...MINI, text_in_cached: null };
    const usage = { input_token_details: { text_tokens: 1000, cached_tokens_details: { text_tokens: 1000 } } };
    expect(responseCost(usage, p)).toBeCloseTo((1000 * 0.6) / 1e6, 12);
  });

  it("returns null for unknown prices or missing usage", () => {
    expect(responseCost({}, null)).toBeNull();
    expect(responseCost(undefined, MINI)).toBeNull();
  });
});

describe("transcriptionCost", () => {
  it("per-minute models use the duration", () => {
    expect(transcriptionCost({ type: "duration", seconds: 30 }, { per_minute: 0.017 })).toBeCloseTo(0.0085, 12);
  });
  it("per-token models use audio in + text out", () => {
    const u = { type: "tokens" as const, input_tokens: 100, output_tokens: 20, input_token_details: { audio_tokens: 90 } };
    expect(transcriptionCost(u, { audio_in: 1.25, text_out: 5 })).toBeCloseTo((90 * 1.25 + 20 * 5) / 1e6, 12);
  });
  it("mismatched usage and price types are unknown, not zero", () => {
    expect(transcriptionCost({ type: "tokens", input_tokens: 10 }, { per_minute: 0.017 })).toBeNull();
    expect(transcriptionCost({ type: "duration", seconds: 3 }, undefined)).toBeNull();
  });
});
