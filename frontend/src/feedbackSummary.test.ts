import { describe, expect, it } from "vitest";
import type { FeedbackFact, FeedbackReport } from "./api";
import { tipKind, verdict } from "./feedbackSummary";

const fact = (category: string, found: boolean): FeedbackFact => ({
  id: `${category}-${found}`, label: "x", category, category_label: category, truth: "", answer: "", vague: "",
  found, volunteered: false, red_flag: false, via: "", question: "", good_question: "",
});

const report = (facts: FeedbackFact[], redFound: number, redTotal: number) =>
  ({ facts, history: { found: facts.filter((f) => f.found).length, total: facts.length, red_flags_found: redFound, red_flags_total: redTotal } }) as unknown as FeedbackReport;

describe("verdict", () => {
  it("verdict_reasonFoundButNoRedFlag_contrastsWithBut", () => {
    expect(verdict(report([fact("presenting_complaint", true)], 0, 2), "Margaret")).toEqual([
      "You found why Margaret came, ",
      "but missed both red flags.",
    ]);
  });

  it("verdict_reasonAndAllRedFlagsFound_joinsWithAnd", () => {
    expect(verdict(report([fact("presenting_complaint", true)], 3, 3), "Gary")[1]).toBe("and caught every red flag.");
  });

  it("verdict_reasonMissedButSomeRedFlags_countsTheMissed", () => {
    expect(verdict(report([fact("presenting_complaint", false)], 1, 3), "Gary")).toEqual([
      "You didn't find out why Gary came, ",
      "and missed 2 of 3 red flags.",
    ]);
  });

  it("verdict_caseWithoutReasonOrRedFlags_countsFacts", () => {
    expect(verdict(report([fact("social_history", true), fact("medication", false)], 0, 0), "Gary")).toEqual(["You found 1 of 2 facts.", ""]);
  });
});

describe("tipKind", () => {
  it("tipKind_backendPrefixes_rankRedFlagsFirst", () => {
    expect(tipKind("Red flag missed: chest pain")).toBe("red");
    expect(tipKind("Missed: smoking")).toBe("missed");
    expect(tipKind("Ask one question at a time, then wait for the answer.")).toBe("tip");
  });
});
