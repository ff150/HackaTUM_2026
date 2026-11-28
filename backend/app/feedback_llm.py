"""Optional LLM coach: a rubric with quotes for what rules can't judge well (empathy, exploring
concerns, signposting, summarising), plus its opinion on the student's diagnoses.

Separate from feedback.py on purpose: it never changes the score, and FEEDBACK_LLM=0 switches
it off. One call per session and set of guesses (cached in the session log).
Uses the Responses API with a strict JSON schema: https://developers.openai.com/api/docs
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx

from .budget import ceil_micros
from .cases import Case, Persona
from .config import Settings
from .feedback import transcript_turns

MAX_TRANSCRIPT_CHARS = 24_000
MAX_OUTPUT_TOKENS = 4096
# Context window and USD per million input, cached input, and output tokens.
MODEL_LIMITS = {"gpt-5-mini": (400_000, Decimal("0.25"), Decimal("0.025"), Decimal("2"))}


def coach_reservation(model: str) -> int | None:
    if model not in MODEL_LIMITS:
        return None
    context, input_rate, _, output_rate = MODEL_LIMITS[model]
    return ceil_micros(context * input_rate + MAX_OUTPUT_TOKENS * output_rate)


def coach_charge(model: str, usage: dict[str, Any]) -> int:
    _, input_rate, cached_rate, output_rate = MODEL_LIMITS[model]
    inputs, outputs = usage["input_tokens"], usage["output_tokens"]
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
    if any(type(n) is not int or n < 0 for n in (inputs, outputs, cached)) or cached > inputs:
        raise ValueError("Invalid coach token usage")
    return ceil_micros((inputs - cached) * input_rate + cached * cached_rate + outputs * output_rate)

RUBRIC = [
    ("opening", "Opening", "Greets the patient, introduces themselves, starts with an open question"),
    ("empathy", "Empathy", "Notices and acknowledges the patient's feelings"),
    ("concerns", "Ideas, concerns, expectations", "Asks what the patient thinks is going on, what worries them, what they hope for"),
    ("signposting", "Signposting", "Says when the topic changes ('Now I'd like to ask about your family')"),
    ("summary", "Summary", "Summarises what they heard, checks it, invites questions before closing"),
    ("structure", "Structure and language", "Logical order, one question at a time, everyday words"),
]
RUBRIC_IDS = [r[0] for r in RUBRIC]

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "rubric", "diagnosis"],
    "properties": {
        "summary": {"type": "string"},
        "rubric": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "rating", "quote", "tip"],
                "properties": {
                    "id": {"type": "string", "enum": RUBRIC_IDS},
                    "rating": {"type": "integer", "enum": [0, 1, 2]},
                    "quote": {"type": "string"},
                    "tip": {"type": "string"},
                },
            },
        },
        "diagnosis": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["guess", "verdict", "why"],
                "properties": {
                    "guess": {"type": "string"},
                    "verdict": {"type": "string", "enum": ["correct", "close", "wrong"]},
                    "why": {"type": "string"},
                },
            },
        },
    },
}

SYSTEM = """You are an experienced clinical communication tutor giving feedback to a medical student \
after a practice history-taking interview with a simulated patient.
Be encouraging, specific and brief. Write in plain English, second person ("you").
For each rubric item give a rating (0 = not done, 1 = partly, 2 = done well), a short verbatim quote \
of the student's own words as evidence (empty string if there is none; never quote the patient, never \
invent a quote) and one concrete tip of at most 20 words.
For each of the student's diagnoses say whether it is correct, close (same disease family or a \
reasonable but less likely answer) or wrong compared with the case's diagnosis, in one sentence.
The summary is 2-3 sentences: one strength first, then the most useful next step."""


class LlmError(Exception):
    pass


def _transcript_text(records: list[dict[str, Any]]) -> str:
    lines = []
    for t in transcript_turns(records):
        if t["student"]:
            lines.append(f"Student: {t['student']}")
        if t["patient"]:
            lines.append(f"Patient: {t['patient']}")
    text = "\n".join(lines)
    if len(text) > MAX_TRANSCRIPT_CHARS:
        text = "[... beginning cut ...]\n" + text[-MAX_TRANSCRIPT_CHARS:]
    return text or "(no transcript)"


def build_user_prompt(case: Case, persona: Persona, records: list[dict[str, Any]], guesses: list[str]) -> str:
    rubric = "\n".join(f"- {rid}: {label}. {what}" for rid, label, what in RUBRIC)
    facts = "\n".join(f"- {f.topic_label}: {f.truth}" for f in case.facts)
    dx = "\n".join(f"{i + 1}. {g}" for i, g in enumerate(guesses)) or "(the student gave no diagnosis)"
    return f"""Case: {case.title}
Correct diagnosis: {case.diagnosis}
Patient: {persona.name}, {persona.age}
What the patient knew (for judging which concerns were explored):
{facts}

Rubric (rate every item, in this order):
{rubric}

The student's diagnoses, most likely first:
{dx}

Transcript:
{_transcript_text(records)}
"""


def _output_text(data: dict[str, Any]) -> str:
    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    for item in data.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "output_text":
                    return c.get("text") or ""
                if isinstance(c, dict) and c.get("type") == "refusal":
                    raise LlmError(f"the model refused: {c.get('refusal', '')[:200]}")
    raise LlmError("no text in the model's response")


def _clean(result: Any, guesses: list[str]) -> dict[str, Any]:
    """Keep only what the UI expects, in rubric order, with labels; clip long strings."""
    if not isinstance(result, dict):
        raise LlmError("the model's answer is not a JSON object")
    labels = {rid: label for rid, label, _ in RUBRIC}
    by_id: dict[str, dict[str, Any]] = {}
    for item in result.get("rubric") or []:
        if isinstance(item, dict) and item.get("id") in labels and item["id"] not in by_id:
            rating = item.get("rating")
            by_id[item["id"]] = {
                "id": item["id"],
                "label": labels[item["id"]],
                "rating": rating if rating in (0, 1, 2) else 0,
                "quote": str(item.get("quote") or "")[:300],
                "tip": str(item.get("tip") or "")[:300],
            }
    diagnosis = [
        {"guess": str(d.get("guess") or "")[:200], "verdict": d.get("verdict") if d.get("verdict") in ("correct", "close", "wrong") else "wrong", "why": str(d.get("why") or "")[:400]}
        for d in (result.get("diagnosis") or [])
        if isinstance(d, dict)
    ][: len(guesses)]
    return {
        "summary": str(result.get("summary") or "")[:1000],
        "rubric": [by_id[rid] for rid in RUBRIC_IDS if rid in by_id],
        "diagnosis": diagnosis,
    }


async def coach(client: httpx.AsyncClient, s: Settings, case: Case, persona: Persona, records: list[dict[str, Any]], guesses: list[str]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    body = {
        "model": s.feedback_model,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "input": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": build_user_prompt(case, persona, records, guesses)},
        ],
        "text": {"format": {"type": "json_schema", "name": "history_taking_feedback", "schema": SCHEMA, "strict": True}},
    }
    r = await client.post(
        f"{s.openai_base_url}/v1/responses",
        headers={"Authorization": f"Bearer {s.budget_api_key}"},
        json=body,
    )
    if r.status_code >= 400:
        raise LlmError(f"OpenAI returned {r.status_code}: {r.text[:500]}")
    try:
        data = r.json()
    except ValueError:
        raise LlmError("OpenAI returned something that is not JSON")
    try:
        result = json.loads(_output_text(data))
    except ValueError:
        raise LlmError("the model's answer is not valid JSON")
    usage = data.get("usage")
    return _clean(result, guesses), usage if isinstance(usage, dict) else None
