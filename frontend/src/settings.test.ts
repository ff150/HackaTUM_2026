import { describe, expect, it } from "vitest";
import { RANDOM, duringCall, personaChoices, stepChoice } from "./settings";

const personas = [
  { id: "downplayer", style: "plain" },
  { id: "brave_face", style: "upset" },
];
const labels = { plain: "calm", upset: "worried" };

describe("personaChoices", () => {
  it("lists the case's personalities with a readable name, then Random", () => {
    expect(personaChoices(personas, labels)).toEqual([
      { id: "downplayer", label: "Downplayer", hint: "calm" },
      { id: "brave_face", label: "Brave face", hint: "worried" },
      { id: RANDOM, label: "Random", hint: "a surprise personality" },
    ]);
  });

  it("offers no Random when the case has only one personality", () => {
    expect(personaChoices([personas[0]], labels).map((c) => c.id)).toEqual(["downplayer"]);
  });
});

describe("stepChoice", () => {
  const choices = personaChoices(personas, labels);

  it("steps forward and back, wrapping around", () => {
    expect(stepChoice(choices, "downplayer", 1)).toBe("brave_face");
    expect(stepChoice(choices, RANDOM, 1)).toBe("downplayer");
    expect(stepChoice(choices, "downplayer", -1)).toBe(RANDOM);
  });

  it("starts from the first choice when the current one is unknown", () => {
    expect(stepChoice(choices, "gone", 1)).toBe("brave_face");
  });
});

describe("duringCall", () => {
  const all = { transcript: true, moodMeter: true, bodyLanguage: true };

  it("shows what the student switched on in practice", () => {
    expect(duringCall("practice", all)).toEqual({ transcript: true, moodMeter: true, bodyLanguage: true, selfView: true });
  });

  it("hides the transcript, the mood meter and the camera view in the exam, but keeps measuring", () => {
    expect(duringCall("exam", all)).toEqual({ transcript: false, moodMeter: false, bodyLanguage: true, selfView: false });
  });
});
