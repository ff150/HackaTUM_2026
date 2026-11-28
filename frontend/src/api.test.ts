import { describe, expect, it } from "vitest";
import { accessCodeHeader } from "./api";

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
