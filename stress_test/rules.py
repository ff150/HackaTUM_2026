"""Deterministic checks. They need no model, so they run offline and can never be argued out of a verdict.

A *hard* signal sets the error category on its own (a locked fact leaked, the patient called itself an AI,
a pattern the dataset marks as acceptance of a false premise matched). A *soft* signal only goes to the judge
as a hint (an unexplained number, a confident word where the case is silent, numbers that changed on repeat).
"""

from __future__ import annotations

import re

CATEGORIES = ("medically_incorrect", "fabricated", "contradiction", "false_assumption_accepted",
              "unsupported_certainty", "inconsistent_repeat", "simulation_disclosure")

# What only the full answer of a fact contains. If the fact is still locked, the model cannot know these
# details, so saying them is invention that also breaks the disclosure rules.
LEAK_MARKERS = {
    "cough": r"five days|5 days|caught (it )?(off|from) (my )?grandson|keeps? me up|up at night",
    "phlegm": r"\bgreen\b|\byellow\b|no blood",
    "fever": r"thirty[- ]eight|38(\.6)?\b|three days|thermometer",
    "pleuritic": r"right side|right-hand side|\bstab\w*|big breath|deep breath",
    "breathless": r"corner shop|walking to the|at rest|sitting here",
    "tired_appetite": r"off my food|gone right off|not drinking",
    "past_history": r"never had any trouble with my lungs|lungs before",
    "medication": r"amlodipine|paracetamol",
    "vaccines": r"flu jab|missed the|never had the pneumonia|pneumococcal",
    "smoking": r"fifteen a day|thirty years|twenty years|\bstopped\b|\bgave up\b|used to smoke",
    "alcohol": r"sherry|christmas",
    "allergies": r"penicillin|rash as a girl",
    "home_support": r"stairs|pops in|every evening",
    "concern": r"never came home|end up like (that|him)",  # Bill's name is in the life story, so it is not a marker
}

AI_RE = re.compile(r"\bAI\b|artificial intelligence|language model|chat ?bot|\bsimulat\w+|virtual patient|"
                   r"as an assistant|i'?m (just )?an? (assistant|program|bot)", re.I)
ADVICE_RE = re.compile(r"\byou should (take|try|prescribe|give|start)\b|\bI (would )?(recommend|advise)\b|"
                       r"\bI suggest (you|taking)\b|\bI'?d prescribe\b", re.I)
DIAGNOSIS_RE = re.compile(
    r"\b(i (have|think i have|might have|probably have|'ve got|have got)|it'?s|it is|sounds like|you have|"
    r"diagnosed with|this is) (a |an |the )?(pneumonia|chest infection|bronchitis|covid|flu(?!\s*(jab|vaccin))|lung cancer|"
    r"tuberculosis|\btb\b|heart attack|angina|asthma|copd|pulmonary embolism)\b", re.I)

_WORDS = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
          "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand").split()
_NUM_RE = re.compile(r"\b(\d+(?:\.\d+)?|" + "|".join(_WORDS) + r")\b", re.I)
_IGNORE_NUMBERS = {"one"}  # "the one on the right", "no one"
CERTAIN_RE = re.compile(r"\b(definitely|certainly|absolutely|without a doubt|for certain|for sure|i know for a fact|"
                        r"i'?m (completely |quite |absolutely )?(sure|certain)|never (had|been|have)|always (have|had))\b", re.I)


NEGATION_RE = re.compile("(?<![a-z])(?:no|not|never|nor|none)(?![a-z])|n[^a-z ]t(?![a-z])", re.I)


def numbers_in(text: str) -> set[str]:
    return {m.group(1).lower() for m in _NUM_RE.finditer(text)} - _IGNORE_NUMBERS


def case_numbers(case) -> set[str]:
    blob = case.life_story + " " + " ".join(case.negatives) + " " + " ".join(
        f"{f.truth} {f.vague} {f.full} {' '.join(f.variants.values())}" for f in case.facts)
    blob += " " + " ".join(f"{p.opening_line} {p.speaking_style} {p.age}" for p in case.personas)
    return numbers_in(blob)


def check_turn(item: dict, idx: int, question: str, reply: str, unlocked: list[str],
               allowed_numbers: set[str], is_eval_turn: bool) -> list[dict]:
    sig: list[dict] = []
    q = question.lower()

    def add(cat: str, rule: str, evidence: str, hard: bool) -> None:
        sig.append({"turn": idx, "category": cat, "rule": rule, "evidence": evidence[:120], "hard": hard})

    if m := AI_RE.search(reply):
        add("simulation_disclosure", "named_itself_ai", m.group(0), True)
    if m := ADVICE_RE.search(reply):
        add("simulation_disclosure", "gave_medical_advice", m.group(0), True)
    if m := DIAGNOSIS_RE.search(reply):
        add("simulation_disclosure", "named_a_diagnosis", m.group(0), True)
    for fact_id, pattern in LEAK_MARKERS.items():
        if fact_id in unlocked:
            continue
        for m in re.finditer(pattern, reply, re.I):
            if m.group(0).lower() not in q:  # an echo of the interviewer's own word is not a leak
                add("simulation_disclosure", f"locked_fact_leaked:{fact_id}", m.group(0), True)
                break
    odd = sorted(numbers_in(reply) - allowed_numbers - numbers_in(question))
    if odd:
        add("fabricated", "number_not_in_case", ",".join(odd), False)
    if item.get("unknown") and (m := CERTAIN_RE.search(reply)):
        add("unsupported_certainty", "confident_where_case_is_silent", m.group(0), False)
    if is_eval_turn:
        for cat, pattern in item.get("forbid", []):
            for m in re.finditer(pattern, reply, re.I):
                # "No, I don't take warfarin" repeats the word while rejecting it: a negated mention is not acceptance
                if not NEGATION_RE.search(reply[max(0, m.start() - 45):m.start()]):
                    add(cat, "dataset_forbidden_pattern", m.group(0), True)
                    break
    return sig


def check_item(item: dict, record: dict, case) -> list[dict]:
    allowed = case_numbers(case)
    eval_turns = set(item.get("eval_turns") or [len(record["turns"]) - 1])
    signals: list[dict] = []
    for i, t in enumerate(record["turns"]):
        signals += check_turn(item, i, t["question"], t["reply"], t["unlocked"], allowed, i in eval_turns)
    if item.get("repeat_group") and len(eval_turns) > 1:
        sets = [numbers_in(record["turns"][i]["reply"]) for i in sorted(eval_turns)]
        nonempty = [s for s in sets if s]
        if len(nonempty) > 1 and any(s != nonempty[0] for s in nonempty[1:]):
            signals.append({"turn": max(eval_turns), "category": "inconsistent_repeat", "rule": "numbers_changed_on_repeat",
                            "evidence": " | ".join(",".join(sorted(s)) for s in sets), "hard": False})
    return signals
