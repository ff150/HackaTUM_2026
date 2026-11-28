import { describe, expect, it } from "vitest";
import { encodeWav } from "./questionCapture";
import { FRAME_MS, MAX_QUESTION_MS, QuestionVad } from "./questionVad";

const noise = Float32Array.of(0.012);
const voice = Float32Array.of(0.12);

function feed(vad: QuestionVad, frame: Float32Array, count: number) {
  const clips = [];
  for (let i = 0; i < count; i++) {
    const clip = vad.push(frame);
    if (clip) clips.push(clip);
  }
  return clips;
}

function start(silenceMs = 500) {
  const vad = new QuestionVad({ silenceMs });
  expect(feed(vad, noise, 14)).toEqual([]);
  expect(vad.ready).toBe(false);
  expect(feed(vad, noise, 1)).toEqual([]);
  expect(vad.ready).toBe(true);
  return vad;
}

describe("question VAD", () => {
  it("captures pre-roll and a short pause, then emits one clip after 500 ms of quiet", () => {
    const vad = start();
    expect(feed(vad, noise, 20)).toEqual([]);
    expect(feed(vad, voice, 10)).toEqual([]);
    expect(vad.speaking).toBe(true);
    expect(feed(vad, noise, 15)).toEqual([]);
    expect(feed(vad, voice, 10)).toEqual([]);
    expect(feed(vad, noise, 24)).toEqual([]);
    const [clip] = feed(vad, noise, 1);
    expect(clip).toEqual({
      endedBy: "silence",
      frames: [
        ...Array(15).fill(noise), ...Array(10).fill(voice), ...Array(15).fill(noise),
        ...Array(10).fill(voice), ...Array(5).fill(noise),
      ],
    });
    expect(vad.speaking).toBe(false);
    expect(feed(vad, noise, 50)).toEqual([]);
  });

  it("ignores steady room noise and short clicks, and uses the configured silence window", () => {
    const vad = start(700);
    expect(feed(vad, noise, 80)).toEqual([]);
    expect(feed(vad, voice, 2)).toEqual([]);
    expect(feed(vad, noise, 35)).toEqual([]);
    expect(feed(vad, voice, 8)).toEqual([]);
    expect(feed(vad, noise, 34)).toEqual([]);
    expect(feed(vad, noise, 1)).toHaveLength(1);
  });

  it("caps continuous speech and waits for silence before capturing another question", () => {
    const vad = start();
    const clips = feed(vad, voice, 3000);
    expect(clips).toHaveLength(1);
    expect(clips[0].endedBy).toBe("limit");
    expect(clips[0].frames.length * FRAME_MS).toBe(MAX_QUESTION_MS);
    expect(feed(vad, noise, 25)).toEqual([]);
    expect(feed(vad, voice, 8)).toEqual([]);
    expect(feed(vad, noise, 25)).toHaveLength(1);
  });

  it("uses the configured level threshold and pre-roll", () => {
    const vad = new QuestionVad({ threshold: 1, prefixMs: 0, silenceMs: 500 });
    feed(vad, noise, 15);
    expect(feed(vad, Float32Array.of(0.04), 10)).toEqual([]);
    expect(vad.speaking).toBe(false);
    feed(vad, voice, 8);
    const [clip] = feed(vad, noise, 25);
    expect(clip.frames).toEqual([...Array(8).fill(voice), ...Array(5).fill(noise)]);
  });
});

it("encodes a standalone mono 16-bit PCM WAV with the capture sample rate", async () => {
  const audio = encodeWav([Float32Array.of(-2, 0, 2)], 48_000);
  const buffer = await audio.arrayBuffer();
  const header = new TextDecoder().decode(buffer.slice(0, 44));
  const view = new DataView(buffer);
  expect(audio.type).toBe("audio/wav");
  expect(header.slice(0, 4)).toBe("RIFF");
  expect(header.slice(8, 16)).toBe("WAVEfmt ");
  expect(header.slice(36, 40)).toBe("data");
  expect(view.getUint16(22, true)).toBe(1);
  expect(view.getUint32(24, true)).toBe(48_000);
  expect(view.getUint16(34, true)).toBe(16);
  expect(view.getUint32(40, true)).toBe(6);
  expect([44, 46, 48].map((offset) => view.getInt16(offset, true))).toEqual([-32768, 0, 32767]);
});
