"""Patient mood: how the way the student talks changes how the patient feels and sounds.

Rules only (no model call, no extra latency): signals in the student's question move anxiety and
irritation (0 to 4) away from the persona's baseline; calm turns let them drift back. The signals
follow what communication exams score: empathy, plain language, structure (Berliner Global Rating
Scale; Calgary-Cambridge guide items 15, 27, 29). The patient's facts never change, only his delivery.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Iterable

from .cases import Case, Fact, Persona
from .controller import PhraseSet, normalize
from .feedback import JARGON

LEVEL_MAX = 4
RECENT_QUESTIONS = 12  # a question that repeats one of these counts as asked again
# Medical words an ordinary patient still knows; every other JARGON term makes her confused.
UNDERSTOOD_TERMS = ("acute", "chronic", "hypertension", "radiat", "nocturnal", "bilateral", "unilateral", "oedema", "edema")
# Words a student puts in front of a question they are asking again; any number of them are ignored
# when comparing, but only at the start ("has it returned again?" keeps its "again").
_REPEAT_LEAD_IN = re.compile(
    r"^ (?:(?:asking again|let me ask again|i'll ask again|what did you say|what was that|say that again|"
    r"i didn't catch that|sorry|so|wait|um|uh|er|okay|ok|well|pardon|hang on|hold on|excuse me) )+")
# A worried patient who keeps feeling unheard gets frustrated rather than ever more scared: from this
# anxiety level on, what would worry him more makes him irritated instead (first listening test).
FRUSTRATED_AT = 3
# Calming brings a patient at most this far below his usual self: rapport alone doesn't cure a worrier.
CALM_FLOOR_BELOW_BASELINE = 1

# Opening and rapport (Calgary-Cambridge: initiating the session; summarising). The first questions
# should greet and say who is asking; leaving that out leaves the patient feeling not taken seriously.
OPENING_QUESTIONS = 2  # a greeting may come alone first ("Hello"), the introduction with the question
GREETINGS = ["hello", "hi", "hey", "good morning", "good afternoon", "good evening", "nice to meet you"]
INTRODUCTIONS = ["i'm", "i am", "my name", "student doctor", "medical student", "i'll be", "i will be"]
SUMMARIES = [
    "summarise", "summarize", "sum up", "recap", "so far you've told me", "so far you told me",
    "if i understand", "if i've understood", "just to check i've", "let me check i've", "what you're saying is",
]
SUMMARIES_COUNTED = 2  # a third summary in one interview is no longer reassuring

# A word in front of an alarm phrase that takes the alarm back ("I don't think it's serious").
NEGATIONS = ("not", "don't", "dont", "doesn't", "no", "unlikely", "nothing", "never", "rule out", "ruled out")
NEGATION_WINDOW = 4  # words before the alarm phrase that are checked for a negation

# The patient asked something back ("What's angina?", "Is it bad?") and the student moved on.
# Answered means: the student picks up a word of the question, or says something that answers it.
ANSWER_MARKERS = (
    "it means", "that means", "means", "good question", "fair question", "we'll", "we will", "let's",
    "let me", "i'll", "i will", "i don't know", "not sure", "too early", "find out", "it could", "it might",
    "it may", "don't worry", "no need to worry", "explain", "that's", "i understand",
    "is a", "is an", "is when", "is like", "it's a", "it's when", "it's like", "basically", "in other words",
)
ANSWER_OPENERS = ("yes", "yeah", "no", "sure", "good", "fair")
TAG_QUESTIONS = ("you know", "right", "isn't it", "eh", "yeah", "innit", "see", "don't you think")
# Patient questions that only invite the next question ("What do you want to know?"): asking on is the answer.
INVITATIONS = ["want to know", "like to know", "need to know", "where should i start", "where do i start",
               "shall i start", "should i start", "what else", "anything else"]
# Asking for the patient's ideas, concerns and expectations (Calgary-Cambridge) shows interest in him.
ICE_QUESTIONS = ["most concerned", "most worried", "concerned about", "worried about", "worrying you",
                 "what worries you", "on your mind", "what do you think it", "what do you think is causing",
                 "what do you think might", "hoping for", "hoping we", "expecting from", "what would you like"]
# The patient didn't catch the question ("Have I ever had what, doctor?"): the student's next words answer it.
CLARIFICATIONS = ["what do you mean", "what was that", "say that again", "come again", "what did you say",
                  "pardon", "sorry what"]
COMMON_WORDS = {
    "what", "that", "this", "does", "have", "with", "about", "there", "they", "then", "than", "your",
    "would", "could", "should", "will", "know", "doctor", "really", "think", "something", "anything",
}

# The student's pace, from words per second of speech. Compared with his own pace first, because
# people speak at different speeds; the absolute limit catches a rush before that is known.
# Both numbers are first guesses: tune them with real sessions.
TEMPO_MIN_WORDS = 4  # shorter questions say little about pace
TEMPO_MIN_SECONDS = 1.0
TEMPO_CALIBRATION = 2  # questions that set the student's own pace before "faster than usual" counts
RUSHED_FACTOR = 1.35  # this much faster than his own median pace
RUSHED_WORDS_PER_SECOND = 3.8
RUSHED_MIN_WORDS = 8  # short questions always come out fast (first listening test: 7 words at 3.5 words/s)

# An unsure student: fillers, a stutter ("the the") or very slow speech. The transcription may
# drop fillers, so pace and stutters count too. First guesses as well.
FILLERS = {"um", "umm", "uh", "uhm", "erm", "er", "ehm", "hmm"}
FILLERS_TO_COUNT = 2  # one "um" is normal speech
REPEATS_ALLOWED = {"very", "really", "no", "yes", "so", "bye"}  # doubled on purpose, not a stutter
SLOW_FACTOR = 0.6  # this much slower than his own median pace
SLOW_WORDS_PER_SECOND = 1.3
SLOW_MIN_WORDS = 6

# Cutting the patient off while she speaks (Calgary-Cambridge: let the patient complete statements
# without interruption). Both pipelines report it (live: the server; turn: the browser, X-Heard-Ms).
# Once she has said three words (at a conversational ~2.5 words a second) it counts and she gets angry,
# whoever she is; before that both simply started at once. A first guess: tune it with real sessions.
INTERRUPT_MIN_WORDS = 3
INTERRUPT_WORDS_PER_SECOND = 2.5
INTERRUPT_MIN_HEARD_MS = round(INTERRUPT_MIN_WORDS / INTERRUPT_WORDS_PER_SECOND * 1000)

# Sensitive topics (Calgary-Cambridge: signposting transitions). Asked out of the blue they embarrass
# or put off the patient. Fine: a signpost in this or the last question ("I'd like to ask some personal
# questions, is that okay?"), a follow-up on the same topic, or the patient raised it himself.
SENSITIVE_TOPICS = {
    "sexual health": ["sex", "sexual*", "intercourse", "condom*", "sti", "std", "erection*", "sexual partner*"],
    "drugs": ["recreational drug*", "illegal drug*", "street drug*", "cocaine", "cannabis", "weed", "heroin",
              "ecstasy", "mdma", "amphetamine*", "do you use drugs", "take any drugs"],
    "mental health": ["depress*", "suicid*", "kill yourself", "end your life", "harm yourself", "self harm",
                      "mental health", "psychiatr*"],
}
SIGNPOSTS = [
    "personal question*", "sensitive", "i'd like to ask", "i would like to ask", "i need to ask", "i have to ask",
    "ask everyone", "ask all my patients", "ask all patients", "routine question*", "standard question*",
    "if that's okay", "if that is okay", "if you don't mind", "is it okay if", "is that okay", "would you mind",
    "may i ask", "can i ask", "move on", "moving on", "change the topic", "different topic",
    "questions about", "confidential",
]

# Body language from the optional camera (Berliner Global Rating Scale: non-verbal expression). The browser
# reports what it saw during one patient answer: gaze and head movement only, never video and never the
# student's emotions (EU AI Act Art. 5(1)(f)). Taking notes is normal, so looking away only counts when the
# patient says something that matters to him. All numbers are first guesses: tune them with real sessions.
NONVERBAL = "nonverbal expression"
NONVERBAL_MIN_SECONDS = 2.0  # shorter answers say little about attention
LOOKED_AWAY_BELOW = 0.4  # share of the answer spent looking at the screen
TURNED_AWAY_SECONDS = 2.0  # head turned clearly to the side, at any moment
EMOTIONAL_ANXIETY = 2  # from this anxiety level on (now or by nature), every answer matters to the patient
EMOTIONAL_SIGNALS = {"opened", "alarm", "abrupt_topic"}  # the question before made this answer matter

ANXIETY_BASELINE = {"low": 0, "medium": 1, "high": 2}  # from HEXACO emotionality
IRRITATION_BASELINE = {"low": 1, "medium": 0, "high": 0}  # from HEXACO agreeableness

# Temperament: calm questions in a row before a feeling moves one step back to baseline. HEXACO facets
# (hexaco.org scale descriptions): Anxiety, high scorers keep worrying, low ones stay calm under stress;
# Forgivingness, low scorers hold grudges, high ones readily reconcile. A rise stays one step per question.
ANXIETY_SETTLE_TURNS = {"low": 1, "medium": 2, "high": 3}  # from HEXACO emotionality
IRRITATION_SETTLE_TURNS = {"low": 3, "medium": 2, "high": 1}  # from HEXACO agreeableness

# How a level sounds. The model follows sentence length, openers and pauses far more reliably than
# words about the voice, and short broken sentences already sound tense. Keep it realistic, no theatre.
# Each persona shows a feeling in its own way, picked from its traits (expression_of). Level 0 is calm.
CALM = "You feel calm. Normal sentences at a steady pace."
ANXIETY_STYLES = {
    "open": [  # shows the worry: the anxious, the frightened
        CALM,
        "You are a little uneasy. Start some answers with \"Well...\" and pause briefly before the important part.",
        "You are worried. Speak a bit faster, in short sentences of at most 10 words, "
        "and now and then start a sentence again (\"It's... it's when I...\").",
        "You are scared. Very short sentences of at most 6 words, broken up with \"...\". "
        "Take a quick breath before you answer. Once, ask whether it's bad.",
        "You are very frightened but still in control. Speak slowly and quietly, a few words at a time, "
        "with long pauses (\"I... I don't know.\").",
    ],
    "masking": [  # hides it and plays it down: the downplayer, the stoic, the minimiser
        CALM,
        "Something bothers you, but you hide it. Keep it casual; your answers just get a bit shorter.",
        "You are worried but you hide it. Answer in at most 8 words and play it down "
        "(\"I'm sure it's nothing.\").",
        "You are scared and try hard to hide it. Very short answers of at most 6 words. "
        "A short forced laugh, then a pause before you go on.",
        "The mask slips. You go quiet: slow, serious, a few words at a time (\"Right... okay.\").",
    ],
    "joking": [  # covers it with jokes: the joker, the chatty one
        CALM,
        "Something bothers you; you make a light joke about it and move on.",
        "You are worried and cover it with jokes: a quick joke, a nervous laugh, then a short answer.",
        "You are scared; the jokes get forced and shorter (\"Ha... well.\"), with pauses in between.",
        "The jokes stop. You go quiet and speak slowly, a few words at a time.",
    ],
    "withdrawn": [  # shrinks back: the embarrassed
        CALM,
        "You are a little uneasy: you get quieter and your answers shorter.",
        "You are worried and shrink back: quiet answers of at most 8 words, and you apologise (\"Sorry...\").",
        "You are scared and embarrassed: very quiet, at most 5 words, a long pause before you answer.",
        "You can hardly speak: a few quiet words with long pauses (\"I... sorry.\").",
    ],
    "composed": [  # stays factual: the organised
        CALM,
        "You are a little uneasy but stay factual; your answers get slightly shorter.",
        "You are worried but keep it together: precise, short sentences and a small pause before the important part.",
        "You are scared but try to stay in control: clipped, factual answers; once, ask directly what it means.",
        "Your composure cracks: slow and quiet, a few words at a time.",
    ],
}
# Irritation here means feeling put off and not taken seriously, more than plain annoyance.
IRRITATION_STYLES = {
    "curt": [  # low agreeableness: blunt
        "",
        "You feel a bit put off: shorter, more guarded answers.",
        "You feel you're not being taken seriously: one flat sentence of at most 6 words; "
        "start with \"Look,\" when it fits.",
        "You are clearly annoyed: at most 5 flat words; start with \"Like I said,\" when it fits.",
        "You are fed up: two or three curt words, but never rude or insulting.",
    ],
    "sarcastic": [  # dry humour: a dry edge
        "",
        "You feel a bit put off: shorter, more guarded answers.",
        "You feel you're not being taken seriously: short answers with a dry, slightly sarcastic edge.",
        "You are clearly annoyed: at most 5 words, dry and sarcastic (\"Like I said.\").",
        "You are fed up: two or three curt words, but never rude or insulting.",
    ],
    "polite": [  # high agreeableness: stays polite, gets tight
        "",
        "You feel a bit put off: still polite, but shorter and more guarded.",
        "You feel you're not being taken seriously: polite but tight, short answers (\"Sorry, as I said...\").",
        "You are upset but stay polite: very short answers, and you breathe out before you answer.",
        "You are close to giving up: very short, quiet, polite answers.",
    ],
    "guarded": [  # everyone else
        "",
        "You feel a bit put off: shorter, more guarded answers.",
        "You feel you're not being taken seriously: one flat sentence of at most 6 words.",
        "You are clearly annoyed: at most 5 flat words; start with \"Like I said,\" when it fits.",
        "You are fed up: two or three curt words, but never rude or insulting.",
    ],
}
EXPRESSION_LABELS = {  # for the mood view: how this patient shows it
    "open": "shows the worry openly",
    "masking": "hides the worry and plays it down",
    "joking": "covers the worry with jokes",
    "withdrawn": "goes quiet and shrinks back",
    "composed": "stays factual and composed",
    "curt": "gets blunt when put off",
    "sarcastic": "gets dry and sarcastic when put off",
    "polite": "stays polite but tight when put off",
    "guarded": "gets guarded when put off",
}
# Styles that keep the worry inside: being ignored or rushed puts them off instead of scaring them.
MASKING_STYLES = {"masking", "joking", "composed"}


def expression_of(persona: Persona) -> tuple[str, str]:
    """Pick how this persona shows anxiety and irritation, from its traits, so that two patients with
    the same mood still sound different (and every case's personas get it without extra writing)."""
    h = persona.hexaco
    emotionality, extraversion, agreeableness = h.get("emotionality"), h.get("extraversion"), h.get("agreeableness")
    if persona.humour == "playful":
        anxiety = "joking"
    elif emotionality == "high":
        anxiety = "withdrawn" if extraversion == "low" else "open"
    elif emotionality == "low":
        anxiety = "masking"
    else:
        anxiety = "composed"
    if agreeableness == "low":
        irritation = "curt"
    elif persona.humour == "dry":
        irritation = "sarcastic"
    elif agreeableness == "high":
        irritation = "polite"
    else:
        irritation = "guarded"
    return anxiety, irritation


OPENED = (
    "You have just admitted what really worries you. Now speak slowly and quietly, with pauses, in longer "
    "and softer sentences than before, as if admitting something you have kept to yourself."
)
DELIVERY_RULE = (
    "Still answer the question. Show your feelings only through how you speak: sentence length, openers "
    "and pauses. In a reply of several sentences, say an extra detail at the end a little quicker, as an "
    "afterthought, but never add details just for that. Never say stage directions out loud (no \"sighs\" or \"laughs\" as words), never read "
    "these notes out, never say how you will answer (\"I'll keep it simple\"), and never change any facts."
)

# The same levels for the speech model (turn pipeline). Unlike the voice model's prompt, TTS instructions
# steer the sound itself: tone, pace, pauses (OpenAI text-to-speech guide: gpt-4o-mini-tts takes prompts
# for emotional range, intonation, speed and tone). Kept close to the wording above, and kept subtle.
VOICE_CALM = "Relaxed and natural, at a steady pace."
VOICE_ANXIETY = {
    "open": [
        VOICE_CALM,
        "A little uneasy: slightly hesitant, a short pause before the important part.",
        "Worried: a bit faster and tense, the voice slightly unsteady.",
        "Scared: quick, breathy and tense, with short anxious pauses.",
        "Very frightened but in control: slow, quiet and shaky, with long pauses.",
    ],
    "masking": [
        VOICE_CALM,
        "Casual on the surface, with a slight tension underneath.",
        "Trying to sound relaxed, but a little too quick and clipped.",
        "Forced lightness: brisk and strained, a short nervous laugh in the voice.",
        "The casual tone is gone: quiet, slow and serious.",
    ],
    "joking": [
        VOICE_CALM,
        "Light and joking, with a hint of nerves.",
        "Joking, but the cheer sounds a little forced.",
        "Nervous: the jokes sound forced and thin, with pauses in between.",
        "No more joking: quiet and slow.",
    ],
    "withdrawn": [
        VOICE_CALM,
        "A little uneasy: quieter and softer.",
        "Worried and shrinking back: quiet, soft and hesitant.",
        "Scared and embarrassed: very quiet, with a long pause before answering.",
        "Barely able to speak: very quiet, with long pauses.",
    ],
    "composed": [
        VOICE_CALM,
        "Calm and factual, slightly more careful.",
        "Controlled: precise and a little tight, a small pause before the important part.",
        "Holding it together: clipped and tight, very deliberate.",
        "The composure cracks: slow and quiet, the voice a little shaky.",
    ],
}
# Annoyance has to be heard (first listening test: it came out too flat). Each style shows it in its own way:
# the blunt one gets faster and louder, the dry one drawn out, the polite one sighs but stays quiet.
VOICE_IRRITATION = {
    "curt": ["", "A little short.", "Curt and a bit faster, an impatient breath out before answering.",
             "Impatient: faster and a little louder, clipped, with a short annoyed sigh.",
             "Fed up: fast, louder and sharp, but not rude."],
    "sarcastic": ["", "A slightly dry edge.", "Dry and a little drawn out, with a sarcastic edge and a small sigh.",
                  "Pointedly sarcastic: slow, drawn-out words and an audible sigh before answering.",
                  "Fed up: a heavy sigh, then flat and cutting, but not rude."],
    "polite": ["", "Still friendly, a little reserved.", "Polite but cooler and tight, with a small tired sigh.",
               "Strained politeness: an audible tired sigh before answering, a little faster.",
               "Quiet and tired, a heavy sigh, still polite."],
    "guarded": ["", "Slightly reserved.", "Guarded and flat, a short breath out before answering.",
                "Impatient: a bit faster and louder, with a short annoyed sigh.",
                "Fed up: fast and sharp, a heavy sigh, but not rude."],
}
VOICE_OPENED = "Now softer and slower, as if admitting something kept to yourself."
# Each sentence has its own feeling too, not only the mood (first listening test: "Angina?" sounded unsurprised).
# Only in short replies: on longer sentences it slowed the chatty one down and stressed odd words (TTS compare).
VOICE_SENTENCE = (
    "In very short replies or questions back, let the feeling show: puzzled and a little drawn out when you "
    "say no to something you don't know (\"Nooo?\"), a small sigh before admitting something. "
    "Longer sentences: a steady pace and normal word stress, never stretch or stress single words."
)
VOICE_RULE = "Keep it realistic, like a real patient: no crying or shouting, but sighs and a raised voice are fine when annoyed."
# Several sentences in one reply came out like a list: the same pace and the same pause after each (listening test).
# Only for those replies, so the stored clips of one-sentence answers stay valid.
VOICE_RHYTHM = (
    "This reply has several sentences: don't say them like a list, with the same pace and pause after each. "
    "Keep the main answer at your pace; say an extra detail at the end a little quicker and lighter, with only "
    "a short pause before it, as if it just came to mind (\"Oh, and...\")."
)
RHYTHM_MIN_WORDS = 12  # "No. Never." needs no rhythm


def with_rhythm(style: str, text: str) -> str:
    """Add the rhythm note to the speech style when the reply has several sentences, so they don't sound like a list."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
    if len(sentences) < 2 or len(text.split()) < RHYTHM_MIN_WORDS:
        return style
    return f"{style} {VOICE_RHYTHM}"


@dataclass(frozen=True)
class Signal:
    """One thing the student did that moves the patient's mood, with the words that showed it."""

    kind: str  # empathy, alarm, jargon, repeat, ignored, abrupt_topic, interrupted, rushed, hesitant, no_greeting, ...
    source: str  # text, voice or video (the optional camera)
    anxiety: int
    irritation: int
    quote: str
    criterion: str  # the exam criterion it belongs to (Berliner Global Rating Scale)


@dataclass(frozen=True)
class Mood:
    """The patient's feelings right now."""

    anxiety: int
    irritation: int
    opened: bool = False


@dataclass(frozen=True)
class Nonverbal:
    """What the camera saw while the patient answered (shares are 0 to 1 of the answer's length)."""

    seconds: float
    looking: float  # looking at the screen, where the patient is
    turned_away_s: float  # head turned clearly to the side
    nods: int
    leaning: float  # leaning towards the screen

    def merged(self, other: Nonverbal) -> Nonverbal:
        """Join two reports for one turn (the patient spoke twice before the next question)."""
        total = self.seconds + other.seconds
        if total <= 0:
            return other

        def share(a: float, b: float) -> float:
            return (a * self.seconds + b * other.seconds) / total

        return Nonverbal(total, share(self.looking, other.looking), self.turned_away_s + other.turned_away_s,
                         self.nods + other.nods, share(self.leaning, other.leaning))


@dataclass(frozen=True)
class MoodChange:
    """What one turn did to the mood, kept for the log and the feedback screen."""

    turn: int
    before: Mood
    after: Mood
    signals: list[Signal]

    @property
    def changed(self) -> bool:
        return self.before != self.after

    def as_log(self) -> dict[str, Any]:
        """Return the fields written to the session log."""
        return {
            "turn": self.turn,
            "before": {"anxiety": self.before.anxiety, "irritation": self.before.irritation, "opened": self.before.opened},
            "after": {"anxiety": self.after.anxiety, "irritation": self.after.irritation, "opened": self.after.opened},
            "signals": [
                {"kind": s.kind, "source": s.source, "anxiety": s.anxiety, "irritation": s.irritation,
                 "quote": s.quote, "criterion": s.criterion}
                for s in self.signals
            ],
        }


_TOPICS = {topic: PhraseSet(phrases) for topic, phrases in SENSITIVE_TOPICS.items()}
_SIGNPOSTS = PhraseSet(SIGNPOSTS)
# Same spelling as the student's normalized text ("that's" becomes "that"), padded to whole words.
_MARKERS = [normalize(m) for m in ANSWER_MARKERS]
_TAGS = tuple(normalize(t).strip() for t in TAG_QUESTIONS)
_INVITATIONS = PhraseSet(INVITATIONS)
_ICE = PhraseSet(ICE_QUESTIONS)
_CLARIFICATIONS = PhraseSet(CLARIFICATIONS)


class TextSignals:
    """Finds mood signals in the transcribed question."""

    def __init__(self, case: Case):
        self._empathy = PhraseSet(case.empathy_phrases)
        self._alarm = PhraseSet(case.alarm_phrases)
        self._jargon = PhraseSet(JARGON)

    def ignored_question(self, question: str, last_patient_reply: str) -> str:
        """Return the patient's own question if the student just went past it, else an empty string."""
        asked = [q.strip() for q in re.findall(r"[^.!?]*\?", last_patient_reply)]
        asked = [q for q in asked if len(q.split()) >= 2 and not normalize(q).strip().endswith(_TAGS)
                 and not _INVITATIONS.first_match(normalize(q)) and not _asks_to_repeat(q)]
        if not asked:
            return ""
        text = normalize(question)
        words = text.split()
        if (words and words[0] in ANSWER_OPENERS) or any(m in text for m in _MARKERS):
            return ""
        if self._empathy.first_match(text) or _ICE.first_match(text):
            return ""
        for q in asked:
            if not _shares_content_word(normalize(q), words):
                return q
        return ""

    def detect(self, question: str, recent_questions: Iterable[str]) -> list[Signal]:
        """Return every signal in this question; empty when the student said nothing that matters."""
        text = normalize(question)
        signals: list[Signal] = []
        if phrase := self._empathy.first_match(text):
            signals.append(Signal("empathy", "text", -1, -1, phrase, "empathy"))
        elif phrase := _ICE.first_match(text):
            signals.append(Signal("ice", "text", -1, 0, phrase, "empathy"))
        if phrase := self._unnegated_alarm(text):
            signals.append(Signal("alarm", "text", 1, 0, phrase, "empathy"))
        if phrase := self._jargon.first_match(text):
            stem = phrase.rstrip("*")
            word = next((w for w in text.split() if w.startswith(stem)), stem)  # the doctor's own word
            signals.append(Signal("jargon", "text", 0, 1, word, "verbal expression"))
        if self._is_repeat(text, recent_questions):
            signals.append(Signal("repeat", "text", 0, 1, question.strip(), "structure"))
        return signals

    def _unnegated_alarm(self, text: str) -> str:
        """Return the first alarm phrase that isn't taken back by a negation just before it."""
        for phrase, rx in self._alarm.items:
            for m in rx.finditer(text):
                before = text[: m.start()].split()[-NEGATION_WINDOW:]
                window = " " + " ".join(before) + " "
                if not any(f" {n} " in window for n in NEGATIONS):
                    return phrase
        return ""

    @staticmethod
    def _is_repeat(text: str, recent_questions: Iterable[str]) -> bool:
        """Compare normalized question words after stripping explicit repetition lead-ins."""
        words = set(_REPEAT_LEAD_IN.sub(" ", text).split())
        if len(words) < 3:
            return False
        for previous in recent_questions:
            old = set(_REPEAT_LEAD_IN.sub(" ", normalize(previous)).split())
            if old and len(words & old) / len(words | old) >= 0.8:
                return True
        return False


class DeliverySignals:
    """Finds signals in how the student speaks (pace, hesitation), compared with his own pace so far."""

    def __init__(self) -> None:
        self._rates: list[float] = []

    def detect(self, question: str, speech_seconds: float) -> list[tuple[str, str]]:
        """Return (kind, quote) pairs; their effect depends on the persona (MoodEngine)."""
        words = normalize(question).split()
        if hesitation := _hesitation(words):
            self._pace(words, speech_seconds)  # still part of his own pace
            return [("hesitant", hesitation)]
        rate, own = self._pace(words, speech_seconds)
        if not rate:
            return []
        fast = rate >= RUSHED_WORDS_PER_SECOND or (own and rate >= own * RUSHED_FACTOR)
        if fast and len(words) >= RUSHED_MIN_WORDS:
            return [("rushed", f"{rate:.1f} words/s")]
        slow = rate <= SLOW_WORDS_PER_SECOND or (own and rate <= own * SLOW_FACTOR)
        if slow and len(words) >= SLOW_MIN_WORDS:
            return [("hesitant", f"{rate:.1f} words/s")]
        return []

    def _pace(self, words: list[str], speech_seconds: float) -> tuple[float, float]:
        """Return this question's words per second and his own median pace before it (0 when unknown)."""
        if len(words) < TEMPO_MIN_WORDS or speech_seconds < TEMPO_MIN_SECONDS:
            return 0.0, 0.0
        rate = len(words) / speech_seconds
        own = median(self._rates) if len(self._rates) >= TEMPO_CALIBRATION else 0.0
        self._rates.append(rate)
        return rate, own


@dataclass
class MoodEngine:
    """Keeps the patient's mood for one interview and turns it into delivery instructions."""

    case: Case
    persona: Persona
    baseline: Mood = field(init=False)
    settle_turns: Mood = field(init=False)  # temperament: calm turns before each feeling settles a step
    mood: Mood = field(init=False)
    history: list[MoodChange] = field(default_factory=list)
    _detector: TextSignals = field(init=False)
    _delivery: DeliverySignals = field(default_factory=DeliverySignals)
    _recent: list[str] = field(default_factory=list)
    _calm_turns: int = 0
    _questions: int = 0
    _greeted: bool = False
    _introduced: bool = False
    _rapport_given: bool = False
    _name_used: bool = False
    _summaries: int = 0
    _seen: Nonverbal | None = None  # the camera's report on the last answer, counted with the next question
    _seen_mattered: bool = False

    def __post_init__(self) -> None:
        h = self.persona.hexaco
        self.baseline = Mood(ANXIETY_BASELINE[h.get("emotionality", "medium")],
                             IRRITATION_BASELINE[h.get("agreeableness", "medium")])
        self.settle_turns = Mood(ANXIETY_SETTLE_TURNS[h.get("emotionality", "medium")],
                                 IRRITATION_SETTLE_TURNS[h.get("agreeableness", "medium")])
        self.mood = self.baseline
        self._detector = TextSignals(self.case)

    @property
    def expression(self) -> tuple[str, str]:
        """Return how this persona shows anxiety and irritation (expression_of)."""
        return expression_of(self.persona)

    @property
    def masks_feelings(self) -> bool:
        """Tell whether this persona keeps the worry inside instead of showing it (the downplayer, the joker)."""
        return self.expression[0] in MASKING_STYLES

    def update(self, question: str, turn: int, unlocked_now: Iterable[Fact] = (),
               last_patient_reply: str = "", speech_seconds: float = 0.0, heard_ms: int = 0) -> MoodChange:
        """Move the mood by what the student just said; each feeling changes by one step at most.
        heard_ms: how much of the patient's last reply played before the student cut in (0: not cut off)."""
        before = self.mood
        signals = self._detector.detect(question, self._recent)
        if ignored := self._detector.ignored_question(question, last_patient_reply):
            signals.append(self._felt("ignored", "text", ignored, "empathy"))
        if topic := self._abrupt_topic(question, last_patient_reply):
            signals.append(self._felt("abrupt_topic", "text", topic, "structure"))
        if heard_ms >= INTERRUPT_MIN_HEARD_MS and (not last_patient_reply or len(last_patient_reply.split()) >= INTERRUPT_MIN_WORDS):
            signals.append(Signal("interrupted", "voice", 0, 1, f"after {heard_ms / 1000:.1f} s", "empathy"))  # angry, not just worried
        for kind, quote in self._delivery.detect(question, speech_seconds):
            signals.append(self._felt(kind, "voice", quote, "verbal expression"))
        signals += self._rapport(question)
        signals += self._body_language()
        opened_by = [f for f in unlocked_now if f.needs_empathy]
        if opened_by:
            signals.append(Signal("opened", "text", 0, 0, opened_by[0].id, "empathy"))

        if signals:
            self._calm_turns = 0
            anxiety = _calmed_at_most(before.anxiety, _step(sum(s.anxiety for s in signals)), self.baseline.anxiety)
            irritation = _calmed_at_most(before.irritation, _step(sum(s.irritation for s in signals)),
                                         self.baseline.irritation)
        else:
            self._calm_turns += 1
            anxiety, irritation = before.anxiety, before.irritation
            if self._calm_turns % self.settle_turns.anxiety == 0:
                anxiety += _step(self.baseline.anxiety - anxiety)
            if self._calm_turns % self.settle_turns.irritation == 0:
                irritation += _step(self.baseline.irritation - irritation)

        self.mood = Mood(_clamp(anxiety), _clamp(irritation), before.opened or bool(opened_by))
        self._recent = [*self._recent, question][-RECENT_QUESTIONS:]
        change = MoodChange(turn, before, self.mood, signals)
        self.history.append(change)
        return change

    def observe(self, seen: Nonverbal) -> bool:
        """Keep what the camera saw during the patient's last answer; it moves the mood with the next question.
        Return whether that answer mattered to the patient (then looking away counts)."""
        mattered = self._answer_mattered()
        if self._seen is None:
            self._seen, self._seen_mattered = seen, mattered
        else:
            self._seen, self._seen_mattered = self._seen.merged(seen), self._seen_mattered or mattered
        return mattered

    def _answer_mattered(self) -> bool:
        """Tell whether the patient's last answer was about something that worries him."""
        last = self.history[-1] if self.history else None
        if last and any(s.kind in EMOTIONAL_SIGNALS for s in last.signals):
            return True
        # a worrier stays one even when a greeting calmed him (first camera test)
        worrier = self.baseline.anxiety >= EMOTIONAL_ANXIETY
        return worrier or self.mood.anxiety >= EMOTIONAL_ANXIETY or self.mood.anxiety > self.baseline.anxiety

    def _body_language(self) -> list[Signal]:
        """Turn the camera's report on the last answer into at most one signal; nothing without a camera."""
        seen, mattered = self._seen, self._seen_mattered
        self._seen = None
        if seen is None or seen.seconds < NONVERBAL_MIN_SECONDS:
            return []
        if seen.turned_away_s >= TURNED_AWAY_SECONDS:
            return [self._felt("turned_away", "video", f"turned away {seen.turned_away_s:.0f} s", NONVERBAL)]
        if not mattered:
            return []
        if seen.looking < LOOKED_AWAY_BELOW:
            return [self._felt("looked_away", "video", f"eye contact {seen.looking:.0%}", NONVERBAL)]
        if seen.nods > 0:
            return [Signal("nodded", "video", -1, 0, f"nodded x{seen.nods}", NONVERBAL)]
        return []

    def _rapport(self, question: str) -> list[Signal]:
        """Find how the student opens the interview and builds rapport: a greeting and introduction,
        the patient's name, a summary. Each counts once (summaries twice), so it can't be farmed."""
        text = normalize(question)
        self._questions += 1
        signals: list[Signal] = []
        if self._questions <= OPENING_QUESTIONS:
            self._greeted |= bool(PhraseSet(GREETINGS).first_match(text))
            self._introduced |= bool(PhraseSet(INTRODUCTIONS).first_match(text))
            if self._questions == 1 and not (self._greeted or self._introduced):
                signals.append(self._felt("no_greeting", "text", question.strip(), "structure"))
            elif self._greeted and self._introduced and not self._rapport_given:
                self._rapport_given = True
                signals.append(Signal("greeted", "text", -1, -1, "greeting and introduction", "structure"))
        if not self._name_used and (name := self._patient_name.first_match(text)):
            self._name_used = True
            signals.append(Signal("name", "text", -1, -1, name, "empathy"))
        if self._summaries < SUMMARIES_COUNTED and (phrase := PhraseSet(SUMMARIES).first_match(text)):
            self._summaries += 1
            signals.append(Signal("summary", "text", -1, -1, phrase, "structure"))
        return signals

    def _abrupt_topic(self, question: str, last_patient_reply: str) -> str:
        """Return the sensitive topic this question jumps to without warning; empty when it is introduced."""
        text = normalize(question)
        topic = next((t for t, phrases in _TOPICS.items() if phrases.first_match(text)), "")
        if not topic:
            return ""
        previous = normalize(self._recent[-1]) if self._recent else ""
        if _SIGNPOSTS.first_match(text) or _SIGNPOSTS.first_match(previous):
            return ""
        if _TOPICS[topic].first_match(previous) or _TOPICS[topic].first_match(normalize(last_patient_reply)):
            return ""  # a follow-up, or the patient brought it up
        return topic

    @property
    def _patient_name(self) -> PhraseSet:
        """Match the patient's first name or title and surname ("Gary", "Mr Holt")."""
        parts = normalize(self.persona.name).split()
        names = [parts[0]] if parts else []
        if len(parts) > 1:
            names += [f"{title} {parts[-1]}" for title in ("mr", "mrs", "ms", "miss", "mister")]
        return PhraseSet(names)

    def _felt(self, kind: str, source: str, quote: str, criterion: str) -> Signal:
        """Build a signal whose effect depends on the patient: the worrier gets more worried
        (unheard, rushed, an unsure doctor), the downplayer gets impatient (his time is being wasted)."""
        frustrated = self.mood.anxiety >= FRUSTRATED_AT
        anxiety, irritation = (0, 1) if self.masks_feelings or frustrated else (1, 0)
        return Signal(kind, source, anxiety, irritation, quote, criterion)

    def delivery_line(self) -> str:
        """Describe how the patient sounds right now, for the instructions or a private note."""
        anxiety_style, irritation_style = self.expression
        anxiety = ANXIETY_STYLES[anxiety_style][self.mood.anxiety]
        if self.mood.anxiety == 0 and self.mood.irritation > 0:
            anxiety = ""  # "you feel calm" would contradict the irritation
        lines = [anxiety, IRRITATION_STYLES[irritation_style][self.mood.irritation]]
        if self.mood.opened:
            lines.append(OPENED)
        return " ".join(line for line in lines if line) + " " + DELIVERY_RULE

    def snapshot(self) -> dict[str, Any]:
        """Return the current mood and what last moved it, for the optional mood view in the app."""
        last = next((c for c in reversed(self.history) if c.signals or c.changed), None)
        return {
            "anxiety": self.mood.anxiety,
            "irritation": self.mood.irritation,
            "opened": self.mood.opened,
            "max": LEVEL_MAX,
            "baseline": {"anxiety": self.baseline.anxiety, "irritation": self.baseline.irritation},
            "turn": last.turn if last else 0,
            "signals": [{"kind": s.kind, "quote": s.quote} for s in last.signals] if last else [],
            "expression": [EXPRESSION_LABELS[style] for style in self.expression],
            # for the patient's face: the joker keeps smiling, the downplayer hides the worry
            "styles": {"anxiety": self.expression[0], "irritation": self.expression[1]},
        }

    def voice_line(self, mood: Mood | None = None) -> str:
        """Describe how the patient sounds right now (or in `mood`), for the speech model's instructions (turn pipeline)."""
        mood = mood or self.mood
        anxiety_style, irritation_style = self.expression
        anxiety = VOICE_ANXIETY[anxiety_style][mood.anxiety]
        if mood.anxiety == 0 and mood.irritation > 0:
            anxiety = ""  # "relaxed" would contradict the irritation
        lines = [anxiety, VOICE_IRRITATION[irritation_style][mood.irritation]]
        if mood.opened:
            lines.append(VOICE_OPENED)
        return "Right now you sound: " + " ".join(line for line in lines if line) + f" {VOICE_SENTENCE} {VOICE_RULE}"

    def confusing_term(self) -> str:
        """Return the medical term the doctor just used that a layperson wouldn't know, else an empty string."""
        last = self.history[-1] if self.history else None
        for s in last.signals if last else []:
            if s.kind == "jargon" and not s.quote.startswith(UNDERSTOOD_TERMS):
                return s.quote
        return ""

    def confusion_line(self) -> str:
        """Tell the patient to react to a term they don't understand; empty when the last question had none."""
        term = self.confusing_term()
        if not term:
            return ""
        return (f'The doctor just used a medical word you do not understand: "{term}". Do not answer that part. '
                'Act confused and ask, in a few plain words, what it means (e.g. "Sorry, what does that mean?"). '
                "Answer only once the doctor says it in everyday words.")

    def mood_section(self) -> str:
        """Return the instructions section for the current mood (turn pipeline, instructions delivery)."""
        return "\n".join(["# How you feel right now", self.delivery_line(), self.confusion_line()]).rstrip()

    def mood_note(self) -> str:
        """Return the private note sent when the mood changes during a live call."""
        note = f"(Private note, not said by the doctor; never read it out.) How you feel now: {self.delivery_line()}"
        return f"{note} {self.confusion_line()}".rstrip()


def _hesitation(words: list[str]) -> str:
    """Describe fillers or a stutter in the question ("um x2", "the the"); empty when he sounds sure."""
    fillers = [w for w in words if w in FILLERS]
    if len(fillers) >= FILLERS_TO_COUNT:
        return f"{fillers[0]} x{len(fillers)}"
    for a, b in zip(words, words[1:]):
        if a == b and a not in FILLERS and a not in REPEATS_ALLOWED:
            return f"{a} {a}"
    return ""


def _asks_to_repeat(patient_question: str) -> bool:
    """Tell whether the patient only asks what the student meant ("You've had what, doctor?", "Sorry, what?")."""
    words = normalize(patient_question).split()
    if words and words[-1] in ("doctor", "sorry"):
        words = words[:-1]
    return bool(words and words[-1] == "what") or bool(_CLARIFICATIONS.first_match(normalize(patient_question)))


def _shares_content_word(patient_question: str, student_words: list[str]) -> bool:
    """Tell whether the student picks up a content word of the patient's question ("serious" in "seriously")."""
    for word in patient_question.split():
        if len(word) < 4 or word in COMMON_WORDS:
            continue
        stem = word[:5]
        if any(w.startswith(stem) for w in student_words):
            return True
    return False


def _step(delta: int) -> int:
    return max(-1, min(1, delta))


def _calmed_at_most(level: int, step: int, baseline: int) -> int:
    """Apply a step, but let calming go at most CALM_FLOOR_BELOW_BASELINE below the baseline."""
    if step >= 0:
        return level + step
    return max(level + step, min(level, baseline - CALM_FLOOR_BELOW_BASELINE))


def _clamp(level: int) -> int:
    return max(0, min(LEVEL_MAX, level))
