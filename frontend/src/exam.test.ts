import { describe, expect, it } from "vitest";
import { isExamRequest } from "./exam";

describe("isExamRequest", () => {
  it.each(["Can I listen to your chest?", "I'd like to examine you now", "Let me take your blood pressure", "May I have a look?"])(
    "%s",
    (q) => expect(isExamRequest(q)).toBe(true),
  );
  it.each(["Do you smoke?", "Does it spread to your chest?", "Any problems with your heart?"])("not: %s", (q) =>
    expect(isExamRequest(q)).toBe(false),
  );
});
