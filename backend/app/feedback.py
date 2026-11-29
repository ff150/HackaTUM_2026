"""Feedback after the interview, from the session log. Rules only: deterministic, free, and
the same for live sessions and bot runs. The optional LLM coach (feedback_llm.py) is shown
next to it and never changes these scores.

Score out of 100 (spec: docs/feedback.md):
- history 40: facts the student asked for; red flags weigh double; facts the persona
  volunteers don't count (the student didn't have to ask)
- diagnosis 40: ranked top 3; 1st = full, 2nd = 2/3, 3rd = 1/3; a close answer = half
- communication 20: open questions 6, one question at a time 4, lay language 4,
  empathy 3, summary / closing 3

Facts found come from the controller log (which question unlocked which fact). Sessions
without one (prompt mode) replay the controller's rules over the student's questions.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .metrics import session_stats
from .cases import Case, Fact, Persona
from .controller import Disclosure, PhraseSet, is_noise, normalize
from .prompt import full_answer, initially_unlocked

HISTORY_POINTS = 40
DIAGNOSIS_POINTS = 40
COMMUNICATION_POINTS = 20
RANK_WEIGHTS = (1.0, 2 / 3, 1 / 3)
CLOSE_CREDIT = 0.5
MAX_GUESSES = 3
MAX_GUESS_CHARS = 200

CATEGORY_LABELS = {
    "presenting_complaint": "Presenting complaint",
    "history_present_illness": "History of the presenting complaint",
    "past_history": "Past medical history",
    "medication": "Medication",
    "allergies": "Allergies",
    "family_history": "Family history",
    "social_history": "Social history",
    "systems_review": "Systems review",
    "ideas_concerns_expectations": "Ideas, concerns and expectations",
}

UNLOCK_KINDS = ("controller", "controller_bypassed", "controller_late_transcript", "controller_bank")

# --- communication rules ------------------------------------------------------------------

_LEAD_FILLER = re.compile(
    r"^(?:ok(?:ay)?|right|so|and|but|um+|uh+|er+m?|well|alright|all right|great|good|thanks|thank you|i see|mm+|hm+|now"
    r"|hi|hello|hey|good morning|good afternoon|good evening)\b[\s,.]*"
)
_HOW_FOCUSED = r"how\s+(?:long|many|much|often|old|far|frequently|bad|severe)\b"
_OPEN = re.compile(
    rf"^(?:(?!{_HOW_FOCUSED})how|what|why|tell me|tell us|describe|explain|talk me through|walk me through|can you tell"
    r"|could you tell|can you describe|could you describe|would you tell|would you describe|in what way)\b"
)
_CLOSED = re.compile(
    r"^(?:do|does|did|is|are|was|were|have|has|had|can|could|will|would|should|any|anything|you have|you are"
    r"|you're|you've|are there|is there)\b"
)
_FOCUSED = re.compile(rf"^(?:where|when|which|who|whose|{_HOW_FOCUSED})")
_SENTENCE_SPLIT = re.compile(r"(?<=[.?!])\s+")

OPEN_SHARE_TARGET = 0.4  # 40% open questions (of open + closed) earns the full 6 points
ASK_MORE_BELOW = 8  # fewer questions than this adds an "ask more" tip (doesn't change points)

# Words patients usually don't use. A short starter list; the CHV list can replace it later.
JARGON = [
    "angina", "myocardial", "infarct*", "dyspn*", "orthopn*", "palpitation*", "syncope", "radiat*", "exertional",
    "hypertension", "hypertensive", "hyperlipid*", "ischaem*", "ischem*", "oedema", "edema", "paroxysmal",
    "nocturnal", "haemoptysis", "hemoptysis", "emesis", "diaphores*", "tachycard*", "bradycard*", "claudication",
    "pleuritic", "thrombo*", "embol*", "dysphagia", "odynophagia", "regurgitat*", "dyspepsia", "analges*",
    "nsaid*", "antihypertensive*", "anticoagula*", "pack years", "aetiolog*", "etiolog*", "comorbid*",
    "symptomatic", "asymptomatic", "acute", "chronic", "bilateral", "unilateral", "gerd", "gord",
]

SUMMARY_PHRASES = [
    "summar*", "recap", "sum up", "let me make sure", "make sure i", "if i understood", "if i understand",
    "just to check", "go over what", "so far you", "so you've told me", "you've told me", "you have told me",
    "anything else", "any questions", "anything you'd like to ask", "anything you would like to ask",
    "anything you want to ask", "is there anything", "anything we haven't",
]


def read_records(path: Path) -> list[dict[str, Any]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def clean_guesses(raw: Any) -> list[str]:
    """Up to 3 non-empty guesses, in the student's order (empty boxes are skipped)."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [g.strip()[:MAX_GUESS_CHARS] for g in raw if isinstance(g, str) and g.strip()][:MAX_GUESSES]


# --- the conversation ----------------------------------------------------------------------


def _server_exchanges(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The server's copy of the conversation (utterance records), paired: question(s) -> reply.
    Noise ("okay", "thank you", empty) is left out, as the patient didn't answer it."""
    out: list[dict[str, Any]] = []
    items: list[str] = []
    texts: list[str] = []
    for r in sorted((r for r in records if r.get("kind") == "utterance"), key=lambda r: r.get("ts", 0)):
        if r.get("who") == "student":
            if r.get("noise") or not (r.get("text") or "").strip():
                continue
            items.append(str(r.get("item_id") or ""))
            texts.append(r["text"].strip())
        elif r.get("who") == "patient":
            out.append({"turn": None, "student": " ".join(texts), "patient": (r.get("text") or "").strip(),
                        "status": "completed", "student_items": [i for i in items if i], "ts": r.get("ts", 0)})
            items, texts = [], []
    if texts:
        out.append({"turn": None, "student": " ".join(texts), "patient": "", "status": "unanswered",
                    "student_items": [i for i in items if i], "ts": float("inf")})
    return out


def transcript_turns(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The browser's turn records in order, one per reply (duplicates dropped), plus any exchange
    only the server saw (a tab closed before the browser could log its last turns)."""
    seen: set[tuple[Any, Any]] = set()
    turns = []
    for r in sorted((r for r in records if r.get("kind") == "turn"), key=lambda r: r.get("ts", 0)):
        key = (r.get("turn"), r.get("response_id"))
        if key in seen:
            continue
        seen.add(key)
        turns.append({
            "turn": r.get("turn"),
            "student": (r.get("student_text") or "").strip(),
            "patient": (r.get("patient_text") or "").strip(),
            "status": r.get("status") or "",
            "student_items": [i for i in (r.get("student_items") or []) if isinstance(i, str)],
            "ts": r.get("ts", 0),
        })
    covered = {i for t in turns for i in t["student_items"]}
    replies = {t["patient"] for t in turns if t["patient"]}
    for ex in _server_exchanges(records):
        if covered & set(ex["student_items"]) or (not ex["student_items"] and ex["patient"] in replies):
            continue
        ex["source"] = "server"
        turns.append(ex)
    turns.sort(key=lambda t: t["ts"])
    for t in turns:
        del t["ts"]
    return turns


def _found_from_log(records: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    """fact -> how it was found, and student item id -> facts unlocked by that question."""
    found: dict[str, dict[str, Any]] = {}
    by_item: dict[str, list[str]] = {}
    for r in sorted((r for r in records if r.get("kind") in UNLOCK_KINDS), key=lambda r: r.get("ts", 0)):
        for u in r.get("unlocked_now") or []:
            fid = u.get("fact") if isinstance(u, dict) else None
            if not fid or fid in found:
                continue
            found[fid] = {"via": u.get("via", ""), "question": r.get("question", "")}
            for item in r.get("item_ids") or []:
                by_item.setdefault(item, []).append(fid)
    return found, by_item


def _found_by_replay(case: Case, persona: Persona, turns: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[int, list[str]]]:
    """No controller log (prompt mode): run the controller's rules over the questions."""
    d = Disclosure(case, persona)
    found: dict[str, dict[str, Any]] = {}
    by_index: dict[int, list[str]] = {}
    previous, last_reply, n = "", "", 0
    for i, t in enumerate(turns):
        q = t["student"]
        if q and not is_noise(q):
            n += 1
            decision = d.process(q, n, previous, last_reply)
            for u in decision.unlocked_now:
                if u.fact not in found and u.via != "start":
                    found[u.fact] = {"via": u.via, "question": q}
                    by_index.setdefault(i, []).append(u.fact)
            previous = q
        last_reply = t["patient"] or last_reply
    return found, by_index


# --- diagnosis -----------------------------------------------------------------------------


def judge_guess(case: Case, guess: str) -> tuple[str, str]:
    """('correct' | 'close' | 'wrong', the phrase that matched)."""
    q = normalize(guess)
    if not q.strip():
        return "wrong", ""
    exact = normalize(case.diagnosis).strip()
    accepted = PhraseSet(case.diagnosis_accepts).first_match(q) or (case.diagnosis if exact and f" {exact} " in q else None)
    qualified = PhraseSet(case.diagnosis_not).first_match(q)
    if accepted and not qualified:
        return "correct", accepted
    close = PhraseSet(case.diagnosis_close).first_match(q)
    if close:
        return "close", close
    if accepted:  # accepted, but with a word that changes the meaning ("unstable angina")
        return "close", f"{accepted} + {qualified}"
    return "wrong", ""


def score_diagnosis(case: Case, guesses: list[str]) -> dict[str, Any]:
    items, best = [], 0.0
    for i, g in enumerate(guesses[:MAX_GUESSES]):
        verdict, matched = judge_guess(case, g)
        credit = {"correct": 1.0, "close": CLOSE_CREDIT}.get(verdict, 0.0) * RANK_WEIGHTS[i]
        best = max(best, credit)
        items.append({"rank": i + 1, "guess": g, "verdict": verdict, "matched": matched, "points": round(DIAGNOSIS_POINTS * credit)})
    return {"points": round(DIAGNOSIS_POINTS * best), "max": DIAGNOSIS_POINTS, "correct": case.diagnosis, "guesses": items}


# --- communication -------------------------------------------------------------------------


def _strip_fillers(sentence: str) -> str:
    s = sentence.lower().strip().strip("\"'“”")
    for _ in range(4):
        new = _LEAD_FILLER.sub("", s, count=1).lstrip()
        if new == s:
            break
        s = new
    return s


def classify_question(sentence: str) -> str | None:
    """'open' | 'closed' | 'focused' for a question, None for a statement.

    Tries the whole sentence, then what follows each comma, so a greeting or name in
    front ("Hi Gary, what brings you in?") doesn't hide the question word.
    """
    parts = sentence.split(",")
    for i in range(len(parts)):
        s = _strip_fillers(",".join(parts[i:]))
        if not s:
            continue
        if _OPEN.match(s):
            return "open"
        if _CLOSED.match(s):
            return "closed"
        if _FOCUSED.match(s):
            return "focused"
    return "closed" if sentence.rstrip().endswith("?") else None


def _questions_in(text: str) -> list[tuple[str, str]]:
    """Question sentences in one student turn. If the transcriber punctuated the turn (any
    '?'), only sentences ending in '?' count, so "What I'll do now is…" is not a question."""
    punctuated = "?" in text
    out = []
    for sentence in _SENTENCE_SPLIT.split(text.strip()):
        if punctuated and not sentence.rstrip().endswith("?"):
            continue
        kind = classify_question(sentence)
        if kind:
            out.append((kind, sentence.strip()))
    return out


def _first_quote(texts: list[str], phrases: PhraseSet) -> tuple[str, str] | None:
    for t in texts:
        m = phrases.first_match(normalize(t))
        if m:
            return m, t
    return None


def score_communication(case: Case, student_texts: list[str], patient_texts: list[str]) -> dict[str, Any]:
    texts = [t for t in student_texts if t and not is_noise(t)]
    per_turn = [_questions_in(t) for t in texts]
    kinds = [k for qs in per_turn for k, _ in qs]
    n_open, n_closed, n_focused = kinds.count("open"), kinds.count("closed"), kinds.count("focused")
    oc = n_open + n_closed
    open_share = n_open / oc if oc else 0.0
    open_pts = round(6 * min(1.0, open_share / OPEN_SHARE_TARGET)) if oc else 0

    asking = [qs for qs in per_turn if qs]
    chained = [t for t, qs in zip(texts, per_turn) if len(qs) >= 2]
    chained_ratio = len(chained) / len(asking) if asking else 0.0
    chain_pts = round(4 * max(0.0, 1 - 2 * chained_ratio)) if asking else 0

    jargon: list[dict[str, str]] = []
    for term in JARGON:
        hit = _first_quote(texts, PhraseSet([term]))
        if hit:
            jargon.append({"term": term.rstrip("*"), "quote": hit[1]})
    jargon_pts = max(0, 4 - len(jargon)) if texts else 0

    empathy = _first_quote(texts, PhraseSet(case.empathy_phrases))
    empathy_pts = 3 if empathy else 0
    summary = _first_quote(texts, PhraseSet(SUMMARY_PHRASES))
    summary_pts = 3 if summary else 0

    student_words = sum(len(t.split()) for t in texts)
    patient_words = sum(len(t.split()) for t in patient_texts if t)
    items = [
        {"id": "open_questions", "label": "Open questions", "points": open_pts, "max": 6,
         "detail": f"{n_open} open, {n_closed} closed, {n_focused} focused ({round(open_share * 100)}% open; aim for {round(OPEN_SHARE_TARGET * 100)}%+)",
         "examples": [q for qs in per_turn for k, q in qs if k == "open"][:2],
         "needs_work": oc == 0 or open_share < OPEN_SHARE_TARGET},
        {"id": "one_at_a_time", "label": "One question at a time", "points": chain_pts, "max": 4,
         "detail": f"{len(chained)} of {len(asking)} turns asked two or more questions at once",
         "examples": chained[:2], "needs_work": bool(chained)},
        {"id": "lay_language", "label": "Lay language", "points": jargon_pts, "max": 4,
         "detail": "no medical terms" if not jargon else "medical terms used: " + ", ".join(j["term"] for j in jargon),
         "examples": [j["quote"] for j in jargon[:2]], "needs_work": bool(jargon)},
        {"id": "empathy", "label": "Empathy", "points": empathy_pts, "max": 3,
         "detail": "showed understanding" if empathy else "no empathic remark found",
         "examples": [empathy[1]] if empathy else [], "needs_work": not empathy},
        {"id": "summary", "label": "Summary and closing", "points": summary_pts, "max": 3,
         "detail": "summarised or invited questions" if summary else "no summary or 'anything else?' at the end",
         "examples": [summary[1]] if summary else [], "needs_work": not summary},
    ]
    return {
        "points": min(COMMUNICATION_POINTS, sum(i["points"] for i in items)),
        "max": COMMUNICATION_POINTS,
        "items": items,
        "stats": {
            "questions": len(kinds),
            "open": n_open,
            "closed": n_closed,
            "focused": n_focused,
            "student_talk_share": round(student_words / (student_words + patient_words), 2) if student_words + patient_words else None,
        },
    }


# --- the report ----------------------------------------------------------------------------


def _weight(f: Fact) -> int:
    return 2 if f.red_flag else 1


def _strengths(facts: list[dict[str, Any]], dx: dict[str, Any], comm: dict[str, Any], categories: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    red = [f for f in facts if f["red_flag"] and not f["volunteered"]]
    if red and all(f["found"] for f in red):
        out.append("You found every red flag.")
    first = dx["guesses"][0] if dx["guesses"] else None
    if first and first["verdict"] == "correct":
        out.append("Your first diagnosis was right.")
    elif any(g["verdict"] == "correct" for g in dx["guesses"]):
        out.append("The right diagnosis was in your differential.")
    full = [c["label"] for c in categories if c["total"] and c["found"] == c["total"]]
    if full:
        out.append("Complete on: " + ", ".join(full[:3]) + ".")
    by_id = {i["id"]: i for i in comm["items"]}
    if by_id["empathy"]["points"]:
        out.append("You showed empathy.")
    if by_id["open_questions"]["points"] >= 5:
        out.append("Good use of open questions.")
    if by_id["summary"]["points"]:
        out.append("You summarised or invited questions at the end.")
    if comm["stats"]["questions"] and by_id["lay_language"]["points"] == 4:
        out.append("You kept to everyday language.")
    return out[:3] or ["You completed the interview. Every attempt makes the next one easier."]


def _improvements(facts: list[dict[str, Any]], comm: dict[str, Any]) -> list[dict[str, str]]:
    missed = [f for f in facts if not f["found"] and not f["volunteered"]]
    missed.sort(key=lambda f: (not f["red_flag"],))  # red flags first, case order otherwise
    out = [
        {"text": ("Red flag missed: " if f["red_flag"] else "Missed: ") + f["label"], "question": f["good_question"]}
        for f in missed[:4]
    ]
    asked = comm["stats"]["questions"]
    if asked < ASK_MORE_BELOW:
        out.append({"text": f"Ask more: you asked {asked} question{'s' if asked != 1 else ''}. A full history usually takes 15 or more.", "question": ""})
    for item in comm["items"]:
        if item.get("needs_work"):
            tip = {
                "open_questions": "Start topics with open questions: 'Tell me more about…', 'What is it like?'",
                "one_at_a_time": "Ask one question at a time, then wait for the answer.",
                "lay_language": "Swap medical terms for everyday words ('short of breath', not 'dyspnoea').",
                "empathy": "Acknowledge feelings: 'That sounds worrying.'",
                "summary": "Close with a short summary and 'Is there anything else?'",
            }[item["id"]]
            out.append({"text": tip, "question": ""})
    return out[:8]


def mood_timeline(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Show how the patient felt during the interview (mood.py) and what the student did to move it.
    Not part of the score: in the exam he only heard it, here he sees why."""
    logged = sorted((r for r in records if r.get("kind") in UNLOCK_KINDS and r.get("mood")),
                    key=lambda r: r.get("ts", 0))
    if not logged:
        return {"available": False}
    changes = []
    by_criterion: dict[str, dict[str, int]] = {}
    for r in logged:
        m = r["mood"]
        if not m["signals"] and m["before"] == m["after"]:
            continue
        for sig in m["signals"]:
            effect = sig["anxiety"] + sig["irritation"]
            if effect:
                counts = by_criterion.setdefault(sig["criterion"], {"calming": 0, "upsetting": 0})
                counts["calming" if effect < 0 else "upsetting"] += 1
        changes.append({
            "turn": m["turn"],
            "question": r.get("question", ""),
            "before": m["before"],
            "after": m["after"],
            "signals": [{"kind": s["kind"], "quote": s["quote"], "criterion": s["criterion"]} for s in m["signals"]],
        })
    afters = [r["mood"]["after"] for r in logged]
    return {
        "available": True,
        "start": logged[0]["mood"]["before"],
        "end": afters[-1],
        "peak": {"anxiety": max(a["anxiety"] for a in afters), "irritation": max(a["irritation"] for a in afters)},
        "opened": any(a["opened"] for a in afters),
        "changes": changes,
        "by_criterion": by_criterion,
    }


LOW_EYE_CONTACT = 0.4  # mood.LOOKED_AWAY_BELOW: an answer the student mostly didn't look at
LOW_EYE_CONTACT_SHOWN = 5


def nonverbal_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum up the optional camera's reports (gaze and head movement while the patient spoke). Not scored."""
    seen = [r for r in records if r.get("kind") == "nonverbal" and r.get("seconds", 0) > 0]
    if not seen:
        return {"available": False}
    total = sum(r["seconds"] for r in seen)
    questions = {r.get("turn"): r.get("question", "") for r in records if r.get("kind") in UNLOCK_KINDS}
    low = [r for r in seen if r["looking"] < LOW_EYE_CONTACT]
    low.sort(key=lambda r: (not r.get("mattered"), r["looking"]))  # the answers that mattered first
    return {
        "available": True,
        "answers": len(seen),
        "seconds": round(total, 1),
        "eye_contact": round(sum(r["looking"] * r["seconds"] for r in seen) / total, 2),
        "leaning": round(sum(r["leaning"] * r["seconds"] for r in seen) / total, 2),
        "nods": sum(r["nods"] for r in seen),
        "turned_away_s": round(sum(r["turned_away_s"] for r in seen), 1),
        "low_eye_contact": [
            {"turn": r.get("turn", 0), "question": questions.get(r.get("turn"), ""), "eye_contact": round(r["looking"], 2),
             "mattered": bool(r.get("mattered"))}
            for r in low[:LOW_EYE_CONTACT_SHOWN]
        ],
    }


def build_feedback(case: Case, persona: Persona, records: list[dict[str, Any]], guesses: list[str]) -> dict[str, Any]:
    start = next((r for r in records if r.get("kind") == "session_started"), {})
    turns = transcript_turns(records)
    has_controller_log = any(r.get("kind") in UNLOCK_KINDS for r in records)
    if has_controller_log:
        found, by_item = _found_from_log(records)
        for t in turns:
            t["unlocked"] = [fid for item in t["student_items"] for fid in by_item.get(item, [])]
        source = "controller_log"
    else:
        found, by_index = _found_by_replay(case, persona, turns)
        for i, t in enumerate(turns):
            t["unlocked"] = by_index.get(i, [])
        source = "replayed"

    volunteered = set(initially_unlocked(case, persona))
    facts = []
    for f in case.facts:
        how = found.get(f.id)
        facts.append({
            "id": f.id,
            "label": f.topic_label,
            "category": f.category,
            "category_label": CATEGORY_LABELS[f.category],
            "truth": f.truth,
            "answer": full_answer(f, persona),
            "vague": f.vague,
            "found": bool(how) or f.id in volunteered,
            "volunteered": f.id in volunteered,
            "red_flag": f.red_flag,
            "via": how["via"] if how else "",
            "question": how["question"] if how else "",
            "good_question": f.good_question,
        })

    scored = [f for f in case.facts if f.id not in volunteered]
    total_w = sum(_weight(f) for f in scored)
    found_w = sum(_weight(f) for f in scored if f.id in found)
    history = {
        "points": round(HISTORY_POINTS * found_w / total_w) if total_w else HISTORY_POINTS,
        "max": HISTORY_POINTS,
        "found": sum(1 for f in scored if f.id in found),
        "total": len(scored),
        "red_flags_found": sum(1 for f in scored if f.red_flag and f.id in found),
        "red_flags_total": sum(1 for f in scored if f.red_flag),
    }

    categories = []
    for cat, label in CATEGORY_LABELS.items():
        in_cat = [f for f in scored if f.category == cat]
        if in_cat:
            categories.append({"id": cat, "label": label, "found": sum(1 for f in in_cat if f.id in found), "total": len(in_cat)})

    dx = score_diagnosis(case, guesses)
    comm = score_communication(case, [t["student"] for t in turns], [t["patient"] for t in turns])
    total = history["points"] + dx["points"] + comm["points"]

    return {
        "session_id": start.get("session_id", ""),
        "case": {"id": case.id, "title": case.title},
        "persona": {"id": persona.id, "name": persona.name},
        "mode": start.get("mode", ""),
        "facts_source": source,
        "score": {
            "total": total,
            "max": HISTORY_POINTS + DIAGNOSIS_POINTS + COMMUNICATION_POINTS,
            "history": history["points"],
            "diagnosis": dx["points"],
            "communication": comm["points"],
        },
        "history": history,
        "categories": categories,
        "diagnosis": dx,
        "communication": comm,
        "facts": facts,
        "negatives": list(case.negatives),
        "strengths": _strengths(facts, dx, comm, categories),
        "improve": _improvements(facts, comm),
        "transcript": [
            {"turn": t["turn"], "student": t["student"], "patient": t["patient"], "status": t["status"], "unlocked": t["unlocked"]}
            for t in turns
        ],
        # how long, how fast, how much (metrics.py): shown under the score
        "stats": session_stats(records),
        # how the patient felt and why (mood.py); not scored
        "mood": mood_timeline(records),
        # body language from the optional camera; not scored
        "nonverbal": nonverbal_summary(records),
    }
