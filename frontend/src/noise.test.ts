import { describe, expect, it } from "vitest";
import { makeIsNoise, words } from "./noise";

// A copy of NOISE_WORDS / NOISE_PHRASES in backend/app/controller.py. The app itself gets them
// from /api/config, so this copy only has to exercise the rule.
const LISTS = {
  words: "okay ok yeah yep yup mm mmm mhm hmm hm uh um er erm ah oh huh right alright so well the a and".split(" "),
  phrases: ["thank you", "thanks", "thank you very much", "thanks for watching", "thank you for watching", "you", "bye", "bye bye"],
};

describe("noise rule", () => {
  const isNoise = makeIsNoise(LISTS);

  // Same cases as test_noise_rule in backend/tests/test_controller.py.
  it.each([
    ["", true],
    ["...", true],
    ["Thank you.", true],
    ["you", true],
    ["Okay.", true],
    ["Yeah, okay.", true],
    ["Uh-huh", true],
    ["Mm-hmm.", true],
    ["The", true],
    ["Yes", false],
    ["No.", false],
    ["Hello", false],
    ["Sorry?", false],
    ["Okay, and do you smoke?", false],
    ["Thank you, Mr Holt.", false],
    ["Kids", false],
  ])("%j -> %s", (text, noise) => {
    expect(isNoise(text)).toBe(noise);
  });

  it("splits like the backend", () => {
    expect(words("Dad’s 'heart' - mm-hmm!")).toEqual(["dad", "heart", "mm", "hmm"]);
  });

  it("falls back to empty-only without the lists (older backend)", () => {
    const old = makeIsNoise(undefined);
    expect(old(" ... ")).toBe(true);
    expect(old("Thank you.")).toBe(false);
  });
});
