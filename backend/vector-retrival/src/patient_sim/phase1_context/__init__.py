"""Phase 1: deterministic coreference rules. Returns the resolved question, or None = needs_clarification.

shortcut: no rewrite LLM and no type-compatibility scoring; ambiguity -> None (treated as a miss by the
pipeline). Build the LLM rewriter only if the coreference eval shows the rules fail too often.
"""
import re

from patient_sim.contracts import Entity, MatchRequest, Turn
from patient_sim.phase2_nlu import analyze, pain_name

# "this/that" count as pronouns only when not a determiner ("this chest pain")
_PRONOUN = re.compile(r"\b(its|it|they|them|their|(?:this|that)(?=\s*(?:\?|$|,|is|was|has|been|going|started|getting|happening|feels?|hurts?|before|again|happened)))\b")
# relative 'that' ("anything that helped") is not a pronoun
_RELATIVE = re.compile(r"(anything|something|everything|nothing|one|things?|anyone|someone)\s+that$")
# dummy "it": "what is it that brought you", "worse than it used to be"
_DUMMY_IT = re.compile(r"\b(?:what|who|where|when|why|how) (?:is|was) it (?:that|which)\b|\bit used to\b")
_PLURAL = {"they", "them", "their"}
_ELLIPSIS = re.compile(r"^(and|what about|how about)\b")


def turn_entities(text: str, idx: int) -> list[Entity]:
    """Referent candidates mentioned in one turn. Anatomy is folded into a symptom ("chest" + "pain" -> "chest pain")."""
    s = analyze(text)
    out = []
    if s.symptom:
        for sym in s.symptom:
            names = [pain_name(a) for a in s.anatomy] if sym == "pain" and s.anatomy else [sym.replace("_", " ")]
            out.extend(Entity(name=name, type="SYMPTOM", last_mentioned=idx) for name in names)
    else:
        out += [Entity(name=a, type="ANATOMY", last_mentioned=idx) for a in s.anatomy]
    out += [Entity(name=d, type="DRUG", last_mentioned=idx) for d in s.drug]
    out += [Entity(name=c.replace("_", " "), type="DISEASE", last_mentioned=idx) for c in s.condition]
    return out


class ContextResolver:
    """Resolve references from the supplied dialogue, including when its window slides."""

    def __call__(self, req: MatchRequest) -> str | None:
        return resolve_question(req.current_question, req.previous_conversation)


def resolve_question(q: str, history: list[Turn]) -> str | None:
    low = q.lower()
    dummy = [d.span() for d in _DUMMY_IT.finditer(low)]
    m = next((x for x in _PRONOUN.finditer(low) if not _RELATIVE.search(low[:x.end()])
              and not any(a <= x.start() < b for a, b in dummy)), None)
    if not m:
        # bare ellipsis with no concept of its own ("And its treatment?" has a pronoun; "What about the other one?" doesn't)
        return None if _ELLIPSIS.match(low) and not (a := analyze(q)).strict_filter and not a.intents else q
    if analyze(q[:m.start()]).strict_filter:
        return q  # the current question already names a subject before the reference
    if m.group(1) in _PLURAL:
        return None
    table = [entity for i, turn in enumerate(history) for entity in turn_entities(turn.text, i)]
    if not table:
        return None
    latest = table[-1].last_mentioned
    cands = {(e.name, e.type) for e in table if e.last_mentioned == latest}
    if len(cands) != 1:
        return None
    name, kind = next(iter(cands))
    if kind == "ANATOMY" and latest > 0 and history[latest].role == "patient" and history[latest - 1].role == "student":
        previous = [e.name for e in table if e.last_mentioned == latest - 1]
        if previous == ["pain"]:
            name = pain_name(name)
    if name == "pain":  # a generic mention inherits the most recent specific pain ("chest pain")
        prior_pain = [e for e in table if e.type == "SYMPTOM" and e.name.endswith(" pain")]
        if prior_pain:
            recent_pain = {e.name for e in prior_pain if e.last_mentioned == prior_pain[-1].last_mentioned}
            if len(recent_pain) != 1:
                return None
            name = recent_pain.pop()
    word = m.group(1)
    sub = f"the {name}'s" if word == "its" else f"the {name}"
    return q[:m.start()] + sub + q[m.end():]
