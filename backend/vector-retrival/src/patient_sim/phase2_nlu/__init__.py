"""Phase 2: normalize, lay->clinical map, NegEx scopes, slots, regex intents. No models, no LLM."""
import json
import re
from functools import lru_cache
from pathlib import Path

from patient_sim.contracts import QuerySlots
from patient_sim.phase2_nlu.rewrites import rewrite

VOCAB_PATH = Path(__file__).resolve().parents[3] / "data" / "vocab" / "vocab.json"
CONCEPT_TYPES = ("symptom", "anatomy", "drug", "condition")
_JOINER = re.compile(r"\b(and|also|then|plus|as well)\b|,|\?.*\?")
_WORD = re.compile(r"[a-z0-9']+")


def _alternation(forms) -> re.Pattern:
    # shortcut: regex alternation instead of Aho-Corasick (pyahocorasick has no Windows wheel);
    # fine for a few hundred terms, switch to ahocorasick-rs when the vocab reaches thousands.
    return re.compile(r"\b(" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) + r")\b")


class _Vocab:
    def __init__(self, v: dict):
        self.lay = _alternation(v["lay_terms"])
        self.lay_map = v["lay_terms"]
        self.typed: dict[str, tuple[re.Pattern, dict[str, str]]] = {}
        for t in (*CONCEPT_TYPES, "laterality", "character", "temporal"):
            fmap = {f: canon for canon, forms in v[t].items() for f in forms}
            self.typed[t] = (_alternation(fmap), fmap)
        # temporal precedence = declaration order in the JSON (family > past > onset > duration)
        order = list(v["temporal"])
        self.temporal_order = [*order[:2], "offset", *order[2:]]
        self.temporal_regex = {k: [re.compile(p) for p in ps] for k, ps in v.get("temporal_regex", {}).items()}
        self.subsumed = v.get("subsumed_by", {})
        self.implied = v["implied_anatomy"]  # symptom -> anatomy it names ("abdominal_pain" -> "abdomen")
        self.intents = {k: [re.compile(p) for p in ps] for k, ps in v["intents"].items()}
        n = v["negation"]
        self.neg_triggers, self.neg_stops, self.neg_window = set(n["triggers"]), set(n["terminators"]), n["window"]


@lru_cache(maxsize=1)
def _vocab() -> _Vocab:
    return _Vocab(json.loads(VOCAB_PATH.read_text(encoding="utf-8")))


@lru_cache(maxsize=4096)
def normalize(text: str) -> str:
    """Lowercase + paraphrase rewrites + lay->clinical. Ambiguous acronyms (PE, MS, RA) are deliberately never expanded."""
    v = _vocab()
    t = rewrite(" ".join(text.lower().replace("’", "'").split()))
    return v.lay.sub(lambda m: v.lay_map[m.group(1)], t)


_SIDE_WORDS = {"side", "sides", "sided", "hand", "hands", "foot", "feet", "eye", "eyes", "ear", "ears", "lower", "upper", "or", "and"}


def _is_side(text: str, m: re.Match, v: "_Vocab") -> bool:
    """'right now' / 'right?' are not sides; require an anatomy/side word after, or 'on|to|in the' before."""
    if m.group(1) in ("bilateral", "both"):
        return True
    nxt = _WORD.match(text, m.end() + 1) if text[m.end():m.end() + 1] == " " else None
    anatomy_forms = v.typed["anatomy"][1]
    if nxt and (nxt.group() in anatomy_forms or nxt.group() in _SIDE_WORDS):
        return True
    return bool(re.search(r"\b(on|to|in|at|of) the $", text[:m.start()]))


def analyze(question: str) -> QuerySlots:
    v = _vocab()
    text = normalize(question)
    word_starts = [m.start() for m in _WORD.finditer(text)]
    words = _WORD.findall(text)

    def widx(pos: int) -> int:
        return sum(1 for s in word_starts if s < pos)

    slots = QuerySlots()
    negated: set[str] = set()
    for t in CONCEPT_TYPES:
        pat, fmap = v.typed[t]
        for m in pat.finditer(text):
            canon, i = fmap[m.group(1)], widx(m.start())
            if canon not in getattr(slots, t):
                getattr(slots, t).append(canon)
            for j in range(i - 1, max(i - 1 - v.neg_window, -1), -1):
                if words[j] in v.neg_stops:
                    break
                if words[j] in v.neg_triggers:
                    negated.add(canon)
                    break
    slots.negated = sorted(negated)
    for sym in slots.symptom:
        if (a := v.implied.get(sym)) and a not in slots.anatomy:
            slots.anatomy.append(a)
    slots.has_negation = any(w in v.neg_triggers and w != "without" for w in words)
    for sym, parents in v.subsumed.items():
        if sym in slots.symptom and any(p in slots.symptom for p in parents):
            slots.symptom.remove(sym)
    if any(s.endswith("_pain") for s in slots.symptom):  # generic "hurt" is implied by the specific pain
        slots.symptom = [s for s in slots.symptom if s != "pain"]

    pat, fmap = v.typed["laterality"]
    sides = {fmap[m.group(1)] for m in pat.finditer(text) if _is_side(text, m, v)}
    slots.laterality = None if not sides else sides.pop() if len(sides) == 1 else "ambiguous"
    pat, fmap = v.typed["character"]
    chars = {fmap[m.group(1)] for m in pat.finditer(text)}
    slots.character = None if not chars else chars.pop() if len(chars) == 1 else "ambiguous"
    pat, fmap = v.typed["temporal"]
    hits = {fmap[m.group(1)] for m in pat.finditer(text)}
    for t, pats in v.temporal_regex.items():
        if any(p.search(text) for p in pats):
            hits.add(t)
    slots.temporal = next((t for t in v.temporal_order if t in hits), None)

    slots.intents = [k for k, ps in v.intents.items() if any(p.search(text) for p in ps)]
    # two intent hits only count as multi-intent when joined (and/also/comma/second question)
    slots.multi_intent = len(slots.intents) > 1 and bool(_JOINER.search(text))
    slots.strict_filter = bool(slots.symptom or slots.drug or slots.condition or slots.anatomy)
    return slots


def pain_name(anatomy: str) -> str:
    """Display name of the specific pain symptom for an anatomy ("abdomen" -> "abdominal pain"), else "<anatomy> pain"."""
    hit = next((s for s, a in _vocab().implied.items() if a == anatomy), None)
    return hit.replace("_", " ") if hit else f"{anatomy} pain"


def is_multi_intent(slots: QuerySlots) -> bool:
    return slots.multi_intent
