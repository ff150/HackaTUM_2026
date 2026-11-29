import json

import httpx
from fastapi.testclient import TestClient

from app.cases import load_case
from app.config import REPO_DIR
from app.feedback import build_feedback, classify_question, judge_guess, score_communication, score_diagnosis
from app.logs import SessionLog
from app.main import create_app

from .conftest import with_

SID = "ab" * 16


def write_session(log_dir, records, sid=SID, mode="controller", persona="downplayer"):
    log = SessionLog(log_dir, sid)
    log.write("session_started", case="chest_pain_driver", persona=persona, mode=mode)
    for kind, fields in records:
        log.write(kind, **fields)
    return log


def turn(n, student, patient, items=None):
    return ("turn", {"source": "browser", "turn": n, "response_id": f"resp_{n}", "status": "completed",
                     "student_items": items or [f"u{n}"], "student_text": student, "patient_text": patient})


def controller(n, question, unlocks, items=None):
    return ("controller", {"turn": n, "item_ids": items or [f"u{n}"], "question": question,
                           "unlocked_now": [{"fact": f, "via": "test"} for f in unlocks]})


# --- diagnosis -------------------------------------------------------------------------------


def test_judge_guess_case1(case):
    assert judge_guess(case, "Stable angina")[0] == "correct"
    assert judge_guess(case, "angina")[0] == "correct"
    assert judge_guess(case, "Angina pectoris (stable)")[0] == "correct"
    assert judge_guess(case, "unstable angina")[0] == "close"
    assert judge_guess(case, "heart attack")[0] == "close"
    assert judge_guess(case, "coronary artery disease")[0] == "close"
    assert judge_guess(case, "GERD")[0] == "wrong"
    assert judge_guess(case, "")[0] == "wrong"


def test_other_cases_accept_their_names():
    pe = load_case(REPO_DIR / "cases", "breathless_after_flight")
    assert judge_guess(pe, "PE")[0] == "correct"
    assert judge_guess(pe, "pulmonary embolism")[0] == "correct"
    assert judge_guess(pe, "DVT")[0] == "close"
    gerd = load_case(REPO_DIR / "cases", "burning_chest_after_meals")
    assert judge_guess(gerd, "GORD")[0] == "correct"
    assert judge_guess(gerd, "gastro-oesophageal reflux disease")[0] == "correct"
    assert judge_guess(gerd, "gastritis")[0] == "close"
    assert judge_guess(gerd, "angina")[0] == "wrong"


def test_ranked_diagnosis_points(case):
    assert score_diagnosis(case, ["angina"])["points"] == 40
    assert score_diagnosis(case, ["GERD", "angina"])["points"] == 27  # 2nd place = 2/3
    assert score_diagnosis(case, ["GERD", "muscle strain", "angina"])["points"] == 13  # 3rd = 1/3
    assert score_diagnosis(case, ["heart attack"])["points"] == 20  # close = half
    assert score_diagnosis(case, ["heart attack", "angina"])["points"] == 27  # the best placement counts
    assert score_diagnosis(case, [])["points"] == 0


# --- communication -----------------------------------------------------------------------------


def test_classify_question():
    assert classify_question("What brings you in today?") == "open"
    assert classify_question("Hi Gary, what brings you in today?") == "open"
    assert classify_question("Okay, and how are you feeling about it?") == "open"
    assert classify_question("Tell me more about the pain.") == "open"
    assert classify_question("Do you smoke?") == "closed"
    assert classify_question("How many a day?") == "focused"
    assert classify_question("When did it start?") == "focused"
    assert classify_question("I'm sorry to hear that.") is None


def test_communication_rules(case):
    student = [
        "Hello, I'm a medical student. What brings you in today?",
        "Do you smoke? How many a day?",
        "That sounds worrying.",
        "Do you have dyspnoea?",
        "Is there anything else you'd like to ask?",
        "Okay.",  # noise, ignored
    ]
    comm = score_communication(case, student, ["Patient words here."] * len(student))
    items = {i["id"]: i for i in comm["items"]}
    assert comm["stats"]["open"] == 1 and comm["stats"]["closed"] == 3 and comm["stats"]["focused"] == 1
    assert items["open_questions"]["points"] == 4  # 25% open of a 40% target
    assert items["one_at_a_time"]["points"] == 2  # 1 of 4 asking turns chained
    assert items["lay_language"]["points"] == 3 and "dyspn" in items["lay_language"]["detail"]
    assert items["empathy"]["points"] == 3
    assert items["summary"]["points"] == 3
    assert comm["points"] == 15


def test_no_questions_scores_zero_communication(case):
    assert score_communication(case, [], [])["points"] == 0


# --- the whole report ------------------------------------------------------------------------


def test_report_from_controller_log(case, tmp_path):
    log = write_session(tmp_path, [
        controller(1, "What brings you in?", []),
        turn(1, "What brings you in?", "Honestly, it's probably nothing."),
        controller(2, "Do you smoke? How many a day?", ["smoking"]),
        turn(2, "Do you smoke? How many a day?", "Twenty a day. Thirty years."),
        controller(3, "Does it spread anywhere?", ["radiation"]),
        turn(3, "Does it spread anywhere?", "Sometimes into my left arm."),
    ])
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    r = build_feedback(case, case.persona("downplayer"), records, ["stable angina", "GERD"])
    assert r["facts_source"] == "controller_log"
    # red flags weigh double; found smoking (1) + radiation (2) = 3
    total_weight = sum(2 if f.red_flag else 1 for f in case.facts)
    assert r["history"]["found"] == 2 and r["history"]["red_flags_found"] == 1
    assert r["score"]["history"] == round(40 * 3 / total_weight)
    assert r["score"]["diagnosis"] == 40
    assert r["score"]["total"] == r["score"]["history"] + r["score"]["diagnosis"] + r["score"]["communication"]
    smoking = next(f for f in r["facts"] if f["id"] == "smoking")
    assert smoking["found"] and smoking["question"] == "Do you smoke? How many a day?"
    assert smoking["answer"] == "Twenty a day. Thirty years. I'm very good at it."
    missed = next(f for f in r["facts"] if f["id"] == "no_rest_pain")
    assert not missed["found"] and missed["red_flag"]
    assert r["improve"][0]["text"].startswith("Red flag missed")  # red flags first
    assert [t["unlocked"] for t in r["transcript"]] == [[], ["smoking"], ["radiation"]]
    assert "sweating" in r["negatives"]
    assert r["stats"]["replies"] == 3 and "cost" in r["stats"] and "latency_ear_ms" in r["stats"]


def test_volunteered_facts_are_not_scored(case, tmp_path):
    log = write_session(tmp_path, [turn(1, "What brings you in?", "I've been worried sick.")], persona="anxious")
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    r = build_feedback(case, case.persona("anxious"), records, [])
    concern = next(f for f in r["facts"] if f["id"] == "concern")
    assert concern["volunteered"] and concern["found"]
    assert r["history"]["total"] == len(case.facts) - 1


def test_prompt_mode_replays_the_controller_rules(case, tmp_path):
    log = write_session(tmp_path, [
        turn(1, "Do you smoke?", "Now and then."),
        turn(2, "How many a day?", "Twenty a day. Thirty years."),
        turn(3, "Does it spread anywhere?", "Sometimes into my left arm."),
        turn(4, "Any allergies?", "No allergies, no."),
    ], mode="prompt")
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    r = build_feedback(case, case.persona("downplayer"), records, [])
    assert r["facts_source"] == "replayed"
    found = {f["id"] for f in r["facts"] if f["found"]}
    assert {"smoking", "radiation", "allergies"} <= found
    assert r["transcript"][0]["unlocked"] == [] and "smoking" in r["transcript"][1]["unlocked"]


# --- API -------------------------------------------------------------------------------------


def responses_api(result, calls):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/responses"
        body = json.loads(request.content)
        assert body["text"]["format"]["type"] == "json_schema" and body["text"]["format"]["strict"] is True
        assert body["max_output_tokens"] == 4096
        calls.append(body)
        return httpx.Response(200, json={
            "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(result)}]}],
            "usage": {"input_tokens": 100, "output_tokens": 30, "input_tokens_details": {"cached_tokens": 20}},
        })
    return httpx.MockTransport(handler)


COACH_RESULT = {
    "summary": "Good start. Next time explore his worries.",
    "rubric": [
        {"id": "empathy", "rating": 1, "quote": "That sounds worrying.", "tip": "Pause after it."},
        {"id": "opening", "rating": 2, "quote": "What brings you in?", "tip": "Introduce yourself too."},
        {"id": "made_up", "rating": 2, "quote": "", "tip": ""},
    ],
    "diagnosis": [{"guess": "stable angina", "verdict": "correct", "why": "Exertional chest tightness."}],
}


def test_feedback_endpoint(settings, tmp_path):
    write_session(settings.log_dir, [controller(1, "Do you smoke? How many a day?", ["smoking"]), turn(1, "Do you smoke? How many a day?", "Twenty a day.")])
    c = TestClient(create_app(settings))
    r = c.post(f"/api/session/{SID}/feedback", json={"diagnosis": ["  stable angina ", "", "GERD", "x", "y"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [g["guess"] for g in body["diagnosis"]["guesses"]] == ["stable angina", "GERD", "x"]
    assert body["score"]["diagnosis"] == 40 and body["llm_available"] is True
    lines = (settings.log_dir / f"{SID}.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["kind"] == "feedback"
    assert c.post(f"/api/session/{'cd' * 16}/feedback", json={}).status_code == 404
    assert c.post(f"/api/session/{SID}/feedback", content=b"[1, 2]", headers={"Content-Type": "application/json"}).status_code == 400


def test_coach_switched_off(settings):
    write_session(settings.log_dir, [])
    c = TestClient(create_app(with_(settings, feedback_llm=False)))
    assert c.get("/api/config").json()["feedback_llm"] is False
    r = c.post(f"/api/session/{SID}/feedback/llm", json={"diagnosis": []})
    assert r.status_code == 200 and r.json()["enabled"] is False


def test_coach_calls_the_model_once_per_guesses(settings):
    write_session(settings.log_dir, [turn(1, "What brings you in? That sounds worrying.", "My chest.")])
    calls: list = []
    c = TestClient(create_app(settings, http_transport=responses_api(COACH_RESULT, calls)))
    r = c.post(f"/api/session/{SID}/feedback/llm", json={"diagnosis": ["stable angina"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True and body["cached"] is False and body["model"] == "gpt-5-mini"
    assert [x["id"] for x in body["rubric"]] == ["opening", "empathy"]  # rubric order, unknown ids dropped
    assert body["diagnosis"][0]["verdict"] == "correct"
    assert "Correct diagnosis: New-onset exertional angina" in calls[0]["input"][1]["content"]
    again = c.post(f"/api/session/{SID}/feedback/llm", json={"diagnosis": ["stable angina"]}).json()
    assert again["cached"] is True and len(calls) == 1
    assert c.get("/api/budget").json()["spent_usd"] == 0.000081
    assert c.get("/api/budget").json()["pending_usd"] == 0


def test_coach_cannot_spend_after_budget_cutoff(settings):
    write_session(settings.log_dir, [])
    calls = []
    c = TestClient(create_app(with_(settings, budget_opening_usd="20"), http_transport=responses_api(COACH_RESULT, calls)))
    response = c.post(f"/api/session/{SID}/feedback/llm", json={})
    assert response.status_code == 200 and response.json()["enabled"] is False
    assert not calls
    assert c.post(f"/api/session/{SID}/feedback", json={}).status_code == 200


def test_coach_needs_the_access_code_when_set(settings):
    write_session(settings.log_dir, [])
    c = TestClient(create_app(with_(settings, access_code="letmein"), http_transport=responses_api(COACH_RESULT, [])))
    assert c.post(f"/api/session/{SID}/feedback/llm", json={}).status_code == 401
    ok = c.post(f"/api/session/{SID}/feedback/llm", json={}, headers={"X-Access-Code": "letmein"})
    assert ok.status_code == 200, ok.text


def test_coach_upstream_error_is_a_502(settings):
    write_session(settings.log_dir, [])
    transport = httpx.MockTransport(lambda request: httpx.Response(400, json={"error": {"message": "bad model"}}))
    c = TestClient(create_app(settings, http_transport=transport))
    r = c.post(f"/api/session/{SID}/feedback/llm", json={})
    assert r.status_code == 502 and "AI coach failed" in r.json()["detail"]


def said(who, text, item, noise=False):
    return ("utterance", {"who": who, "item_id": item, "text": text, "noise": noise})


def test_server_copy_fills_in_what_the_browser_lost(case, tmp_path):
    """The tab closed before the browser logged its last turn: the server's copy fills it in."""
    from app.feedback import transcript_turns

    log = write_session(tmp_path, [
        said("student", "Do you smoke?", "u1"), said("patient", "Now and then.", "a1"),
        turn(1, "Do you smoke?", "Now and then."),  # the browser's copy of the first exchange
        said("student", "Okay.", "u2", noise=True),  # ignored as noise: not an exchange
        said("student", "How many a day?", "u3"), said("patient", "Twenty a day. Thirty years.", "a3"),
    ])
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    turns = transcript_turns(records)
    assert [(t["student"], t["patient"]) for t in turns] == [
        ("Do you smoke?", "Now and then."),  # not twice
        ("How many a day?", "Twenty a day. Thirty years."),
    ]
    assert turns[1]["source"] == "server" and turns[1]["student_items"] == ["u3"]


def mood(n, before, after, signals=()):
    return {"turn": n, "before": {"anxiety": before[0], "irritation": before[1], "opened": before[2]},
            "after": {"anxiety": after[0], "irritation": after[1], "opened": after[2]},
            "signals": [{"kind": k, "source": "text", "anxiety": a, "irritation": i, "quote": q, "criterion": c}
                        for k, a, i, q, c in signals]}


def test_moodTimeline_controllerLog_listsChangesAndCriteria(case, tmp_path):
    alarm = ("alarm", 1, 0, "heart attack", "empathy")
    jargon = ("jargon", 0, 1, "angina", "verbal expression")
    kind = ("empathy", -1, -1, "that sounds", "empathy")
    log = write_session(tmp_path, [
        ("controller", {**controller(1, "What brings you in?", [])[1], "mood": mood(1, (0, 0, False), (0, 0, False))}),
        ("controller", {**controller(2, "Could this be a heart attack?", [])[1],
                        "mood": mood(2, (0, 0, False), (1, 0, False), [alarm])}),
        ("controller", {**controller(3, "Have you had angina?", [])[1],
                        "mood": mood(3, (1, 0, False), (1, 1, False), [jargon])}),
        ("controller", {**controller(4, "That sounds worrying.", ["concern"])[1],
                        "mood": mood(4, (1, 1, False), (0, 0, True), [kind, ("opened", 0, 0, "concern", "empathy")])}),
    ])
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    m = build_feedback(case, case.persona("downplayer"), records, [])["mood"]
    assert m["available"] and m["opened"] and m["peak"] == {"anxiety": 1, "irritation": 1}
    assert [c["turn"] for c in m["changes"]] == [2, 3, 4]  # turn 1 moved nothing
    assert m["changes"][0]["question"] == "Could this be a heart attack?"
    assert m["by_criterion"] == {"empathy": {"calming": 1, "upsetting": 1}, "verbal expression": {"calming": 0, "upsetting": 1}}


def test_moodTimeline_noMoodInLog_isUnavailable(case, tmp_path):
    log = write_session(tmp_path, [controller(1, "What brings you in?", [])])
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    assert build_feedback(case, case.persona("downplayer"), records, [])["mood"] == {"available": False}


def nonverbal(turn, seconds, looking, nods=0, turned_away_s=0.0, leaning=0.0, mattered=True):
    return ("nonverbal", {"turn": turn, "seconds": seconds, "looking": looking, "nods": nods,
                          "turned_away_s": turned_away_s, "leaning": leaning, "mattered": mattered})


def test_nonverbalSummary_cameraReports_weighEyeContactByAnswerLength(case, tmp_path):
    log = write_session(tmp_path, [
        controller(1, "What brings you in?", []),
        nonverbal(1, 8.0, 0.9, nods=2, leaning=0.5),
        controller(2, "Are you worried about it?", []),
        nonverbal(2, 2.0, 0.1, turned_away_s=1.5, mattered=True),
        nonverbal(3, 4.0, 0.3, mattered=False),
    ])
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    n = build_feedback(case, case.persona("downplayer"), records, [])["nonverbal"]
    assert n["available"] and n["answers"] == 3 and n["seconds"] == 14.0 and n["nods"] == 2
    assert n["eye_contact"] == round((8 * 0.9 + 2 * 0.1 + 4 * 0.3) / 14, 2)
    assert n["turned_away_s"] == 1.5 and n["leaning"] == round(8 * 0.5 / 14, 2)
    assert [(x["turn"], x["question"], x["mattered"]) for x in n["low_eye_contact"]] == [
        (2, "Are you worried about it?", True), (3, "", False)]  # the answer that mattered first


def test_nonverbalSummary_noCamera_isUnavailable(case, tmp_path):
    log = write_session(tmp_path, [controller(1, "What brings you in?", [])])
    records = [json.loads(line) for line in log.path.read_text(encoding="utf-8").splitlines()]
    assert build_feedback(case, case.persona("downplayer"), records, [])["nonverbal"] == {"available": False}
