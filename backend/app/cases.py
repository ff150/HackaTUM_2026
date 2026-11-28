"""Case file schema v1 (the contract between the cases track and the engine).

Field-by-field guide for case authors: cases/README.md.
Keys starting with "_" are comments and are ignored; any other unknown key is an error,
so a typo like "trigers" fails loudly instead of being silently skipped.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

Level = Literal["low", "medium", "high"]
HexacoAxis = Literal["honesty", "emotionality", "extraversion", "agreeableness", "conscientiousness", "openness"]
Category = Literal[
    "presenting_complaint",
    "history_present_illness",
    "past_history",
    "medication",
    "allergies",
    "family_history",
    "social_history",
    "systems_review",
    "ideas_concerns_expectations",
]
Reveal = Literal["volunteer", "on_topic", "only_if_asked"]

# Generic follow-up phrases. They unlock a fact's full answer only while that fact's
# topic is being discussed ("Do you smoke?" ... "How many a day?").
DEFAULT_FOLLOW_UPS = [
    "how many", "how much", "how long", "how often", "a day", "per day", "a week", "per week",
    "how many years", "since when", "tell me more", "more about", "what kind",
    "which ones", "what are they", "what for", "can you describe", "describe",
]

# Phrases that count as an empathic remark (needed before a needs_empathy fact unlocks).
# Deliberately not "how are you feeling" (a routine opener) or "makes sense" (filler).
DEFAULT_EMPATHY = [
    "that sounds", "sounds difficult", "sounds hard", "sounds stressful", "sounds worrying",
    "must be", "i understand", "i can imagine", "i'm sorry", "i am sorry", "sorry to hear",
    "that's hard", "that is hard", "difficult for you", "worrying for you", "understandable",
    "i hear you", "no wonder", "anyone would", "take your time",
]

# Phrases that frighten the patient when the student says them without taking them back
# (mood.py). Whole words, so "heart" never matches "heartburn". A case can replace the list.
DEFAULT_ALARM = [
    "heart attack", "heart problem*", "heart disease", "your heart", "cardiac", "serious", "dangerous",
    "emergency", "ambulance", "hospital", "ecg", "stent", "bypass", "surgery", "operation",
    "cancer", "tumour", "tumor", "stroke", "die", "dying", "death", "fatal",
]


# Words meaning the student changed the subject: a follow-up like "how many" in the same
# question then does not carry over the previous question's topic
# ("Do you smoke?" ... "How many children do you have?" must not unlock smoking).
DEFAULT_SMALL_TALK = [
    "child*", "grandchild*", "kids", "son", "sons", "daughter*", "wife", "husband", "partner",
    "job", "work*", "hobb*", "pet", "pets", "dog*", "cat", "cats", "house", "holiday*", "football",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _drop_comments(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if not (isinstance(k, str) and k.startswith("_"))}
        return data


class Source(_Strict):
    """Where data in this case came from. Every fact, persona and example line cites one."""

    id: str  # short id the rest of the case refers to, e.g. "ddxplus"
    name: str
    url: str = ""
    licence: str  # e.g. "CC BY 4.0", "OGL v3.0", "CC0", "own work"
    used_for: str  # one line: what we took from it


class ExampleLine(_Strict):
    text: str
    source: str  # source id, plus where in it: "primock57:day1_consultation03_patient"

    @property
    def source_id(self) -> str:
        return self.source.split(":", 1)[0]


class Fact(_Strict):
    id: str
    label: str = ""  # how the patient thinks of the topic ("smoking"); defaults to the id
    sources: list[str] = Field(min_length=1)  # ids from the case's sources, optionally with a reference: "ddxplus:E_220"
    category: Category
    truth: str  # medical ground truth, never spoken as-is
    vague: str  # first answer to a general question
    full: str  # answer once the student asks specifically
    variants: dict[str, str] = {}  # e.g. "downplayed", "denied"; a persona can swap one in for `full`
    topics: list[str] = []  # words meaning "we are talking about this"; "smok*" = prefix
    triggers: list[str] = []  # phrases that ask for the detail on their own; "make* ... worse" = gap of up to 3 words
    follow_ups: list[str] = []  # extra follow-ups for this fact, on top of the case's list
    default_follow_ups: bool = True  # false: only this fact's own follow_ups count (not "how long" etc.)
    not_with: list[str] = []  # if any of these is in the question, this fact doesn't match ("water" for alcohol)
    reveal: Reveal = "only_if_asked"
    needs_empathy: bool = False  # sensitive: unlocks only after the student said something empathic
    red_flag: bool = False
    good_question: str = ""  # shown in feedback when the fact is missed

    @property
    def topic_label(self) -> str:
        return self.label or self.id.replace("_", " ")

    @model_validator(mode="after")
    def _check(self) -> "Fact":
        if self.reveal == "on_topic" and not (self.topics or self.triggers):
            raise ValueError(f"fact {self.id!r}: reveal=on_topic needs topics or triggers")
        if self.reveal == "only_if_asked" and not (self.triggers or self.topics):
            raise ValueError(f"fact {self.id!r}: only_if_asked needs triggers, or topics for follow-ups")
        return self


class Persona(_Strict):
    id: str
    name: str
    age: int
    sex: Literal["male", "female"]
    occupation: str
    hexaco: dict[HexacoAxis, Level]
    humour: Literal["none", "dry", "playful"] = "none"
    cefr: Literal["A2", "B1", "B2", "C1"] = "B2"  # language level
    style: Literal["plain", "reserved", "verbose", "upset", "tangent", "pleasing"] = "plain"
    voice: str = "cedar"
    speaking_style: str  # one paragraph: pace, tone, habits
    opening_line: str  # answer to "what brings you in?"
    example_lines: list[ExampleLine] = []  # 6–8 real patient lines in this persona's voice, each with its source
    volunteers: list[str] = []  # fact ids this persona brings up unprompted (unlocked from the start)
    fact_variants: dict[str, str] = {}  # fact id -> variant name used instead of `full`
    sources: list[str] = Field(min_length=1)  # where the persona card comes from (trait model, style)


class Case(_Strict):
    schema_version: Literal[1] = 1
    id: str
    title: str
    diagnosis: str
    # Scoring the student's ranked diagnosis (feedback.py). Same phrase syntax as triggers.
    # accepts: counts as correct (the `diagnosis` text itself always does). close: half credit.
    # not: words that turn an accepted answer into a close one ("unstable" for "angina").
    diagnosis_accepts: list[str] = []
    diagnosis_close: list[str] = []
    diagnosis_not: list[str] = []
    setting: str
    life_story: str
    negatives: list[str] = []  # symptoms the patient does NOT have; asked about them -> "no"
    sources: list[Source] = Field(min_length=1)  # everything this case was built from
    provenance: dict[Literal["diagnosis", "setting", "life_story", "negatives"], list[str]]  # case-level fields -> source ids
    personas: list[Persona] = Field(min_length=1)
    facts: list[Fact] = Field(min_length=1)
    follow_ups: list[str] = Field(default_factory=lambda: list(DEFAULT_FOLLOW_UPS))
    empathy_phrases: list[str] = Field(default_factory=lambda: list(DEFAULT_EMPATHY))
    alarm_phrases: list[str] = Field(default_factory=lambda: list(DEFAULT_ALARM))
    small_talk: list[str] = Field(default_factory=lambda: list(DEFAULT_SMALL_TALK))

    @model_validator(mode="after")
    def _check_refs(self) -> "Case":
        # provenance: every reference points at a declared source, and nothing is unsourced
        source_ids = [s.id for s in self.sources]
        if len(set(source_ids)) != len(source_ids):
            raise ValueError(f"duplicate source ids: {source_ids}")
        known = set(source_ids)

        def cited(where: str, ids: list[str]) -> None:
            # "ddxplus:E_220" = source id + where in it; only the id must be declared
            unknown = [i for i in ids if i.split(":", 1)[0] not in known]
            if unknown:
                raise ValueError(f"{where} cites unknown source(s) {unknown}; declare them in 'sources'")

        for key in ("life_story", "negatives"):
            if not self.provenance.get(key):
                raise ValueError(f"provenance.{key} is missing: say where it comes from")
        for key, ids in self.provenance.items():
            cited(f"provenance.{key}", ids)
        for f in self.facts:
            cited(f"fact {f.id!r}", f.sources)
        for p in self.personas:
            cited(f"persona {p.id!r}", p.sources)
            for line in p.example_lines:
                cited(f"persona {p.id!r} example line {line.text!r}", [line.source_id])

        fact_ids = [f.id for f in self.facts]
        dupes = {i for i in fact_ids if fact_ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate fact ids: {sorted(dupes)}")
        persona_ids = [p.id for p in self.personas]
        if len(set(persona_ids)) != len(persona_ids):
            raise ValueError(f"duplicate persona ids: {persona_ids}")
        facts = {f.id: f for f in self.facts}
        for p in self.personas:
            for fid in p.volunteers:
                if fid not in facts:
                    raise ValueError(f"persona {p.id!r} volunteers unknown fact {fid!r}")
            for fid, variant in p.fact_variants.items():
                if fid not in facts:
                    raise ValueError(f"persona {p.id!r} has a variant for unknown fact {fid!r}")
                if variant not in facts[fid].variants:
                    raise ValueError(f"persona {p.id!r}: fact {fid!r} has no variant {variant!r}")
        return self

    def persona(self, persona_id: str | None) -> Persona:
        if not persona_id:
            return self.personas[0]
        for p in self.personas:
            if p.id == persona_id:
                return p
        raise KeyError(f"case {self.id!r} has no persona {persona_id!r}")

    def fact(self, fact_id: str) -> Fact:
        for f in self.facts:
            if f.id == fact_id:
                return f
        raise KeyError(fact_id)


# OpenAI Realtime voices a persona may use.
VOICES = ("alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar")

# What the setup screen may change for one session ("traits"), for quick testing of how the
# model plays a personality. Never the medicine: facts, variants, volunteers, name, age, sex,
# job and the real example lines stay as the case file has them.
EDITABLE_PERSONA_FIELDS = ("hexaco", "humour", "cefr", "style", "voice", "speaking_style", "opening_line")
TRAIT_TEXT_LIMITS = {"speaking_style": 600, "opening_line": 240}


def persona_options() -> dict[str, list[str]]:
    """The allowed values, for the editor's dropdowns."""
    f = Persona.model_fields
    return {
        "axes": list(get_args(HexacoAxis)),
        "levels": list(get_args(Level)),
        "humour": list(get_args(f["humour"].annotation)),
        "cefr": list(get_args(f["cefr"].annotation)),
        "style": list(get_args(f["style"].annotation)),
        "voices": list(VOICES),
    }


def persona_with_traits(base: Persona, traits: Any) -> tuple[Persona, dict[str, Any]]:
    """The case's persona with this session's changes; returns it and what actually changed.
    Raises ValueError on anything not editable or not allowed."""
    if not isinstance(traits, dict):
        raise ValueError("traits must be a JSON object")
    unknown = sorted(set(traits) - set(EDITABLE_PERSONA_FIELDS))
    if unknown:
        raise ValueError(f"these persona fields can't be changed here: {unknown}")
    for key, limit in TRAIT_TEXT_LIMITS.items():
        if key in traits and (not isinstance(traits[key], str) or not traits[key].strip() or len(traits[key]) > limit):
            raise ValueError(f"{key} must be text of 1 to {limit} characters")
    if "voice" in traits and traits["voice"] not in VOICES:
        raise ValueError(f"voice must be one of {', '.join(VOICES)}")
    data = base.model_dump()
    for key, value in traits.items():
        data[key] = {**base.hexaco, **value} if key == "hexaco" and isinstance(value, dict) else value
    persona = Persona.model_validate(data)  # Literal fields reject unknown levels, styles, ...
    changed = {k: getattr(persona, k) for k in EDITABLE_PERSONA_FIELDS if getattr(persona, k) != getattr(base, k)}
    return persona, changed


def load_case(cases_dir: Path, case_id: str) -> Case:
    if not case_id.replace("_", "").replace("-", "").isalnum():
        raise KeyError(f"invalid case id {case_id!r}")
    path = cases_dir / f"{case_id}.json"
    if not path.is_file():
        raise KeyError(f"no case file {path.name}")
    case = Case.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if case.id != case_id:
        raise ValueError(f"{path.name}: id {case.id!r} does not match the file name")
    return case


def list_cases(cases_dir: Path) -> list[Case]:
    """Strict: any broken file raises (used by the tests)."""
    return [load_case(cases_dir, p.stem) for p in sorted(cases_dir.glob("*.json"))]


def scan_cases(cases_dir: Path) -> tuple[list[Case], dict[str, str]]:
    """Lenient: valid cases plus {file name: error} for the rest, so one half-written
    file doesn't take the app down (the UI lists the errors instead)."""
    cases, errors = [], {}
    for p in sorted(cases_dir.glob("*.json")):
        try:
            cases.append(load_case(cases_dir, p.stem))
        except (ValueError, KeyError) as e:  # pydantic's ValidationError is a ValueError
            errors[p.name] = str(e)[:2000]
    return cases, errors
