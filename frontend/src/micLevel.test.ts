import { describe, expect, it } from "vitest";
import { echoVerdict, fmtDb, levelFraction, rmsToDb } from "./micLevel";

describe("mic level helpers", () => {
  it("converts rms to dBFS", () => {
    expect(rmsToDb(1)).toBe(0);
    expect(Math.round(rmsToDb(0.01))).toBe(-40);
    expect(rmsToDb(0)).toBe(-Infinity);
  });
  it("maps -60..0 dBFS onto the bar", () => {
    expect(levelFraction(0)).toBe(0);
    expect(levelFraction(0.0001)).toBe(0); // -80 dB, below the bar
    expect(levelFraction(0.001)).toBe(0); // -60 dB: the empty end
    expect(levelFraction(10 ** (-30 / 20))).toBeCloseTo(0.5); // -30 dB: the middle
    expect(levelFraction(1)).toBe(1);
  });
  it("formats", () => {
    expect(fmtDb(null)).toBe("–");
    expect(fmtDb(0)).toBe("silent");
    expect(fmtDb(0.1)).toBe("-20 dB");
  });
  it("echo verdict compares with the voice threshold", () => {
    expect(echoVerdict(0.05, 0.02)).toBe("heard");
    expect(echoVerdict(0.01, 0.02)).toBe("not-heard");
  });
});
