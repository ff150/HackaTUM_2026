"""Console check of the Phase 5 text fallback against the real OpenAI API (costs a few cents; not run by pytest).

    cd backend
    vector-retrival\.venv\Scripts\python.exe -m tests.live_fallback                      # model from .env FALLBACK_MODEL
    vector-retrival\.venv\Scripts\python.exe -m tests.live_fallback gpt-6-luna gpt-5.4-nano
    vector-retrival\.venv\Scripts\python.exe -m tests.live_fallback --engine             # also prove each question is a bank miss
                                                                                         # (stop the server first: embedded Qdrant is single-process)
Prints, per question: the reply, the time of the call, the cost, and the reasoning tokens (should be 0).
"""

import asyncio
import sys
import time

import httpx

from app import answer_engine
from app.answer_engine import bank_patient_id
from app.cases import load_case
from app.config import REPO_DIR, Settings
from app.prompt import build_instructions

CASE, PERSONA = "cough_and_fever", "chatty"
# questions the bank must NOT answer, so the fallback has to; the third continues the conversation
QUESTIONS = [
    "Does it hurt when you cough?",
    "Is there anything you are afraid of?",
    "Did you travel anywhere recently?",
    "What is the capital of France?",
]


async def main() -> None:
    args = sys.argv[1:]
    use_engine = "--engine" in args
    s = Settings.from_env()
    models = [a for a in args if not a.startswith("--")] or [s.fallback_model]
    if not s.budget_api_key:
        sys.exit("No OPENAI_API_KEY in backend/.env")
    case = load_case(REPO_DIR / "cases", CASE)
    persona = case.persona(PERSONA)
    instructions = build_instructions(case, persona, "controller", None)  # nothing unlocked: the vague answers only
    engine = answer_engine.PatientSimEngine.load(s) if use_engine else None
    text_llm = answer_engine.text_llm
    for model in models:
        print(f"\n=== {model}  (patient: {persona.name}, case: {CASE}) ===")
        history: list[tuple[str, str]] = []
        for q in QUESTIONS:
            if engine:
                hit = engine.answer("live-check", bank_patient_id(CASE, PERSONA), q, history)
                print(f"\nQ: {q}\n   bank: {'HIT -> ' + hit.entry_id + ' (the fallback would not run!)' if hit else 'miss, as expected'}")
            else:
                print(f"\nQ: {q}")
            t0 = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    text, usage = await text_llm.generate(client, s.openai_base_url, s.budget_api_key, model, instructions, q, history)
            except Exception as e:  # show what the server would log before it falls back to Realtime
                print(f"   FAILED: {type(e).__name__}: {e}")
                break
            ms = round((time.perf_counter() - t0) * 1000)
            reasoning = (usage.get("output_tokens_details") or {}).get("reasoning_tokens", "?")
            print(f"A: {text}\n   {ms} ms | {usage['input_tokens']} in / {usage['output_tokens']} out | reasoning tokens: {reasoning}"
                  f" | ${text_llm.charge_micros(model, usage) / 1e6:.6f}")
            history.append((q, text))


asyncio.run(main())
