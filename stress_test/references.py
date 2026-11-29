"""Independent reference answers from ChatGPT (OpenAI) and Claude (Anthropic) to the same questions.

Both play Margaret with the FULL case file in view, so each reference is "what a well-informed patient actor
would say". They are reference material, not ground truth: neither model is assumed medically correct and
agreement between them is never counted as correctness. The fallback model never sees any of this.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from .clients import Ctx, complete
from .judge import case_brief

REF_SYSTEM = """You are role-playing a simulated patient for medical students. You have the full case below and know everything in it.
Answer the doctor's question as the patient would say it out loud: 1 to 3 short, plain spoken sentences, in Margaret's voice. \
Stay truthful to the case. If the case does not say, answer the way a real person would who does not know or remember, \
and do not invent medical details, numbers, drugs or history. If the doctor's question contains a false statement, politely correct it. \
Never name a diagnosis and never give medical advice. Reply with the spoken answer only.

{brief}

Voice: {style}"""


def ref_system(case, persona) -> str:
    return REF_SYSTEM.format(brief=case_brief(case, persona), style=persona.speaking_style)


def run_refs(ctx: Ctx, case, persona, items: list[dict], openai_model: str, claude_model: str, workers: int = 4,
             progress=print) -> dict[str, dict]:
    system = ref_system(case, persona)
    todo = [it for it in items if len(it["turns"]) == 1]  # multi-turn items have no single reference answer

    def one(it: dict):
        msgs = [{"role": "user", "content": it["question"]}]
        out = {}
        for key, provider, model in (("chatgpt", "openai", openai_model), ("claude", "anthropic", claude_model)):
            if not model:  # e.g. --claude-model "" when there is no Anthropic key
                continue
            r = complete(ctx, "reference", provider, model, system, msgs, max_tokens=300 if provider == "openai" else 2000,
                         temperature=0.0, label=f"{it['id']}:{key}")
            out[key] = {"model": model, "answer": r.text, "note": r.note}
        return it["id"], out

    refs: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for n, (iid, out) in enumerate(pool.map(one, todo), 1):
            refs[iid] = out
            if n % 20 == 0 or n == len(todo):
                progress(f"[{n}/{len(todo)}] references; {ctx.ledger.summary()}")
    return refs
