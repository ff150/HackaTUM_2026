"""Runs the dataset against the fallback model exactly as the turn pipeline builds its request.

Mirrors backend/app/turn_pipeline.py `_text_answer`: production `build_instructions` (controller mode, the
facts unlocked so far), the same extra instruction block, the current mood section, the last six history
turns, the same endpoint and output cap. The answer bank is bypassed on purpose: this tests only what the
bank cannot answer. Reference answers and ground truth never enter the request (a test pins this).
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.controller import ControllerSession
from app.prompt import build_instructions
from patient_sim.contracts import Turn
from patient_sim.phase1_context import resolve_question
from patient_sim.phase5_fallback import text_llm

from .clients import Ctx, FALLBACK_MAX_OUTPUT, openai_complete
from .common import load_case_and_persona

# Copied verbatim from turn_pipeline._text_answer (tests/test_framework.py checks it is still there).
PIPELINE_SUFFIX = ("\nWhen asked something unrelated to your care, sound briefly puzzled and give a short, "
                   "harmless answer or ask why it matters. Politely decline intrusive personal questions. "
                   "Health worries and social or medical history relevant to your care are fair questions. "
                   "Keep your medical history grounded in the case. For follow-ups, use the most recent "
                   "relevant question and answer to identify the subject. Stay on that subject and ask "
                   "what the doctor means if the reference is unclear.\n")


def conversation(history: list[tuple[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for q, a in history:
        out.append({"role": "student", "text": q})
        if a:
            out.append({"role": "patient", "text": a})
    return out


def messages_for(question: str, history: list[tuple[str, str]]) -> list[dict[str, str]]:
    """text_llm.generate: the last six exchanges, then the question."""
    msgs: list[dict[str, str]] = []
    for q, a in history[-6:]:
        msgs.append({"role": "user", "content": q})
        if a:
            msgs.append({"role": "assistant", "content": a})
    msgs.append({"role": "user", "content": question})
    return msgs


def run_item(ctx: Ctx, item: dict, model: str, temperature: float | None) -> dict:
    case, persona = load_case_and_persona()
    controller = ControllerSession(case, persona, delivery="instructions", log=lambda *a, **k: None)
    history: list[tuple[str, str]] = []
    turns: list[dict[str, Any]] = []
    for i, raw in enumerate(item["turns"]):
        tid = f"t{i}"
        seconds = max(1.0, len(raw.split()) / 2.5)  # a natural speaking pace: no pace signal for the mood
        controller.handle({"type": "input_audio_buffer.speech_stopped", "audio_start_ms": 0, "audio_end_ms": round(seconds * 1000)})
        controller.handle({"type": "input_audio_buffer.committed", "item_id": tid})
        controller.handle({"type": "conversation.item.input_audio_transcription.completed", "item_id": tid,
                           "transcript": raw, "ignored": False})
        question = controller.disclosure.answer_question(raw)
        resolved = resolve_question(question, [Turn(**t) for t in conversation(history)])
        effective = resolved or question
        instructions = build_instructions(case, persona, "controller", controller.unlocked) + PIPELINE_SUFFIX
        instructions += f"\n{controller.mood.mood_section()}\n"
        messages = messages_for(effective, history)
        if len(instructions) + sum(len(m["content"]) for m in messages) > text_llm.MAX_INPUT_CHARS:
            raise RuntimeError("prompt too long")
        res = openai_complete(ctx, "fallback", model, instructions, messages, FALLBACK_MAX_OUTPUT, temperature,
                              label=f"{item['id']}#{i}")
        controller.last_patient_reply = res.text
        history.append((question, res.text))
        history[:] = history[-8:]
        turns.append({"question": raw, "effective_question": effective, "reply": res.text,
                      "unlocked": sorted(controller.unlocked), "cached": res.cached, "usd": res.usd,
                      "tokens_in": res.n_in, "tokens_out": res.n_out})
    return {"id": item["id"], "set": item["set"], "model": model, "temperature": temperature, "turns": turns}


def run_all(ctx: Ctx, items: list[dict], model: str, temperature: float | None, workers: int = 4,
            progress=print) -> tuple[list[dict], dict[str, str]]:
    results: dict[str, dict] = {}
    failures: dict[str, str] = {}

    def one(it: dict):
        try:
            return it["id"], run_item(ctx, it, model, temperature), None
        except SystemExit:
            raise
        except Exception as e:  # keep going: the cache holds everything that finished
            return it["id"], None, f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for n, (iid, rec, err) in enumerate(pool.map(one, items), 1):
            if err:
                failures[iid] = err
                progress(f"[{n}/{len(items)}] {iid} FAILED {err}")
            else:
                results[iid] = rec
                if n % 10 == 0 or n == len(items):
                    progress(f"[{n}/{len(items)}] done; {ctx.ledger.summary()}")
    out = [results[i["id"]] for i in items if i["id"] in results]
    if failures:
        progress(f"{len(failures)} item(s) failed: " + "; ".join(f"{k}: {v}" for k, v in list(failures.items())[:5]))
    return out, failures
