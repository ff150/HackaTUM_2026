import { describe, expect, it } from "vitest";
import { faceFor, hairFor, shownAnxiety, shownIrritation } from "./face";

const calm = { anxiety: 0, irritation: 0, opened: false };
const OPEN = { anxiety: "open", irritation: "guarded" };

describe("faceFor", () => {
  it("smiles a little when calm", () => {
    const f = faceFor(calm, OPEN);
    expect(f.mouthCurve).toBeGreaterThan(0);
    expect(f.browInner).toBe(0);
    expect(f.sweat).toBe(false);
  });

  it("raises the inner brows and widens the eyes when worried, with sweat when scared", () => {
    const worried = faceFor({ ...calm, anxiety: 2 }, OPEN);
    expect(worried.browInner).toBeLessThan(0);
    expect(worried.eyeOpen).toBeGreaterThan(1);
    expect(worried.mouthCurve).toBeLessThan(0);
    expect(faceFor({ ...calm, anxiety: 3 }, OPEN).sweat).toBe(true);
  });

  it("pulls the brows down and narrows the eyes when annoyed", () => {
    const f = faceFor({ ...calm, irritation: 3 }, { anxiety: "open", irritation: "curt" });
    expect(f.browInner).toBeGreaterThan(0);
    expect(f.eyeOpen).toBeLessThan(1);
    expect(f.mouthCurve).toBeLessThan(0);
  });

  it("lowers the eyes and stops smiling once he opens up", () => {
    const f = faceFor({ ...calm, opened: true }, OPEN);
    expect(f.lookDown).toBe(true);
    expect(f.mouthCurve).toBeLessThanOrEqual(0);
  });

  it("lets the joker keep smiling until the jokes stop", () => {
    const joker = { anxiety: "joking", irritation: "polite" };
    expect(faceFor({ ...calm, anxiety: 2 }, joker).mouthCurve).toBeGreaterThan(faceFor({ ...calm, anxiety: 2 }, OPEN).mouthCurve);
    expect(faceFor({ ...calm, anxiety: 3 }, joker).mouthCurve).toBe(faceFor({ ...calm, anxiety: 3 }, OPEN).mouthCurve);
  });
});

describe("shownAnxiety / shownIrritation", () => {
  it("hides the downplayer's worry until the mask slips", () => {
    expect(shownAnxiety(2, "masking")).toBe(0);
    expect(shownAnxiety(4, "masking")).toBe(2);
    expect(shownAnxiety(2, "open")).toBe(2);
  });

  it("lets the polite patient frown less", () => {
    expect(shownIrritation(3, "polite")).toBeLessThan(shownIrritation(3, "curt"));
  });
});

describe("hairFor", () => {
  it("greys with age and stays the same for one name", () => {
    expect(hairFor(71, "Margaret Ellis")).toBe("#c8c8c8");
    expect(hairFor(58, "Gary Holt")).toBe("#8a8178");
    expect(hairFor(26, "Priya Shah")).toBe(hairFor(26, "Priya Shah"));
  });
});
