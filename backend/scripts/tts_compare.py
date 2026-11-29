"""Listening test: the same lines spoken with different TTS instructions, to find what makes a patient sound natural.

Spends a few cents of the real key, outside the budget ledger. Never prints the key. Writes WAV files and an
index.html with players to LOG_DIR/tts_compare/; open that page and listen.
  python scripts/tts_compare.py                       # Margaret's three personas
  python scripts/tts_compare.py --case chest_pain_driver --persona anxious
"""

from __future__ import annotations

import argparse
import asyncio
import html
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.answer_engine import speaking_instructions  # noqa: E402
from app.cases import load_case  # noqa: E402
from app.config import Settings  # noqa: E402
from app.mood import VOICE_CALM, VOICE_SENTENCE, Mood, MoodEngine  # noqa: E402

# Lines from the first listening test that came out stretched or stressed oddly, plus the persona's opening line.
LINES = ["Morning, doctor.", "Hello.", "Now and then.", "No, not that I know of.",
         "It started about a week ago, and it gets worse at night when I lie down."]
# The sentence line before the second listening test: it stretched long sentences (kept to compare against).
OLD_SENTENCE = (
    "Let each sentence carry its own feeling: puzzled and a little drawn out when you ask back or say no to "
    "something you don't know (\"Nooo?\"), a small sigh before admitting something."
)


def first_sentence(text: str) -> str:
    """Return the first sentence of the speaking style: how the persona sounds, without its content rules."""
    return text.split(". ")[0].rstrip(".") + "."


def voice_only(persona) -> str:
    """Describe only the voice: who speaks, accent, tone, delivery. No rules about what to say."""
    return (
        f"Voice: a {persona.age}-year-old {persona.sex} patient from England at a GP appointment. "
        "Accent: natural British English. "
        f"Tone: {first_sentence(persona.speaking_style)} "
        "Delivery: everyday conversational speech with normal word stress, like talking to a doctor across a desk. "
        "Never stretch, split or stress single words or syllables; no dramatic pauses. "
        f"Right now: {VOICE_CALM}"
    )


def variants(case, persona, mood: Mood | None = None) -> dict[str, tuple[str, str, str]]:
    """Return name -> (what changes, voice, instructions), all in the given mood (default: the persona's own)."""
    engine = MoodEngine(case, persona)
    now = speaking_instructions(persona) + " " + engine.voice_line(mood)
    best_voice = "marin" if persona.sex == "female" else "cedar"
    return {
        "A": ("as now: the sentence line only in short replies", persona.voice, now),
        "A-old": ("before: the sentence line in every reply", persona.voice, now.replace(VOICE_SENTENCE, OLD_SENTENCE)),
        "B": ("without any sentence line", persona.voice, now.replace(f" {VOICE_SENTENCE}", "")),
        "C": ("voice-only instructions, British accent", persona.voice, voice_only(persona)),
        "D": (f"like C, with {best_voice} (OpenAI's recommended voice)", best_voice, voice_only(persona)),
    }


async def speak(client: httpx.AsyncClient, s: Settings, voice: str, instructions: str, text: str) -> bytes:
    body = {"model": s.tts_model, "voice": voice, "input": text, "instructions": instructions, "response_format": "wav"}
    r = await client.post(f"{s.openai_base_url}/v1/audio/speech",
                          headers={"Authorization": f"Bearer {s.budget_api_key}"}, json=body)
    if r.is_error:
        raise RuntimeError(f"{r.status_code} {r.text[:200]}")
    return r.content


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--case", default="cough_and_fever")
    ap.add_argument("--persona", default="", help="one persona id; default: all of the case's personas")
    ap.add_argument("--mood", default="", help='"anxiety,irritation" from 0 to 4, e.g. "0,3" for annoyed; default: calm')
    ap.add_argument("--takes", type=int, default=1, help="clips per line and variant: the voice differs a little every time")
    args = ap.parse_args()
    mood = Mood(*(int(x) for x in args.mood.split(","))) if args.mood else None
    s = Settings.from_env()
    if not s.budget_api_key:
        sys.exit("No OpenAI key in backend/.env")
    case = load_case(s.cases_dir, args.case)
    personas = [case.persona(args.persona)] if args.persona else case.personas
    out = s.log_dir / "tts_compare"
    out.mkdir(parents=True, exist_ok=True)
    page = ["<!doctype html><meta charset=utf-8><title>TTS compare</title>",
            "<body style='font-family:sans-serif;max-width:900px;margin:20px auto'>",
            f"<h1>{html.escape(case.id)}</h1><p>Same lines, different instructions{f', mood {args.mood}' if mood else ''}. "
            "Which sounds most natural?</p>"]
    async with httpx.AsyncClient(timeout=60) as client:
        for persona in personas:
            page.append(f"<h2>{html.escape(persona.name)} · {html.escape(persona.id)}</h2>")
            lines = [*LINES, persona.opening_line]
            for name, (what, voice, instructions) in variants(case, persona, mood).items():
                page.append(f"<h3>{name}: {html.escape(what)} <small>(voice {voice})</small></h3>")
                page.append(f"<details><summary>instructions</summary><p>{html.escape(instructions)}</p></details>")
                for i, text in enumerate(lines):
                    players = []
                    for take in range(args.takes):
                        path = out / f"{persona.id}-{name}-{i}-{take}.wav"
                        path.write_bytes(await speak(client, s, voice, instructions, text))
                        players.append(f"<audio controls preload=none src='{path.name}'></audio>")
                    page.append(f"<p>{html.escape(text)}<br>{' '.join(players)}</p>")
                print(f"{persona.id} {name}: {len(lines)} clips")
    (out / "index.html").write_text("\n".join(page), encoding="utf-8")
    print(f"Open {out / 'index.html'}")


if __name__ == "__main__":
    asyncio.run(main())
