"""M1 disclosure controller (option B in research.md).

The voice model's instructions hold only the vague answers. Each time the student finishes a
question, the controller matches it against the case file and unlocks the full answers that
were actually asked for; the model never sees the rest ("non-oversharing by construction").

Two parts, both pure (no I/O), so the sideband and the relay share them and tests drive them:
- Disclosure: which facts are unlocked, and why. Rules: cases/README.md.
- ControllerSession: turn-taking on top of Realtime server events. It decides when a student
  turn is complete and returns the client events to send (notes + response.create).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .cases import DEFAULT_EMPATHY, Case, Fact, Persona
from .prompt import build_instructions, initially_unlocked, resume_note, unlock_note

_POSSESSIVE = re.compile(r"'s\b")
_NON_WORD = re.compile(r"[^a-z0-9']+")
_LONE_QUOTE = re.compile(r"(?<![a-z])'|'(?![a-z])")
_CLAUSE_SPLIT = re.compile(r"[,;.?!:]+|\s(?:and|but|or|also|plus)\s", re.IGNORECASE)
_WORD = r"[a-z0-9']"


def normalize(text: str) -> str:
    """Lowercase, possessive 's dropped (dad's -> dad), punctuation and quotes to spaces."""
    text = (text or "").lower().replace("’", "'").replace("‘", "'")
    text = _POSSESSIVE.sub("", text)
    text = _NON_WORD.sub(" ", text)
    text = _LONE_QUOTE.sub(" ", text)
    return " " + " ".join(text.split()) + " "


def _phrase_regex(phrase: str) -> re.Pattern[str] | None:
    """'smok*' = prefix; 'make* ... worse' = up to 3 words in between; otherwise whole words,
    allowing plural / -ed / -ing endings ('cigarette' ~ 'cigarettes')."""
    parts: list[tuple[str, bool] | None] = []
    for tok in phrase.lower().replace("’", "'").split():
        if tok == "...":
            parts.append(None)
            continue
        words = normalize(tok.rstrip("*")).split()
        for i, w in enumerate(words):
            parts.append((w, tok.endswith("*") and i == len(words) - 1))
    if not any(p for p in parts):
        return None
    pattern, first = rf"(?<!{_WORD})", True
    for p in parts:
        if p is None:
            pattern += rf"(?:\s+{_WORD}+){{0,3}}"
            continue
        word, prefix = p
        pattern += ("" if first else r"\s+") + re.escape(word) + (rf"{_WORD}*" if prefix else r"(?:s|es|ed|d|ing)?")
        first = False
    if parts[-1] is not None and not parts[-1][1]:
        pattern += rf"(?!{_WORD})"
    return re.compile(pattern)


class PhraseSet:
    def __init__(self, phrases: Iterable[str]):
        self.items = [(p, rx) for p in phrases if p and (rx := _phrase_regex(p)) is not None]

    def first_match(self, normalized_text: str) -> str | None:
        for phrase, rx in self.items:
            if rx.search(normalized_text):
                return phrase
        return None


_DEFAULT_EMPATHY_PHRASES = PhraseSet(DEFAULT_EMPATHY)
_LEAD_IN_BREAK = re.compile(r"[,.;:!…]+")
_ACKNOWLEDGMENT = re.compile(r"(?:oh|ah|ok|okay|right|well|sure|um|uh|hmm|mm|i see|got it)(?:\s+|$)", re.I)
_SOUNDS_EMPATHIC = re.compile(r"(?:(?:oh|ah|okay|ok)\s+)?(?:that\s+)?sounds\s+(?:(?:really|very)\s+)?(?:worrying|difficult|hard|stressful)\s+", re.I)
_QUESTION_START = re.compile(r"(?:do|does|did|is|are|was|were|can|could|would|when|where|why|what|how|which|have|has)\b", re.I)


def answer_question(transcript: str, empathy: PhraseSet = _DEFAULT_EMPATHY_PHRASES) -> str:
    """Remove opening acknowledgments and empathy before matching a question."""
    question = transcript.strip()
    while boundary := _LEAD_IN_BREAK.search(question):
        lead = question[:boundary.start()].strip()
        rest = question[boundary.end():].strip()
        if not rest or "?" in lead:
            break
        while acknowledgment := _ACKNOWLEDGMENT.match(lead):
            lead = lead[acknowledgment.end():]
        if lead and not any(rx.match(normalize(lead).strip()) for _, rx in empathy.items):
            break
        question = rest
    if lead_in := _SOUNDS_EMPATHIC.match(question) or _ACKNOWLEDGMENT.match(question):
        rest = question[lead_in.end():]
        if _QUESTION_START.match(rest):
            return rest
    return question


# A question made only of these words has no subject of its own ("How many a day?",
# "Since when?", "Do you take them regularly?"), so it continues the previous topic.
# Any other word ("grandkids", "van", "water") means the student moved on.
FUNCTION_WORDS = frozenset("""
a an the and or but so of in on at for to with from by about as than then into over up out off away
i me my mine you your yours we us our he him his she her they them their it its this that these those there here
do does did doing done don't doesn't didn't have has had having be is are was were been being am
get gets got getting go goes going went gone take takes taking took make makes made
can could will would should may might must shall can't won't i'm you're it's that's
how what when where which who whom why whose
many much long often far
any some all every each more most less other another one ones
day days daily week weeks weekly month months year years time times minute minutes hour hours
ago since until usually normally typically typical roughly around approximately exactly just really still
ever never already yet also too very quite pretty only even again now then
okay ok right well yes no yeah um uh hmm er oh sorry please thanks thank
tell say describe explain mean kind sort type like happen happens happened
""".split())


@dataclass
class Unlock:
    fact: str
    via: str
    turn: int


@dataclass
class Decision:
    turn: int
    question: str
    unlocked_now: list[Unlock]
    held: list[dict[str, str]]  # matched, but needs empathy first
    context: str  # where a bare follow-up took its topic from


class Disclosure:
    def __init__(self, case: Case, persona: Persona):
        self.case = case
        self.persona = persona
        self.unlocked: dict[str, Unlock] = {fid: Unlock(fid, "start", 0) for fid in initially_unlocked(case, persona)}
        self.held: dict[str, tuple[int, str]] = {}  # fact -> (turn, how it matched)
        self.empathy_shown = False
        self._topics = {f.id: PhraseSet(f.topics) for f in case.facts}
        self._triggers = {f.id: PhraseSet(f.triggers) for f in case.facts}
        self._not_with = {f.id: PhraseSet(f.not_with) for f in case.facts}
        self._follow_ups = {
            f.id: PhraseSet([*(case.follow_ups if f.default_follow_ups else []), *f.follow_ups]) for f in case.facts
        }
        self._own_follow_ups = {f.id: PhraseSet(f.follow_ups) for f in case.facts}
        self._empathy = PhraseSet(case.empathy_phrases)
        self._small_talk = PhraseSet(case.small_talk)
        fu_words = {w.rstrip("*") for f in case.facts for p in [*case.follow_ups, *f.follow_ups] for w in p.split()}
        self._function_words = FUNCTION_WORDS | fu_words
        self._complaint = [f.id for f in case.facts if f.category == "presenting_complaint"]

    def _topics_in(self, text: str) -> dict[str, str]:
        out = {}
        for fid, ps in self._topics.items():
            m = ps.first_match(text)
            if m:
                out[fid] = m
        return out

    def is_bare_follow_up(self, q: str) -> bool:
        words = q.split()
        return (
            0 < len(words) <= 12
            and not self._small_talk.first_match(q)
            and all(w in self._function_words or w.isdigit() for w in words)
        )

    def answer_question(self, transcript: str) -> str:
        return answer_question(transcript, self._empathy)

    def reusable_fact(self, question: str) -> Fact | None:
        """A single, explicit case fact whose full answer this student may hear."""
        q = normalize(question)
        clauses = [c for c in _CLAUSE_SPLIT.split(question) if c.strip()]
        if (len(clauses) != 1 or len(q) > 160 or self.is_bare_follow_up(q) or self._small_talk.first_match(q)
                or self._empathy.first_match(q) or re.search(r"\b(?:not|never|no|without)\b", q) or "n't " in q):
            return None
        topics = self._topics_in(q)
        matches = [f for f in self.case.facts if not self._not_with[f.id].first_match(q) and (
            (f.good_question and q == normalize(f.good_question))
            or self._match(f, q, [q], [topics], topics, {}, "none")
        )]
        if len(matches) != 1:
            return None
        fact = matches[0]
        if fact.id in self.unlocked and (not fact.needs_empathy or self.empathy_shown):
            return fact
        return None

    def process(self, question: str, turn: int, previous_question: str = "", last_patient_reply: str = "") -> Decision:
        empathy_now = bool(self._empathy.first_match(normalize(question)))
        asked = self.answer_question(question)
        q = normalize(asked)
        clauses = [normalize(c) for c in _CLAUSE_SPLIT.split(asked) if c.strip()]
        clause_topics = [self._topics_in(c) for c in clauses]
        topics_now: dict[str, str] = {}
        for ct in clause_topics:
            topics_now.update({k: v for k, v in ct.items() if k not in topics_now})

        self.empathy_shown = self.empathy_shown or empathy_now

        # A bare follow-up continues the topic of the previous question or the patient's last
        # reply; with neither, "it" is the presenting complaint ("Since when?").
        context: dict[str, str] = {}
        context_from = "none"
        if not topics_now and self.is_bare_follow_up(q):
            context = self._topics_in(normalize(self.answer_question(previous_question)))
            for k, v in self._topics_in(normalize(last_patient_reply)).items():
                context.setdefault(k, v)
            if context:
                context_from = "previous question / patient's reply"
            else:
                context = {fid: "(presenting complaint)" for fid in self._complaint}
                context_from = "presenting complaint"

        unlocked_now: list[Unlock] = []
        if empathy_now:  # empathy right after a held question releases it
            for fid, (t_held, how) in list(self.held.items()):
                if turn - t_held <= 2 and fid not in self.unlocked:
                    u = Unlock(fid, f"empathy, after {how} (turn {t_held})", turn)
                    self.unlocked[fid] = u
                    unlocked_now.append(u)
                self.held.pop(fid, None)

        held: list[dict[str, str]] = []
        for f in self.case.facts:
            if f.id in self.unlocked or self._not_with[f.id].first_match(q):
                continue
            via = self._match(f, q, clauses, clause_topics, topics_now, context, context_from)
            if via is None:
                continue
            if f.needs_empathy and not self.empathy_shown:
                self.held[f.id] = (turn, via)
                held.append({"fact": f.id, "via": via, "reason": "needs an empathic remark first"})
                continue
            u = Unlock(f.id, via, turn)
            self.unlocked[f.id] = u
            unlocked_now.append(u)
        return Decision(turn, question, unlocked_now, held, context_from)

    def _match(
        self,
        f: Fact,
        q: str,
        clauses: list[str],
        clause_topics: list[dict[str, str]],
        topics_now: dict[str, str],
        context: dict[str, str],
        context_from: str,
    ) -> str | None:
        t = self._triggers[f.id].first_match(q)
        if t:
            return f"trigger '{t}'"
        if f.reveal == "on_topic" and f.id in topics_now:
            return f"topic '{topics_now[f.id]}'"
        # A follow-up counts for a topic in the same clause, or the nearest earlier clause
        # ("Do you smoke? How many a day?"), or the context of a bare follow-up.
        inherited: dict[str, str] = {}
        for c, ct in zip(clauses, clause_topics):
            active = ct or inherited or context
            if ct:
                inherited = ct
            if f.id in active:
                # Falling back to the complaint as the subject is a guess, so only the
                # complaint's own follow-ups ("since when") count, not "how many".
                guessed = active is context and context_from == "presenting complaint"
                fu = (self._own_follow_ups if guessed else self._follow_ups)[f.id].first_match(c)
                if fu:
                    where = "this question" if f.id in topics_now else context_from
                    return f"follow-up '{fu}' + topic '{active[f.id]}' ({where})"
        return None


PENDING_TIMEOUT_S = 2.5  # a committed turn whose transcript never arrives counts as failed

# What transcription models write for room noise, a cough or a voice in the background, and
# back-channel sounds. A turn made only of these gets no reply: the controller deletes it from
# the conversation (or the model answers it later), and if it cut the patient off, he finishes
# his sentence. "Yes", "no", "hello" and "sorry" are real answers and stay out of these lists.
# /api/config serves both lists, so the browser's watchdog skips the same turns.
NOISE_WORDS = frozenset("okay ok yeah yep yup mm mmm mhm hmm hm uh um er erm ah oh huh right alright so well the a and".split())
NOISE_PHRASES = frozenset({"thank you", "thanks", "thank you very much", "thanks for watching", "thank you for watching", "you", "bye", "bye bye"})
MAX_RESUMES_IN_A_ROW = 1  # noise that keeps cutting him off shouldn't make him talk forever


def is_noise(text: str) -> bool:
    words = normalize(text).split()
    return not words or " ".join(words) in NOISE_PHRASES or all(w in NOISE_WORDS for w in words)


@dataclass
class _Pending:
    item_id: str
    t_committed: float
    text: str | None = None  # None until transcribed
    failed: bool = False
    t_stopped: float | None = None
    t_transcript: float | None = None
    speech_seconds: float = 0.0  # how long the student spoke; 0 when unknown (mood.py: pace)


@dataclass
class ControllerSession:
    """Feeds on Realtime server events, returns client events to send back.

    Respond when: the student is not speaking, every committed item since the last reply is
    transcribed (or failed / timed out), and there is something to answer. Then unlock, add a
    private note per newly unlocked fact (delivery "item") or re-send the instructions
    (delivery "instructions"), and ask for a response. If the previous reply hasn't finished
    yet, hold the events until it has (no response.cancel races).
    """

    case: Case
    persona: Persona
    delivery: str = "item"
    log: Callable[..., Any] = lambda kind, **fields: None
    clock: Callable[[], float] = time.monotonic
    disclosure: Disclosure = field(init=False)
    turn: int = 0
    speaking: bool = False
    response_active: bool = False
    awaiting_created: int = 0  # fallback if response.created doesn't echo our metadata
    pending: list[_Pending] = field(default_factory=list)
    bypassed: set[str] = field(default_factory=set)  # items answered by someone else, transcript still due
    deferred: list[dict[str, Any]] = field(default_factory=list)
    previous_question: str = ""
    last_patient_reply: str = ""
    cut_off: bool = False  # the last reply was stopped by voice activity before it finished
    resumes_in_a_row: int = 0
    _t_stopped: float | None = None
    mood: Any = field(init=False)  # mood.MoodEngine: how the way the student talks changes his delivery
    _speech_start_ms: int = -1
    _t_started: float = 0.0
    _speech_seconds: float = 0.0
    _heard_ms: int = 0  # how much of the last reply played before the student cut in (mood.py)

    def __post_init__(self) -> None:
        from .mood import MoodEngine  # here, not at the top: mood.py builds on this module's PhraseSet

        self.disclosure = Disclosure(self.case, self.persona)
        self.mood = MoodEngine(self.case, self.persona)

    @property
    def unlocked(self) -> list[str]:
        return list(self.disclosure.unlocked)

    def credit(self, fact_id: str, via: str, item_id: str, question: str) -> None:
        """An approved bank answer told the student this fact. Count it as found, like an unlock, so the
        feedback scores what was said and later replies may build on it."""
        if fact_id in self.disclosure.unlocked:
            return
        u = Unlock(fact_id, via, self.turn)
        self.disclosure.unlocked[fact_id] = u
        self.disclosure.held.pop(fact_id, None)
        self.log("controller_bank", turn=self.turn, item_ids=[item_id], question=question,
                 unlocked_now=[{"fact": u.fact, "via": u.via}], unlocked_total=self.unlocked)

    # --- events ------------------------------------------------------------------------

    def handle(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        t = event.get("type", "")
        now = self.clock()
        if t == "input_audio_buffer.speech_started":
            self.speaking = True
            self._speech_start_ms = event.get("audio_start_ms", -1)
            self._t_started = now
        elif t == "input_audio_buffer.speech_stopped":
            self.speaking = False
            self._t_stopped = now
            self._speech_seconds = self._measure_speech(event, now)
        elif t == "input_audio_buffer.committed":
            item = event.get("item_id")
            if item and not any(p.item_id == item for p in self.pending):
                self.pending.append(_Pending(item, t_committed=now, t_stopped=self._t_stopped,
                                             speech_seconds=self._speech_seconds))
                self._speech_seconds = 0.0
            self.speaking = False
        elif t in ("conversation.item.input_audio_transcription.completed", "conversation.item.input_audio_transcription.failed"):
            item = event.get("item_id")
            text = (event.get("transcript") or "").strip() if t.endswith("completed") else ""
            if item in self.bypassed:
                self.bypassed.discard(item)
                return self._notes_only(text, "controller_late_transcript", [item])
            p = self._pending(item)
            if p:
                p.text, p.failed, p.t_transcript = text, t.endswith("failed"), now
        elif t == "response.created":
            self.response_active = True
            self.cut_off = False  # a new reply replaces the one that was cut off
            self._heard_ms = 0
            meta = (event.get("response") or {}).get("metadata") or {}
            ours = meta.get("source") == "controller" if meta else self.awaiting_created > 0
            if ours:
                self.awaiting_created = max(0, self.awaiting_created - 1)
            else:
                return self._bypass(meta.get("source") or "unknown")
        elif t == "response.done":
            self.response_active = False
            if (event.get("response") or {}).get("status") == "cancelled":
                self.cut_off = True  # voice activity stopped it while it was being generated
            if self.deferred:
                out, self.deferred = self.deferred, []
                return out
        elif t == "conversation.item.truncated":
            self.cut_off = True  # stopped while playing; the model keeps only what was heard
            self._heard_ms = int(event.get("audio_end_ms") or 0)
        elif t == "response.output_audio_transcript.done":
            self.last_patient_reply = event.get("transcript") or ""
        elif t == "error":
            err = event.get("error") or {}
            self.log("controller_error_event", error=err)
            # A rejected client event (e.g. our response.create): stop counting on it. A failed
            # delete of a noise item (already gone) changes nothing.
            if not str(err.get("event_id") or "").startswith("noise_"):
                self.awaiting_created = max(0, self.awaiting_created - 1)
        return self._maybe_respond(now)

    def tick(self) -> list[dict[str, Any]]:
        """Call regularly (sideband: twice a second). Gives up on transcripts that never came."""
        now = self.clock()
        for p in self.pending:
            if p.text is None and now - p.t_committed > PENDING_TIMEOUT_S:
                p.text, p.failed = "", True
                self.log("transcript_timeout", item_id=p.item_id)
        return self._maybe_respond(now)

    def after_reconnect(self) -> list[dict[str, Any]]:
        """The sideband reconnected: events may have been missed, so don't trust the state."""
        self.response_active = False
        self.awaiting_created = 0
        out, self.deferred = self.deferred, []
        return out

    # --- internals ---------------------------------------------------------------------

    def _pending(self, item_id: str | None) -> _Pending | None:
        for p in self.pending:
            if p.item_id == item_id:
                return p
        return None

    def _question_text(self, items: Iterable[_Pending]) -> str:
        return " ".join(p.text for p in items if p.text)

    def _notes(self, unlocks: list[Unlock]) -> list[dict[str, Any]]:
        if self.delivery != "item":
            return []
        return [
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "system",
                    "content": [{"type": "input_text", "text": unlock_note(self.case.fact(u.fact), self.persona)}],
                },
            }
            for u in unlocks
        ]

    def _measure_speech(self, stopped: dict[str, Any], now: float) -> float:
        """Return how long the student spoke: from the audio offsets when the event has them, else the clock."""
        start = stopped.get("audio_start_ms", self._speech_start_ms)
        end = stopped.get("audio_end_ms", -1)
        if isinstance(start, int) and isinstance(end, int) and 0 <= start < end:
            return (end - start) / 1000
        return now - self._t_started if self._t_started else 0.0

    def _update_mood(self, question: str, unlocks: list[Unlock], speech_seconds: float = 0.0,
                     heard_ms: int = 0) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Move the mood by this question; on a change, tell the live model with a private note."""
        change = self.mood.update(question, self.turn, [self.case.fact(u.fact) for u in unlocks],
                                  self.last_patient_reply, speech_seconds, heard_ms)
        notes: list[dict[str, Any]] = []
        if (change.changed or self.mood.confusing_term()) and self.delivery == "item":
            notes.append({
                "type": "conversation.item.create",
                "item": {"type": "message", "role": "system",
                         "content": [{"type": "input_text", "text": self.mood.mood_note()}]},
            })
        return notes, change.as_log()

    def _bypass(self, source: str) -> list[dict[str, Any]]:
        """Someone else (the browser watchdog) started a reply. Don't answer the same turn
        twice, but still unlock what was asked so later turns know it."""
        out: list[dict[str, Any]] = []
        if self.deferred:  # our held reply is now redundant; keep only its notes
            out += [e for e in self.deferred if e["type"] != "response.create"]
            self.deferred = []
        if not self.pending:
            return out
        known = [p for p in self.pending if p.text is not None]
        self.bypassed |= {p.item_id for p in self.pending if p.text is None}
        question = self._question_text(known)
        self.pending.clear()
        if question:
            out += self._notes_only(question, "controller_bypassed", [p.item_id for p in known], source=source)
        else:
            self.log("controller_bypassed", source=source, item_ids=sorted(self.bypassed), unlocked_now=[])
        return out

    def _notes_only(self, question: str, kind: str, item_ids: list[str], **extra: Any) -> list[dict[str, Any]]:
        if is_noise(question):
            return []
        self.turn += 1
        decision = self.disclosure.process(question, self.turn, self.previous_question, self.last_patient_reply)
        self.previous_question = question
        mood_notes, mood = self._update_mood(question, decision.unlocked_now)
        self.log(
            kind,
            turn=self.turn,
            item_ids=item_ids,
            question=question,
            unlocked_now=[{"fact": u.fact, "via": u.via} for u in decision.unlocked_now],
            held=decision.held,
            mood=mood,
            **extra,
        )
        return [*self._notes(decision.unlocked_now), *mood_notes]

    def _response(self, reason: str = "") -> dict[str, Any]:
        response: dict[str, Any] = {"metadata": {"source": "controller", "turn": str(self.turn)}}
        if reason:
            response["metadata"]["reason"] = reason
        if self.delivery == "instructions":
            response["instructions"] = build_instructions(self.case, self.persona, "controller", self.unlocked,
                                                          mood_section=self.mood.mood_section())
        self.awaiting_created += 1
        return {"type": "response.create", "response": response}

    def _send_or_hold(self, now_out: list[dict[str, Any]], reply: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.response_active:
            # The previous reply's response.done hasn't arrived (the server cancels it on
            # barge-in); creating a new one now would be rejected. Send when it's done.
            self.deferred = [*[e for e in self.deferred if e["type"] != "response.create"], *reply]
            return now_out
        return [*now_out, *reply]

    def _skip_noise(self, noise: list[_Pending]) -> list[dict[str, Any]]:
        """Forget noise turns, so the model doesn't answer them later either."""
        if not noise:
            return []
        self.log("controller_skip", item_ids=[p.item_id for p in noise], texts=[p.text for p in noise], reason="noise")
        return [{"type": "conversation.item.delete", "event_id": f"noise_{p.item_id}", "item_id": p.item_id} for p in noise]

    def _maybe_respond(self, now: float) -> list[dict[str, Any]]:
        if self.speaking or not self.pending or any(p.text is None for p in self.pending):
            return []
        # A failed transcription may still be a real question: answer it from the audio.
        noise = [p for p in self.pending if not p.failed and is_noise(p.text or "")]
        asked = [p for p in self.pending if p not in noise]
        deletes = self._skip_noise(noise)
        heard_ms, self._heard_ms = self._heard_ms, 0  # a cough that cut him off is no interruption
        if not asked:
            self.pending.clear()
            if not self.cut_off or self.resumes_in_a_row >= MAX_RESUMES_IN_A_ROW:
                return deletes
            # Noise stopped him mid-sentence: let him finish instead of going silent.
            self.cut_off = False
            self.resumes_in_a_row += 1
            note = {
                "type": "conversation.item.create",
                "item": {"type": "message", "role": "system", "content": [{"type": "input_text", "text": resume_note()}]},
            }
            self.log("controller_resume", turn=self.turn, item_ids=[p.item_id for p in noise], deferred=self.response_active)
            return self._send_or_hold(deletes, [note, self._response("resume")])

        self.resumes_in_a_row = 0
        question = self._question_text(asked)
        self.turn += 1
        t0 = time.perf_counter()
        decision = self.disclosure.process(question, self.turn, self.previous_question, self.last_patient_reply)
        mood_notes, mood = self._update_mood(question, decision.unlocked_now, sum(p.speech_seconds for p in asked),
                                             heard_ms)
        out = [*self._notes(decision.unlocked_now), *mood_notes, self._response()]

        last = asked[-1]
        stt_ms = None
        if last.t_stopped is not None and last.t_transcript is not None:
            stt_ms = round((last.t_transcript - last.t_stopped) * 1000)
        self.log(
            "controller",
            turn=self.turn,
            item_ids=[p.item_id for p in asked],
            question=question,
            transcription_failed=any(p.failed for p in asked),
            unlocked_now=[{"fact": u.fact, "via": u.via} for u in decision.unlocked_now],
            held=decision.held,
            context=decision.context,
            unlocked_total=self.unlocked,
            empathy_shown=self.disclosure.empathy_shown,
            mood=mood,
            stt_ms=stt_ms,
            decision_ms=round((time.perf_counter() - t0) * 1000, 2),
            delivery=self.delivery,
            sent=[e["type"] for e in out],
            deferred=self.response_active,
        )
        self.previous_question = question or self.previous_question
        self.pending.clear()
        return self._send_or_hold(deletes, out)
