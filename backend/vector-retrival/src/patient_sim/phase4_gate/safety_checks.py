"""Phase 4 pre-inference checks: prune candidates that hard-contradict the query. Pure functions."""
from patient_sim.contracts import Candidate, QuerySlots


def _polarity(s: QuerySlots, concept: str) -> bool:
    return concept in s.negated


def _concepts(s: QuerySlots) -> set[str]:
    return {*s.symptom, *s.drug, *s.condition}


def contradiction(q: QuerySlots, c: QuerySlots) -> str | None:
    """Return the reason the candidate contradicts the query, or None if it is safe."""
    for concept in _concepts(q) & _concepts(c):
        if _polarity(q, concept) != _polarity(c, concept):
            return f"negation:{concept}"
    if q.has_negation != c.has_negation:
        return "negation:question"
    # set equality: an unresolved/underspecified query ("when did it start?") must not hit a specific entry.
    # generic "pain" bridges to any specific pain symptom (e.g. chest_pain).
    qs, cs = set(q.symptom), set(c.symptom)
    if qs != cs and qs != {"pain"} and cs != {"pain"}:
        return "symptom"
    for field in ("anatomy", "drug", "condition"):
        if set(getattr(q, field)) != set(getattr(c, field)):
            return field
    if q.intents and c.intents and not set(q.intents) & set(c.intents):
        return "intent"
    # strict equality (None included): an unspecified side/character/time must not hit a specified one
    for field in ("laterality", "temporal", "character"):
        if getattr(q, field) != getattr(c, field):
            return field
    return None


def filter_safe(q: QuerySlots, candidates: list[Candidate]) -> list[Candidate]:
    return [c for c in candidates if contradiction(q, c.slots) is None]
