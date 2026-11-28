import { describe, expect, it } from "vitest";
import { FILLER_PHRASES, FillerScheduler, PhrasePicker, type FillerVoice } from "./filler";

function setup() {
  const spoken: string[] = [];
  let stopped = 0;
  const voice: FillerVoice = {
    speak(text) {
      spoken.push(text);
      return { stop: () => void stopped++ };
    },
  };
  let now = 0;
  const timers = new Map<number, { at: number; fn: () => void }>();
  let id = 0;
  const filler = new FillerScheduler({
    voice,
    random: () => 0.3,
    setTimer: (fn, ms) => {
      timers.set(++id, { at: now + ms, fn });
      return id;
    },
    clearTimer: (h) => void timers.delete(h as number),
  });
  const advance = (ms: number) => {
    now += ms;
    for (const [k, t] of [...timers]) if (t.at <= now) { timers.delete(k); t.fn(); }
  };
  return { filler, spoken, advance, stopped: () => stopped };
}

describe("FillerScheduler", () => {
  it("says nothing when the answer arrives within 2 s", () => {
    const s = setup();
    s.filler.begin();
    s.advance(1900);
    s.filler.end();
    s.advance(5000);
    expect(s.spoken).toEqual([]);
  });

  it("says one filler after 2 s, and cuts it off when the answer arrives", () => {
    const s = setup();
    s.filler.begin();
    s.advance(2000);
    expect(s.spoken).toHaveLength(1);
    s.advance(5000);
    expect(s.spoken).toHaveLength(1); // one filler per turn
    s.filler.end();
    expect(s.stopped()).toBe(1);
  });

  it("a new turn replaces the old timer", () => {
    const s = setup();
    s.filler.begin();
    s.advance(1500);
    s.filler.begin();
    s.advance(1500);
    expect(s.spoken).toEqual([]);
    s.advance(500);
    expect(s.spoken).toHaveLength(1);
  });

  it("end() is safe when nothing is pending", () => {
    const s = setup();
    s.filler.end();
    expect(s.stopped()).toBe(0);
  });
});

describe("PhrasePicker", () => {
  it("uses every phrase before repeating and never repeats back to back", () => {
    const p = new PhrasePicker(FILLER_PHRASES, Math.random);
    const seen: string[] = [];
    for (let i = 0; i < FILLER_PHRASES.length * 5; i++) seen.push(p.next());
    for (let i = 1; i < seen.length; i++) expect(seen[i]).not.toBe(seen[i - 1]);
    expect(new Set(seen.slice(0, FILLER_PHRASES.length)).size).toBe(FILLER_PHRASES.length);
  });
});
