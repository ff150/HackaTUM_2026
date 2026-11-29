import { describe, expect, it } from "vitest";
import { criterionLabel, describeChange, describeNonverbal, describeSignals, levelWord } from "./mood";

describe("describeSignals", () => {
  it("names each signal with the words that caused it", () => {
    expect(describeSignals([{ kind: "alarm", quote: "heart attack" }, { kind: "jargon", quote: "angina" }])).toBe(
      'Alarming word: "heart attack" · Medical jargon: "angina"',
    );
  });

  it("leaves out the fact id when he opens up, and says when nothing happened yet", () => {
    expect(describeSignals([{ kind: "opened", quote: "concern" }])).toBe("Opened up about the real worry");
    expect(describeSignals([])).toBe("No change yet");
  });

  it("names the student's pace", () => {
    expect(describeSignals([{ kind: "rushed", quote: "4.4 words/s" }])).toBe('Spoke in a rush: "4.4 words/s"');
    expect(describeSignals([{ kind: "hesitant", quote: "um x2" }])).toBe('Sounded unsure: "um x2"');
  });

  it("names an interruption with how long the patient could speak", () => {
    expect(describeSignals([{ kind: "interrupted", quote: "after 2.4 s" }])).toBe('Cut the patient off: "after 2.4 s"');
  });

  it("names a question about the patient's worries", () => {
    expect(describeSignals([{ kind: "ice", quote: "most concerned" }])).toBe('Asked about their worries: "most concerned"');
  });

  it("names the sensitive topic that came without warning", () => {
    expect(describeSignals([{ kind: "abrupt_topic", quote: "sexual health" }])).toBe(
      'Sensitive topic without warning: "sexual health"',
    );
  });

  it("falls back to the raw kind for signals it doesn't know", () => {
    expect(describeSignals([{ kind: "tempo", quote: "" }])).toBe("tempo");
  });
});

describe("levelWord", () => {
  it("names the levels and clamps out-of-range values", () => {
    expect(levelWord(0)).toBe("calm");
    expect(levelWord(3)).toBe("strongly");
    expect(levelWord(9)).toBe("very strongly");
  });
});

describe("describeChange", () => {
  const calm = { anxiety: 0, irritation: 1, opened: false };

  it("lists only what changed", () => {
    expect(describeChange(calm, { anxiety: 1, irritation: 1, opened: false })).toBe("anxiety 0→1");
    expect(describeChange(calm, { anxiety: 0, irritation: 0, opened: true })).toBe("irritation 1→0, opened up");
  });

  it("says when a question moved nothing", () => {
    expect(describeChange(calm, calm)).toBe("no change");
  });
});

describe("criterionLabel", () => {
  it("names the rating-scale dimensions and keeps unknown ones", () => {
    expect(criterionLabel("verbal expression")).toBe("Verbal expression");
    expect(criterionLabel("eye contact")).toBe("eye contact");
  });
});

describe("describeNonverbal", () => {
  it("names eye contact always and the rest only when it happened", () => {
    expect(describeNonverbal({ looking: 0.8, nods: 2, turned_away_s: 0, leaning: 0.6 })).toBe("eye contact 80% · 2 nods · leaned in");
    expect(describeNonverbal({ looking: 0.25, nods: 1, turned_away_s: 2.5, leaning: 0.1 })).toBe("eye contact 25% · 1 nod · turned away 2.5 s");
  });

  it("names the camera signals and their criterion", () => {
    expect(describeSignals([{ kind: "looked_away", quote: "eye contact 20%" }])).toBe('Looked away while the patient spoke: "eye contact 20%"');
    expect(criterionLabel("nonverbal expression")).toBe("Non-verbal expression");
  });
});
