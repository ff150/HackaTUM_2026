"""Paraphrase converter ("simile converter"): ordered, meaning-preserving rewrites applied to lower-cased text.

Both the student's question and every bank phrasing go through the same rules, so different wordings of the
same question collapse to the same canonical string. That helps the cross-encoder (identical strings score high),
BM25 and the slot extraction alike.

Rules for adding rules: a rewrite must keep the clinical meaning. Never touch negation, laterality, who the
question is about (you vs a relative), time (current/past/onset/duration) or drug/condition names.
A rule that drops detail (e.g. "without trying") must say so in its comment.
"""
import re

_PREFIX = (r"um+|uh+|er+|erm|hmm|well|so|okay|ok|alright|right then|right,|and|also|now|then|please|sorry to ask(?: but)?|"
           r"sorry|excuse me|i need to ask|i just need to ask|i have to ask|just to check|just checking|"
           r"i was wondering(?: if)?|can you tell me|could you tell me|would you mind telling me")

# (pattern, replacement), applied in order
RULES: list[tuple[str, str]] = [
    # --- spoken filler and politeness at the start / time padding at the end -------------------------------------
    (rf"^(?:(?:{_PREFIX})(?:,\s*|\s+))+", ""),
    (r"\s+(?:at the moment|at present|currently|these days|nowadays)(?=[?.!,]|$)", ""),
    (r"^when (?:the|your) (.+?) (?:started|began)\b", r"when did the \1 start"),
    # --- question frames: many ways to ask "do you have X" ------------------------------------------------------
    (r"^(?:have you got|are you having|have you been having|are you experiencing|have you been experiencing|"
     r"do you experience|do you suffer from|are you suffering from|have you noticed) ", "do you have "),
    (r"^(?:are you|are you feeling|have you been feeling|have you been|do you get|do you feel) (tired|exhausted|dizzy|lightheaded|nauseous|feverish|weak)\b", r"do you feel \1"),
    (r"\bany (?=[a-z])", ""),  # "any" never changes what is asked, and the bank uses it inconsistently
    (r"\b(?:do|did) you react (?:badly )?to\b", "are you allergic to"),
    # swollen ankles: "are your ankles swollen" / "do your feet swell up"
    (r"^(?:are|do) your (ankles|legs|feet)(?: or (?:ankles|legs|feet))? (?:swollen|swell(?: up)?)", r"do you have swollen \1"),
    # breathlessness at rest / on exertion
    (r"^(?:do you get|do you feel|do you become|are you|have you been) (?:breathless|out of breath|short of breath|winded)", "are you short of breath"),
    (r"\b(?:when|while|even when) you(?:'re| are) (?:resting|sitting (?:still|down)|at rest|lying still)", "at rest"),
    (r"^is (?:the|your) ([a-z ]+?) worse when you (walk|climb|go up|run|exercise)", r"does the \1 come on when you \2"),
    (r"\bwalk(?:ing)? (?:uphill|up a hill|up hills)\b", "walk upstairs"),
    # --- vocabulary: same thing, different words -------------------------------------------------------------------
    (r"\bwhat (?:did|do) you do for a living\b", "what do you do for work"),
    (r"\bwhat(?:'s| is| was) your (?:job|occupation|profession|line of work|career)\b", "what do you do for work"),
    (r"\bhave you (?:been (?:on holiday|on vacation|abroad|away|overseas|on a trip)|gone abroad)\b", "have you travelled"),
    (r"\bhave you traveled\b", "have you travelled"),
    (r"\b(?:in contact with|around|near|exposed to) anyone (?:who is|who's|who has been|that is) (?:ill|unwell|poorly|sick)\b",
     "around anyone who is sick"),
    (r"\bhas anyone (?:you know|close to you|in your household) been (?:ill|sick|poorly|unwell)\b", "has anyone around you been unwell"),
    (r"\b(?:stayed|stay|spent (?:a )?nights?) in (?:the )?hospital(?: overnight)?\b", "been admitted to hospital"),
    (r"\b(?:an? )?(?:reliever|rescue|blue) inhaler\b", "an inhaler"),
    (r"\b(?:emphysema|chronic bronchitis|chronic obstructive pulmonary disease)\b", "copd"),
    (r"\bheart (?:problems?|conditions?|trouble)\b", "heart disease"),
    (r"\blung (?:problems?|conditions?|trouble)\b", "lung disease"),
    (r"\blost weight\b", "lost weight"),
    # drops detail: "without trying" / "unintentionally" is treated as plain weight loss (the bank answer covers both)
    (r"\b(lost weight)(?: without (?:trying|meaning to)| unintentionally| for no (?:good )?reason)", r"\1"),
]
COMPILED = [(re.compile(p), r) for p, r in RULES]


def rewrite(text: str) -> str:
    out = text
    for pat, repl in COMPILED:
        out = pat.sub(repl, out)
    out = " ".join(out.split()).rstrip("?.! ")
    return out + "?" if out else text  # every question ends in exactly one "?" (STT output has none); never empty
