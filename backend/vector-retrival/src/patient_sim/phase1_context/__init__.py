"""Phase 1: deterministic coreference rules. Returns the resolved question, or None = needs_clarification.

shortcut: no rewrite LLM and no type-compatibility scoring; ambiguity -> None (treated as a miss by the
pipeline). Build the LLM rewriter only if the coreference eval shows the rules fail too often.
"""
import re
import threading
import time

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
_TYPES = {"symptom": "SYMPTOM", "anatomy": "ANATOMY", "drug": "DRUG", "condition": "DISEASE"}


def turn_entities(text: str, idx: int) -> list[Entity]:
    """Referent candidates mentioned in one turn. Anatomy is folded into a symptom ("chest" + "pain" -> "chest pain")."""
    s = analyze(text)
    out = []
    if s.symptom:
        for sym in s.symptom:
            name = pain_name(s.anatomy[0]) if sym == "pain" and len(s.anatomy) == 1 else sym.replace("_", " ")
            out.append(Entity(name=name, type="SYMPTOM", last_mentioned=idx))
    else:
        out += [Entity(name=a, type="ANATOMY", last_mentioned=idx) for a in s.anatomy]
    out += [Entity(name=d, type="DRUG", last_mentioned=idx) for d in s.drug]
    out += [Entity(name=c.replace("_", " "), type="DISEASE", last_mentioned=idx) for c in s.condition]
    return out


class ContextResolver:
    """Per-session entity table, updated only from turns not yet seen (never recomputed from the full history)."""

    def __init__(self, ttl_s: float = 1800):
        self.ttl = ttl_s
        self._lock = threading.Lock()
        self._sessions: dict[str, tuple[float, int, list[Entity]]] = {}  # in-memory; swap for Redis if multi-process

    def _update(self, sid: str, history: list[Turn]) -> list[Entity]:
        now = time.monotonic()
        self._sessions = {k: v for k, v in self._sessions.items() if v[0] > now}
        _, seen, table = self._sessions.get(sid, (0, 0, []))
        if seen > len(history):  # history shrank: session was reset by the caller
            seen, table = 0, []
        for i in range(seen, len(history)):
            table += turn_entities(history[i].text, i)
        self._sessions[sid] = (now + self.ttl, len(history), table)
        return table

    def __call__(self, req: MatchRequest) -> str | None:
        with self._lock:
            table = list(self._update(req.session_id, req.previous_conversation))
        q = req.current_question
        low = q.lower()
        dummy = [d.span() for d in _DUMMY_IT.finditer(low)]
        m = next((x for x in _PRONOUN.finditer(low) if not _RELATIVE.search(low[:x.end()])
                  and not any(a <= x.start() < b for a, b in dummy)), None)
        if not m:
            # bare ellipsis with no concept of its own ("And its treatment?" has a pronoun; "What about the other one?" doesn't)
            return None if _ELLIPSIS.match(low) and not (a := analyze(q)).strict_filter and not a.intents else q
        if m.group(1) in _PLURAL or not table:
            return None
        latest = max(e.last_mentioned for e in table)
        cands = {(e.name, e.type) for e in table if e.last_mentioned == latest}
        if len(cands) != 1:
            return None
        name = next(iter(cands))[0]
        if name == "pain":  # a generic mention inherits the most recent specific pain ("chest pain")
            name = next((e.name for e in sorted(table, key=lambda e: -e.last_mentioned)
                         if e.type == "SYMPTOM" and e.name != "pain"), name)
        word = m.group(1)
        sub = f"the {name}'s" if word == "its" else f"the {name}"
        return q[:m.start()] + sub + q[m.end():]
