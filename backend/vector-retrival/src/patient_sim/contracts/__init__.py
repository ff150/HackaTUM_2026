from typing import Literal, Protocol

from pydantic import BaseModel, Field, field_validator, model_validator

Role = Literal["student", "patient"]


class Turn(BaseModel):
    role: Role
    text: str


class MatchRequest(BaseModel):
    """CLAUDE.md §2: input from the STT layer."""

    session_id: str = Field(min_length=1)
    patient_id: str = Field(min_length=1)
    current_question: str
    previous_conversation: list[Turn] = Field(default_factory=list)

    @field_validator("current_question")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("current_question must not be blank")
        return v


class Entity(BaseModel):
    name: str
    aliases: list[str] = Field(default_factory=list)
    type: Literal["DISEASE", "SYMPTOM", "DRUG", "ANATOMY"]
    last_mentioned: int


class QuerySlots(BaseModel):
    """Output of Phase 2. Slot keys mirror the Qdrant payload (CLAUDE.md §4 Phase 3)."""

    symptom: list[str] = Field(default_factory=list)
    anatomy: list[str] = Field(default_factory=list)
    drug: list[str] = Field(default_factory=list)
    condition: list[str] = Field(default_factory=list)
    laterality: str | None = None  # left | right | bilateral
    temporal: str | None = None  # current | past | family | onset | duration
    character: str | None = None  # sharp | dull | ...
    has_negation: bool = False  # any negation cue in the question, even next to a non-vocab concept
    negated: list[str] = Field(default_factory=list)
    intents: list[str] = Field(default_factory=list)
    strict_filter: bool = False
    multi_intent: bool = False


class Candidate(BaseModel):
    entry_id: str
    canonical_question: str
    pre_generated_answer: str
    hybrid_score: float = 0.0
    slots: QuerySlots = Field(default_factory=QuerySlots)  # payload slots for safety checks


class MatchResult(BaseModel):
    hit: bool
    entry_id: str | None = None
    reply_text: str | None = None
    confidence: float | None = None
    resolved_question: str
    route_reason: str
    matched_question: str | None = None  # phrasing the gate compared against (nearest one on a threshold miss)
    best_score: float | None = None  # best gate score; set on hits and on below_threshold misses
    timings: dict[str, float] = Field(default_factory=dict)
    trace: dict[str, object] = Field(default_factory=dict)  # per-request debug: retrieved / safe entry ids, gate scores


class FallbackRequest(BaseModel):
    """CLAUDE.md §2: what we send to the external LLM layer."""

    patient_id: str
    current_question: str  # what the student actually said
    resolved_question: str  # after coreference resolution (equals current_question if nothing was resolved)
    recent_history: list[Turn] = Field(default_factory=list)  # last 4-6 turns


class FallbackResponse(BaseModel):
    reply_text: str


class EngineOutput(BaseModel):
    """CLAUDE.md §2: the final hand-off to the TTS layer."""

    reply_text: str
    source: Literal["vector_db", "llm_fallback"]
    matched_entry_id: str | None = None  # null on llm_fallback
    confidence: float | None = None  # null on llm_fallback
    updated_conversation: list[Turn]


class CaseEntry(BaseModel):
    """One educator-approved Q/A in a patient's bank (data/cases/*.json)."""

    entry_id: str = Field(min_length=1)
    canonical_question: str = Field(min_length=1)
    pre_generated_answer: str = Field(min_length=1)  # empty answers are rejected: a hit would speak silence
    alt_questions: list[str] = Field(default_factory=list)  # other phrasings of the SAME question

    @field_validator("alt_questions")
    @classmethod
    def _no_blank_phrasings(cls, v: list[str]) -> list[str]:
        if any(not q.strip() for q in v):
            raise ValueError("alt_questions must not contain blank strings")
        return v


class CaseFile(BaseModel):
    patient_id: str = Field(min_length=1)
    entries: list[CaseEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> "CaseFile":
        ids = [e.entry_id for e in self.entries]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            raise ValueError(f"duplicate entry_id: {dup}")
        return self


class FallbackClient(Protocol):
    """Implemented by the other team. We only call it (CLAUDE.md §2)."""

    def generate_patient_fallback(self, request: FallbackRequest) -> FallbackResponse: ...


class MissLogger(Protocol):
    def log(self, patient_id: str, resolved_question: str, reply_text: str) -> None: ...
