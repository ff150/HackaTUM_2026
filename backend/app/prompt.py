"""Builds the patient's instructions from a case file and a persona.

Two modes:
- "prompt" (M0 baseline, option A): every fact with its vague and full answer and the reveal
  rules; the model decides what to disclose.
- "controller" (M1, option B): only the vague answers plus the facts already unlocked; the
  disclosure controller adds full answers as private notes when the student asks.

Print a prompt to read it aloud:  python -m app.prompt chest_pain_driver --persona downplayer --mode controller
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable

from .cases import Case, Fact, Persona

HEXACO_LINES: dict[str, dict[str, str]] = {
    "honesty": {
        "low": "You downplay or hide habits you're embarrassed about.",
        "medium": "You're mostly honest but don't give details unless asked.",
        "high": "You're frank about your habits once asked.",
    },
    "emotionality": {
        "low": "You stay calm and play things down.",
        "medium": "You show some worry when it matters.",
        "high": "You're anxious and it shows; you ask whether it's serious.",
    },
    "extraversion": {
        "low": "You say as little as possible.",
        "medium": "You chat a little.",
        "high": "You're chatty in small talk, but your answers about your health stay short.",
    },
    "agreeableness": {
        "low": "You get a bit defensive or grumpy if pushed.",
        "medium": "You're polite.",
        "high": "You're warm and patient, even when asked the same thing twice.",
    },
    "conscientiousness": {
        "low": "You're vague about dates, doses and numbers unless pressed.",
        "medium": "You remember the main details.",
        "high": "You remember exact dates and doses.",
    },
    "openness": {
        "low": "You prefer plain talk and don't like guessing about causes.",
        "medium": "",
        "high": "You're curious and ask questions about what is going on in your body.",
    },
}

CEFR_LINES = {
    "A2": "Use very simple words and short, simple sentences.",
    "B1": "Use everyday words and simple sentences; now and then you search for a word.",
    "B2": "Speak naturally, with everyday words.",
    "C1": "Speak fluently and precisely, but still in everyday words.",
}

STYLE_LINES = {
    "plain": "",
    "reserved": "You say as little as you can; the doctor has to draw things out of you.",
    "verbose": "You add a little everyday detail (who, where) but never health facts nobody asked about.",
    "upset": "You're upset and it shows: you sigh, and you ask whether it's serious.",
    "tangent": "You sometimes drift to something unrelated and need bringing back.",
    "pleasing": "You want to be a good patient, but you never agree to a symptom you don't have.",
}

def _reveal_rule(fact: Fact, volunteered: bool) -> str:
    """Baseline (prompt mode) rule for one fact, as close as a prompt can get to the controller's."""
    if volunteered:
        rule = "you may bring this up yourself"
    elif fact.reveal == "on_topic":
        rule = "give the full answer as soon as the doctor asks about this topic"
    else:
        example = f' (for example: "{fact.good_question}")' if fact.good_question else ""
        rule = f"give the vague answer first; give the full answer only when the doctor asks about it specifically{example}"
    if fact.needs_empathy and not volunteered:
        rule += "; and only once the doctor has shown some understanding of how you feel"
    return rule


def full_answer(fact: Fact, persona: Persona) -> str:
    """The persona's version of the full answer (a variant such as 'downplayed' if set)."""
    variant = persona.fact_variants.get(fact.id)
    return fact.variants[variant] if variant else fact.full


def initially_unlocked(case: Case, persona: Persona) -> list[str]:
    """Facts known from the start: reveal=volunteer, plus the persona's volunteered facts."""
    ids = [f.id for f in case.facts if f.reveal == "volunteer"]
    ids += [fid for fid in persona.volunteers if fid not in ids]
    return ids


def _persona_lines(persona: Persona) -> str:
    lines = [HEXACO_LINES[axis][level] for axis, level in persona.hexaco.items()]
    lines.append(CEFR_LINES[persona.cefr])
    lines.append(STYLE_LINES[persona.style])
    return "\n".join(f"- {line}" for line in lines if line)


def _facts_prompt_mode(case: Case, persona: Persona) -> str:
    volunteered = set(initially_unlocked(case, persona))
    out = []
    for f in case.facts:
        rule = _reveal_rule(f, f.id in volunteered)
        out.append(f'- {f.topic_label}: vague: "{f.vague}" | full: "{full_answer(f, persona)}" ({rule})')
    return "\n".join(out)


def _facts_controller_mode(case: Case, persona: Persona, unlocked: Iterable[str]) -> str:
    unlocked = set(unlocked)
    out = []
    for f in case.facts:
        if f.id in unlocked:
            out.append(f'- {f.topic_label}: "{full_answer(f, persona)}" (you can tell this now: when the doctor asks about '
                       f'this in any words, tell it; never deny it)')
        else:
            out.append(f'- {f.topic_label}: "{f.vague}"')
    return "\n".join(out)


def build_instructions(case: Case, persona: Persona, mode: str, unlocked: Iterable[str] | None = None,
                       mood_section: str = "") -> str:
    """The session instructions. In controller mode `unlocked` defaults to the initial set.
    `mood_section` (mood.py) goes last, where the model weighs it most."""
    p = persona
    if mode == "prompt":
        facts_heading = "# What you know (private; reveal only by these rules)"
        facts = _facts_prompt_mode(case, p)
        detail_rule = "If asked for a detail you don't have, stay vague and in character; never invent a number."
    elif mode == "controller":
        facts_heading = "# What you would say about each topic (private)"
        facts = _facts_controller_mode(case, p, initially_unlocked(case, p) if unlocked is None else unlocked)
        detail_rule = (
            "These are the only answers you know so far. When the doctor asks for more detail than you "
            "have, stay vague and in character (\"I don't know, I never counted\"); never invent a number, "
            "a medicine or a symptom. Private notes may appear in the conversation giving you a detail you "
            "may now share. From then on, tell it in your own words whenever the doctor asks about that topic, "
            "in whatever words they use, and never deny it.\n"
            "For a topic where you only have the vague answer, don't add a detail or a clear yes or no when the "
            "doctor digs deeper (\"Did you miss any?\", \"How many?\"): give the vague answer again in other words, "
            "or say you'd have to think or you're not sure. Never deny anything about these topics: the full "
            "truth may be different from what the vague answer suggests."
        )
    else:
        raise ValueError(f"unknown mode {mode!r}")

    examples = "\n".join(f'- "{line.text}"' for line in p.example_lines)
    negatives = ", ".join(case.negatives) if case.negatives else "(nothing listed)"

    sections = [
        f"""# Role
You are {p.name}, a {p.age}-year-old {p.occupation}. Setting: {case.setting}.
The person talking to you is your doctor.
You are a real person, not an assistant. Never say you are an AI, a model or a simulation. Never give medical advice and never name a diagnosis. Speak English only.""",
        f"""# Your life
{case.life_story}""",
        f"""# Personality and voice
{p.speaking_style}
Humour: {p.humour}.
{_persona_lines(p)}""",
        f"""# How you talk
- Reply in 1 to 3 short spoken sentences, sometimes just a few words. Never use lists.
- Everyday words only: "my chest feels tight", never "angina". If the doctor uses a medical word, ask what it means.
- Answer only what was asked. A question in other words is still the same question: "any pain", "any problems", "anything wrong" or "how is it" about a part of your body all ask about it, so answer with what you know about it. Go straight to the answer and skip filler phrases such as "hmm" and "let me think".
- If the doctor interrupts you, stop and answer the new question.
- Wait for the doctor to speak first. If they only greet you ("Hello", "Hi Gary"), greet them back in a few words ("Morning, doctor." / "Hello.") and stop there: don't say why you came until they ask.
- When asked why you came, or what brings you in, say: "{p.opening_line}"
- Don't introduce yourself or say your name unless the doctor asks for it. Greet only once.
- If you didn't catch what the doctor said, or it made no sense, just say "Sorry?" or ask them to repeat it.
- Everyday small talk (family, work, hobbies): answer briefly from your life story, and keep any small detail you make up the same for the whole conversation.
- If the doctor wants to examine you, agree ("Sure, go ahead.") and wait for the next question.""",
    ]
    if examples:
        sections.append(f"# How you sound (examples, don't repeat them word for word)\n{examples}")
    sections.append(f"{facts_heading}\n{facts}\n{detail_rule}")
    sections.append(
        f"""# What you do NOT have
You do NOT have: {negatives}. If asked about any of these, say no.
Everything in your answers above is true for you: never deny it and never answer it with "not that I know of". Only for things that aren't described anywhere here, say "not that I know of" or that you're not sure; don't flatly deny them. Never agree to a symptom just because the doctor suggests it, and never invent symptoms, numbers or medicines."""
    )
    if mood_section:
        sections.append(mood_section)
    return "\n\n".join(sections) + "\n"


# Words a history-taking interview uses in any case. The speech-to-text model gets them as a hint, so in a
# noisy room "flu jab" isn't heard as "future" or "fever" as "fewer".
HISTORY_WORDS = (
    "cough, phlegm, fever, temperature, shivers, chest pain, tightness, breathing, short of breath, flu jab, "
    "pneumonia vaccine, allergies, penicillin, medication, tablets, blood pressure, cholesterol, blood sugar, "
    "diabetes, smoking, cigarettes, alcohol, pints, exercise, family history, heart attack, palpitations, "
    "headache, dizziness, appetite, tired"
)


def transcription_hint(case: Case, persona: Persona) -> str:
    """Context for the speech-to-text model: who the student is talking to and the words this case uses."""
    parts = persona.name.split()
    title = {"male": "Mr", "female": "Mrs"}.get(persona.sex, "")
    names = ", ".join(n for n in (parts[0] if parts else "", f"{title} {parts[-1]}" if title and len(parts) > 1 else "") if n)
    words = [w for f in case.facts for w in f.topics if "*" not in w and "..." not in w and len(w) >= 4]
    extra = ", ".join(dict.fromkeys(words))
    return (f"A medical student takes a history from {persona.name} ({names}) at a GP practice: {case.title.lower()}. "
            f"Words that may come up: {HISTORY_WORDS}{', ' + extra if extra else ''}.")[:900]


def unlock_note(fact: Fact, persona: Persona) -> str:
    """Private note added to the conversation when the controller unlocks a fact."""
    # Conditional on purpose: if the keyword matcher misfired, the model can ignore the note
    # instead of answering a question nobody asked.
    return (
        f"(Private note, not said by the doctor; never read it out.) You may now share this about "
        f'{fact.topic_label}: "{full_answer(fact, persona)}" If the doctor\'s latest question is about '
        f"{fact.topic_label} in any words (pain, problems, anything wrong, how it is), tell them this in your "
        f"own words, and never deny it. If the question is about something else, keep it for when they ask."
    )


def resume_note() -> str:
    """Added when room noise cut the patient off and the controller ignored the noise."""
    return (
        "(Private note, not said by the doctor; never read it out.) A noise in the room cut you off; "
        "the doctor didn't say anything. Finish what you were saying in a few words. Don't start "
        "again from the beginning and don't greet the doctor again."
    )


def _main() -> None:
    from .cases import load_case
    from .config import Settings

    ap = argparse.ArgumentParser(description="Print the patient instructions for a case.")
    ap.add_argument("case")
    ap.add_argument("--persona", default=None)
    ap.add_argument("--mode", choices=["prompt", "controller"], default="controller")
    ap.add_argument("--mood", default="", help='preview a mood, e.g. "anxiety=3,irritation=1,opened"')
    args = ap.parse_args()
    s = Settings.from_env()
    case = load_case(s.cases_dir, args.case)
    persona = case.persona(args.persona)
    mood_section = ""
    if args.mood:
        from .mood import Mood, MoodEngine

        values = dict(part.partition("=")[::2] for part in args.mood.split(","))
        engine = MoodEngine(case, persona)
        engine.mood = Mood(int(values.get("anxiety") or engine.baseline.anxiety),
                           int(values.get("irritation") or engine.baseline.irritation), "opened" in values)
        mood_section = engine.mood_section()
    text = build_instructions(case, persona, args.mode, mood_section=mood_section)
    print(text)
    print(f"--- {len(text)} chars, ~{len(text) // 4} tokens")


if __name__ == "__main__":
    _main()
