import { describe, expect, it } from "vitest";
import { accessCodeHeader, traitChanges } from "./api";

describe("accessCodeHeader", () => {
  it("sends nothing for an empty code", () => {
    expect(accessCodeHeader("")).toEqual({});
    expect(accessCodeHeader("   ")).toEqual({});
  });

  it("trims and sends a plain code", () => {
    expect(accessCodeHeader("  hackaTUM-2026! ")).toEqual({ "X-Access-Code": "hackaTUM-2026!" });
  });

  it("explains instead of letting fetch throw on characters a header can't carry", () => {
    expect(() => accessCodeHeader("přístup")).toThrow(/can't be sent/);
    expect(() => accessCodeHeader("code​")).toThrow(/can't be sent/); // zero-width space from a paste
    expect(() => accessCodeHeader("🔑")).toThrow(/can't be sent/);
  });
});

describe("traitChanges", () => {
  const base = {
    hexaco: { honesty: "low", emotionality: "low" },
    humour: "dry",
    cefr: "B2",
    style: "plain",
    voice: "cedar",
    speaking_style: "Short answers.",
    opening_line: "It's probably nothing.",
  };
  it("sends only what differs from the case's persona", () => {
    expect(traitChanges(base, { ...base })).toEqual({});
    expect(traitChanges(base, { ...base, humour: "playful", hexaco: { honesty: "low", emotionality: "high" } })).toEqual({
      humour: "playful",
      hexaco: { emotionality: "high" },
    });
  });
});
