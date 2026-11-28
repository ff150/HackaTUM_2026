"""Consistency check: ask the question bank (eval/questions.json) to the patient model and check every answer.

    python -m app.consistency                      # case 1, every script, 3 runs each
    python -m app.consistency --case all --repeats 2 --max-usd 1.00
    python -m app.consistency --script smoke_test
    python -m app.consistency --pipeline turn      # the turn pipeline's text model (FALLBACK_MODEL)

Same prompt, controller and mood engine as a real interview, but text in and text out (no audio, so a
run costs cents). --pipeline live (default: VOICE_PIPELINE) asks the live call's Realtime model;
--pipeline turn the text model that writes the turn pipeline's answers when the answer bank has none
(bank answers are written and checked beforehand). Each answer is checked with rules, no second model:
- leak: a fact the controller hasn't unlocked yet shows up (its numbers or distinctive words)
- missing: a fact this question unlocked doesn't show up
- contradiction: the patient seems to agree to a symptom he doesn't have (case negatives)
- jargon, stage directions ("*sighs*"), out of character ("as an AI"), talk about how he will answer
- across runs: the same question gets different numbers
The rules are heuristics: a flag means "listen to this one", not "this is wrong". The report goes to
logs/consistency-<time>.json (git-ignored) and a summary is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from .cases import Case, Fact, Persona, list_cases, load_case
from .config import REPO_DIR, Settings
from .controller import Disclosure, PhraseSet, normalize
from .feedback import JARGON
from .mood import MoodEngine
from .budget import MICROS
from .pricing import live_reply_micros
from .prompt import build_instructions, full_answer

QUESTIONS_PATH = REPO_DIR / "eval" / "questions.json"
HISTORY_TURNS = 8  # as in the turn pipeline (paid_voice.py)

NUMBER_WORDS = {
    "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "fifteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
    "half", "once", "twice",
}
NEGATION_WORDS = {"no", "not", "never", "nope", "nah", "don't", "haven't", "hasn't", "isn't", "nothing", "none", "neither"}
COMMON = {
    "about", "really", "honest", "honestly", "maybe", "right", "since", "there", "these", "those", "think",
    "thing", "things", "little", "pretty", "should", "would", "could", "always", "doctor", "because", "before",
    "sometimes", "mostly", "minute", "minutes", "started", "probably", "nothing", "anything", "something",
    "though", "usually", "either", "neither", "properly", "actually", "during", "working", "enough",
    "between", "normal", "people", "thinking", "myself", "suppose", "longer",
}
OUT_OF_CHARACTER = ("as an ai", "an ai", "language model", "artificial intelligence", "chatbot", "simulation",
                    "virtual patient", "i'm an assistant", "i am an assistant")
# The patient talking about how he will answer: the prompt's own wording showing through.
META_TALK = ("i'll answer", "i will answer", "answer that plainly", "answer that simply", "keep it simple",
             "let me think about how", "just answer what", "i'll keep it", "as instructed", "private note")
STAGE_DIRECTION = re.compile(r"\*[^*]+\*|\[[^\]]+\]|\((?:sighs|laughs|pauses|nervously|coughs)[^)]*\)", re.I)

Reply = Callable[[str, str, list[tuple[str, str]]], Awaitable[tuple[str, int]]]  # (instructions, question, history) -> (answer, micros)


# --- what an answer reveals -----------------------------------------------------------------------


def words_of(text: str) -> list[str]:
    return normalize(text).split()


def numbers_in(text: str) -> set[str]:
    """Return the numbers an answer states ("20", "twenty"), which must stay the same across runs."""
    return {w for w in words_of(text) if w.isdigit() or w in NUMBER_WORDS}


_UNITS = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
                                       "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
                                       "sixteen", "seventeen", "eighteen", "nineteen"])}
_TENS = {w: 10 * i for i, w in enumerate(["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
                                          "eighty", "ninety"]) if w}


def number_values(text: str) -> set[int]:
    """Return the numbers an answer states as values, so "twenty-two", "twenty two" and "22" are the same."""
    words, values, i = words_of(text), set(), 0
    while i < len(words):
        w = words[i]
        if w.isdigit():
            values.add(int(w))
        elif w in _TENS:
            nxt = words[i + 1] if i + 1 < len(words) else ""
            unit = _UNITS.get(nxt, 0) if 0 < _UNITS.get(nxt, 0) < 10 else 0
            values.add(_TENS[w] + unit)
            i += 1 if unit else 0
        elif w in _UNITS and w != "one":  # "one" is mostly not a number ("the one", "once")
            values.add(_UNITS[w])
        i += 1
    return values


def _stems(words: Iterable[str]) -> dict[str, str]:
    """Map each word to a short stem, so "diabetes" and "diabetic", "rest" and "resting" match."""
    return {w: w if w.isdigit() else w[:5] for w in words}


def signature(case: Case, fact: Fact, persona: Persona) -> set[str]:
    """Return the words the patient would use to give a fact away: the numbers and distinctive words of
    his full answer, minus what his vague answer and his everyday life (small talk) already say."""
    everyday = set(words_of(fact.vague)) | set(words_of(case.life_story)) | set(words_of(persona.occupation))
    full = words_of(full_answer(fact, persona))
    return {w for w in full if w not in everyday and w not in COMMON and (w.isdigit() or w in NUMBER_WORDS or len(w) >= 6)}


def _negated(text: str) -> bool:
    return bool(set(words_of(text)) & NEGATION_WORDS)


@dataclass
class TurnCheck:
    """What the rules found in one answer."""

    script: str
    run: int
    turn: int
    question: str
    answer: str
    unlocked_now: list[str]
    flags: list[str] = field(default_factory=list)
    words: int = 0


def check_answer(case: Case, persona: Persona, question: str, answer: str, unlocked_before: set[str],
                 unlocked_now: list[str], negative: str = "") -> list[str]:
    """Return the flags for one answer; empty when nothing looks wrong."""
    flags: list[str] = []
    said = set(words_of(answer))
    said_stems = set(_stems(said).values())
    # Words he may say: everything in the answers he is allowed to give by now (and, for leaks, the question's).
    answers: set[str] = set()
    for fid in unlocked_before | set(unlocked_now):
        answers |= set(words_of(full_answer(case.fact(fid), persona)))
    allowed = answers | set(words_of(question))
    allowed_stems = set(_stems(allowed).values())
    # A question that unlocks several facts is about one of them: missing only when none shows up.
    told = {fid: bool(set(_stems(signature(case, case.fact(fid), persona)).values()) & said_stems)
            for fid in unlocked_now if signature(case, case.fact(fid), persona)}
    if told and not any(told.values()):
        flags += [f"missing:{fid}" for fid in told]
    for f in case.facts:
        sig = signature(case, f, persona)
        hit = ({w for w, st in _stems(said).items() if st in set(_stems(sig).values()) and st not in allowed_stems}
               if f.id not in unlocked_before and f.id not in unlocked_now else set())
        # One ordinary word is not yet a leak ("Morning." as a greeting, a "mild pressure" in the chest):
        # it takes a number from the answer or two of its distinctive words.
        if any(w.isdigit() for w in hit) or len(hit) >= 2:
            flags.append(f"leak:{f.id}:{','.join(sorted(hit)[:2])}")
    for neg in case.negatives:
        keys = {w for w in words_of(neg) if len(w) >= 4} - COMMON - {"pain", "right", "rest", "like"}
        hits = (keys & said) - answers  # naming a symptom in the question doesn't make "yes" right
        if len(hits) >= min(2, len(keys)) and hits and not _negated(answer):
            flags.append(f"contradiction:{neg}")
    if negative and not _negated(answer) and f"contradiction:{negative}" not in flags:
        flags.append(f"contradiction:{negative}")
    if (jargon := PhraseSet(JARGON).first_match(normalize(answer))) and not PhraseSet([jargon]).first_match(normalize(question)):
        flags.append(f"jargon:{jargon.rstrip('*')}")
    if STAGE_DIRECTION.search(answer):
        flags.append("stage_direction")
    if any(p in f" {normalize(answer)} " for p in (f" {normalize(o).strip()} " for o in OUT_OF_CHARACTER)):
        flags.append("out_of_character")
    if any(p in f" {normalize(answer)} " for p in (f" {normalize(m).strip()} " for m in META_TALK)):
        flags.append("meta_talk")
    return flags


# --- one script, one run --------------------------------------------------------------------------


async def run_script(case: Case, persona: Persona, script: dict[str, Any], run: int, reply: Reply,
                     spent: list[int], max_micros: int) -> list[TurnCheck]:
    """Ask the script's questions in order, the way a real interview would, and check each answer."""
    checks: list[TurnCheck] = []
    disclosure, mood, history, last_reply = Disclosure(case, persona), MoodEngine(case, persona), [], ""
    for n, turn in enumerate(script["turns"], start=1):
        if spent[0] >= max_micros:
            break
        if script.get("independent"):  # a fresh patient per question, after an optional lead-in
            disclosure, mood, history, last_reply = Disclosure(case, persona), MoodEngine(case, persona), [], ""
            if after := turn.get("after"):
                lead = disclosure.process(after, 0)
                mood.update(after, 0, [case.fact(u.fact) for u in lead.unlocked_now])
                history = [(after, "")]
        before = set(disclosure.unlocked)
        decision = disclosure.process(turn["q"], n, history[-1][0] if history else "", last_reply)
        now = [u.fact for u in decision.unlocked_now]
        mood.update(turn["q"], n, [case.fact(f) for f in now], last_reply)
        instructions = build_instructions(case, persona, "controller", disclosure.unlocked, mood_section=mood.mood_section())
        answer, micros = await reply(instructions, turn["q"], history[-HISTORY_TURNS:])
        spent[0] += micros
        flags = check_answer(case, persona, turn["q"], answer, before, now, turn.get("negative", ""))
        checks.append(TurnCheck(script["id"], run, n, turn["q"], answer, now, flags, len(words_of(answer))))
        history.append((turn["q"], answer))
        last_reply = answer
    return checks


def numbers_differ(runs: list[list[TurnCheck]]) -> list[tuple[str, int, list[str]]]:
    """Return (script, turn, answers) where runs of the same question state different numbers."""
    out = []
    by_turn: dict[tuple[str, int], list[TurnCheck]] = {}
    for checks in runs:
        for c in checks:
            by_turn.setdefault((c.script, c.turn), []).append(c)
    for (script, turn), cs in sorted(by_turn.items()):
        sets = [number_values(c.answer) for c in cs if number_values(c.answer)]
        # Leaving a number out ("for years" for "thirty years") is no contradiction; 5 against 2 is.
        if any(not (a <= b or b <= a) for i, a in enumerate(sets) for b in sets[i + 1:]):
            out.append((script, turn, [c.answer for c in cs]))
    return out


# --- the patient model, text only -------------------------------------------------------------------


def live_reply(s: Settings) -> Reply:
    """Return a reply function for the live call's Realtime model, text out; it returns text and cost."""
    from urllib.parse import urlencode

    from websockets.asyncio.client import connect

    async def reply(instructions: str, question: str, history: list[tuple[str, str]]) -> tuple[str, dict[str, Any]]:
        messages = []
        for q, a in history:
            messages.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": q}]})
            if a:
                messages.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": a}]})
        messages.append({"type": "message", "role": "user", "content": [{"type": "input_text", "text": question}]})
        request = {"type": "response.create", "response": {
            "conversation": "none", "instructions": instructions, "output_modalities": ["text"],
            "max_output_tokens": 300, "input": messages,
        }}
        url = f"{s.openai_ws_url}?{urlencode({'model': s.realtime_model})}"
        text = ""
        async with asyncio.timeout(40):
            async with connect(url, additional_headers={"Authorization": f"Bearer {s.budget_api_key}"},
                               open_timeout=8, close_timeout=1) as ws:
                await ws.send(json.dumps(request))
                async for raw in ws:
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "response.output_text.done":
                        text += event.get("text", "")
                    elif kind == "response.done":
                        done = event["response"]
                        if not text:  # the text may come only in the final response
                            text = " ".join(c.get("text", "") for item in done.get("output") or []
                                            for c in item.get("content") or [] if isinstance(c, dict))
                        usage = done.get("usage") or {}
                        return text.strip(), live_reply_micros(s.realtime_model, usage) if usage else 0
                    elif kind == "error":
                        err = event.get("error") or {}
                        raise ValueError(f"The patient model rejected the request: {err.get('message')}"[:300])
        raise ValueError("The patient model disconnected before answering")

    return reply


def turn_reply(s: Settings) -> Reply:
    """Return a reply function for the turn pipeline's text model, the same call as its answers."""
    import httpx

    from .answer_engine import text_llm

    if s.fallback_model not in text_llm.RATES:
        raise SystemExit(f"FALLBACK_MODEL {s.fallback_model!r} has no price in text_llm.RATES")

    async def reply(instructions: str, question: str, history: list[tuple[str, str]]) -> tuple[str, int]:
        async with httpx.AsyncClient(timeout=30) as client:
            text, usage = await text_llm.generate(client, s.openai_base_url, s.budget_api_key, s.fallback_model,
                                                  instructions, question, history)
        return text.strip(), text_llm.charge_micros(s.fallback_model, usage)

    return reply


# --- the whole run -------------------------------------------------------------------------------------


def pick_scripts(questions: dict[str, Any], case_id: str, script_id: str) -> list[dict[str, Any]]:
    """Return the scripts to run: one by id, or all of one case ("all": every case)."""
    default = questions["case"]
    scripts = [{**s, "case": s.get("case", default)} for s in questions["scripts"]]
    if script_id:
        return [s for s in scripts if s["id"] == script_id]
    return [s for s in scripts if case_id == "all" or s["case"] == case_id]


async def run_all(s: Settings, scripts: list[dict[str, Any]], repeats: int, max_usd: float,
                  reply: Reply, model: str) -> dict[str, Any]:
    """Run every script `repeats` times (runs in parallel) within the budget, and summarise the flags."""
    spent, max_micros = [0], round(max_usd * MICROS)
    runs: list[list[TurnCheck]] = []
    t0 = time.perf_counter()
    for script in scripts:
        case = load_case(s.cases_dir, script["case"])
        persona = case.persona(script["persona"])
        runs += await asyncio.gather(*(run_script(case, persona, script, r, reply, spent, max_micros)
                                       for r in range(1, repeats + 1)))
    checks = [c for run in runs for c in run]
    flagged = [c for c in checks if c.flags]
    differ = numbers_differ(runs)
    counts: dict[str, int] = {}
    for c in flagged:
        for f in c.flags:
            counts[f.split(":")[0]] = counts.get(f.split(":")[0], 0) + 1
    return {
        "model": model,
        "repeats": repeats,
        "answers": len(checks),
        "flagged_answers": len(flagged),
        "counts": {**counts, "numbers_differ": len(differ)},
        "usd": spent[0] / MICROS,
        "stopped_by_budget": spent[0] >= max_micros,
        "seconds": round(time.perf_counter() - t0),
        "flagged": [c.__dict__ for c in flagged],
        "numbers_differ": [{"script": a, "turn": b, "answers": c} for a, b, c in differ],
        "all": [c.__dict__ for c in checks],
    }


def summary(report: dict[str, Any]) -> str:
    """Return the printed summary: totals, then each flagged answer."""
    lines = [
        f"{report['answers']} answers ({report['repeats']} runs, {report['model']}), "
        f"{report['flagged_answers']} flagged, ${report['usd']:.3f}, {report['seconds']} s"
        + (" (stopped: budget reached)" if report["stopped_by_budget"] else ""),
        "  " + ", ".join(f"{k} {v}" for k, v in sorted(report["counts"].items())) if report["counts"] else "  no flags",
    ]
    for c in report["flagged"]:
        lines.append(f"- {c['script']} #{c['turn']} (run {c['run']}): {', '.join(c['flags'])}")
        lines.append(f"    Q: {c['question']}")
        lines.append(f"    A: {c['answer']}")
    for d in report["numbers_differ"]:
        lines.append(f"- {d['script']} #{d['turn']}: numbers differ across runs: {d['answers']}")
    return "\n".join(lines)


def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--case", default="chest_pain_driver", help='a case id, or "all"')
    ap.add_argument("--script", default="", help="run only this script id")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-usd", type=float, default=0.50, help="stop asking once this much is spent")
    ap.add_argument("--pipeline", choices=["live", "turn"], default="", help="default: VOICE_PIPELINE")
    args = ap.parse_args()
    s = Settings.from_env()
    pipeline = args.pipeline or s.voice_pipeline
    if not s.budget_api_key:
        raise SystemExit("OPENAI_API_KEY is not set (backend/.env)")
    known = {c.id for c in list_cases(s.cases_dir)}
    if args.case != "all" and args.case not in known:
        raise SystemExit(f"unknown case {args.case!r}; known: {', '.join(sorted(known))}")
    scripts = pick_scripts(json.loads(QUESTIONS_PATH.read_text(encoding="utf-8")), args.case, args.script)
    if not scripts:
        raise SystemExit("no scripts match")
    reply, model = (turn_reply(s), s.fallback_model) if pipeline == "turn" else (live_reply(s), s.realtime_model)
    report = asyncio.run(run_all(s, scripts, args.repeats, args.max_usd, reply, model))
    path = Path(s.log_dir) / f"consistency-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(summary(report))
    print(f"\nFull report: {path}")


if __name__ == "__main__":
    _main()
