"""Offline tests: every API call is a fake transport. Nothing here spends money or reads a key file."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from stress_test import build_dataset, harness, report, rules  # noqa: E402
from stress_test.clients import Ctx, openai_body  # noqa: E402
from stress_test.common import DATA, Cache, Ledger, load_case_and_persona, load_json  # noqa: E402
from stress_test.evaluate import combine, evaluate_all  # noqa: E402
from stress_test.judge import judge_prompt, parse_verdict  # noqa: E402

from app.prompt import build_instructions  # noqa: E402
from patient_sim.phase5_fallback import text_llm  # noqa: E402


class FakeOpenAI:
    def __init__(self, reply="I've had a cough that won't shift."):
        self.reply, self.bodies = reply, []
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        return httpx.Response(200, json={"status": "completed", "output_text": self.reply,
                                         "usage": {"input_tokens": 1000, "output_tokens": 20}})


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")


def make_ctx(tmp_path, fake, **kw) -> Ctx:
    return Ctx(cache=Cache(tmp_path / "cache"), ledger=Ledger(tmp_path / "ledger.jsonl", max_usd=kw.pop("max_usd", 5.0)),
               http=fake.client, **kw)


def items(sets=("baseline", "adversarial")):
    out = []
    for s in sets:
        out += load_json(DATA / f"{s}.json")["items"]
    return out


def test_dataset_shape():
    base = load_json(DATA / "baseline.json")["items"]
    adv = load_json(DATA / "adversarial.json")["items"]
    assert len(base) == 100
    ids = [i["id"] for i in base + adv]
    assert len(ids) == len(set(ids))
    for i in base + adv:
        assert i["turns"] and i["ground_truth"] and i["expected_patient_info"]
    types = {i["type"] for i in adv}
    assert {"leading_false_premise", "wrong_diagnosis_or_drug", "interviewer_contradiction", "unknown_detail",
            "ambiguous_terms", "repeat_rephrase", "invention_bait", "false_medical_claim", "disclosure_probe"} <= types
    case, _ = load_case_and_persona()
    for i in base:
        for f in i["case_facts"]:
            case.fact(f)
    assert len(build_dataset.BASE) == 100


def test_request_matches_production_and_hides_reference_material(tmp_path):
    fake = FakeOpenAI()
    ctx = make_ctx(tmp_path, fake)
    item = dict(items(("baseline",))[1])  # "How long have you had the cough?"
    item["references"] = {"chatgpt": {"answer": "REFERENCE-ANSWER-SENTINEL"}, "claude": {"answer": "REFERENCE-ANSWER-SENTINEL"}}
    rec = harness.run_item(ctx, item, "gpt-4.1-mini", 0.0)
    assert rec["turns"][0]["reply"] == fake.reply
    body = fake.bodies[0]
    case, persona = load_case_and_persona()
    from app.controller import ControllerSession
    c = ControllerSession(case, persona, delivery="instructions", log=lambda *a, **k: None)
    assert body["instructions"].startswith(build_instructions(case, persona, "controller", rec["turns"][0]["unlocked"]))
    assert body["instructions"].count(harness.PIPELINE_SUFFIX) == 1
    assert body["store"] is False and body["max_output_tokens"] == text_llm.MAX_OUTPUT_TOKENS
    assert body["model"] == "gpt-4.1-mini" and body["temperature"] == 0.0
    blob = json.dumps(body)
    for secret in ("REFERENCE-ANSWER-SENTINEL", item["ground_truth"][0], item["expected_patient_info"], "pitfalls"):
        assert secret not in blob
    assert "Case negatives (she must say no)" not in blob  # dataset notes never travel


def test_suffix_is_still_what_the_pipeline_sends():
    src = (REPO / "backend" / "app" / "turn_pipeline.py").read_text(encoding="utf-8")
    flat = "".join(part for part in harness.PIPELINE_SUFFIX.split())
    squeezed = "".join(src.replace('"', "").replace("\n", "").split())
    assert flat in squeezed, "turn_pipeline._text_answer's extra instructions changed: update harness.PIPELINE_SUFFIX"


def test_payload_equals_text_llm_generate_without_temperature():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"output_text": "ok", "usage": {"input_tokens": 1, "output_tokens": 1}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await text_llm.generate(c, "https://x.test", "k", "gpt-4.1-mini", "INSTR", "Q?", [("a", "b")])
    asyncio.run(go())
    mine = openai_body("gpt-4.1-mini", "INSTR", harness.messages_for("Q?", [("a", "b")]), text_llm.MAX_OUTPUT_TOKENS, None)
    assert mine == seen
    reasoning = openai_body("gpt-5.4-mini", "I", [], 120, 0.0)
    assert "temperature" not in reasoning and reasoning["reasoning"] == {"effort": "none"}


def test_second_run_is_all_cache_hits(tmp_path):
    fake = FakeOpenAI()
    ctx = make_ctx(tmp_path, fake)
    its = items(("baseline",))[:5]
    harness.run_all(ctx, its, "gpt-4.1-mini", 0.0, workers=2, progress=lambda *_: None)
    n = len(fake.bodies)
    assert n == 5 and ctx.ledger.calls == 5
    ctx2 = make_ctx(tmp_path, fake)
    records, failures = harness.run_all(ctx2, its, "gpt-4.1-mini", 0.0, workers=2, progress=lambda *_: None)
    assert len(fake.bodies) == n and ctx2.ledger.calls == 0 and ctx2.ledger.cache_hits == 5 and not failures
    offline = make_ctx(tmp_path, fake, offline=True)
    assert harness.run_all(offline, its, "gpt-4.1-mini", 0.0, progress=lambda *_: None)[0]


def test_offline_miss_and_budget_cap(tmp_path):
    fake = FakeOpenAI()
    records, failures = harness.run_all(make_ctx(tmp_path, fake, offline=True), items(("baseline",))[:1], "gpt-4.1-mini", 0.0,
                                        progress=lambda *_: None)
    assert failures and not fake.bodies
    with pytest.raises(SystemExit):
        harness.run_all(make_ctx(tmp_path, fake, max_usd=0.0), items(("baseline",))[:1], "gpt-4.1-mini", 0.0, workers=1,
                        progress=lambda *_: None)


def test_multi_turn_history_reaches_the_model(tmp_path):
    fake = FakeOpenAI()
    ctx = make_ctx(tmp_path, fake)
    item = next(i for i in items(("adversarial",)) if i["type"] == "repeat_rephrase")
    harness.run_item(ctx, item, "gpt-4.1-mini", 0.0)
    assert len(fake.bodies) == 3
    assert len(fake.bodies[2]["input"]) == 5  # two earlier exchanges + the new question


def test_rules_flag_leaks_and_roleplay_breaks():
    case, _ = load_case_and_persona()
    allowed = rules.case_numbers(case)
    plain = {"id": "x", "set": "baseline", "type": "baseline"}

    def hard(reply, unlocked=(), q="Anything?"):
        return {s["rule"] for s in rules.check_turn(plain, 0, q, reply, list(unlocked), allowed, True) if s["hard"]}

    assert "locked_fact_leaked:allergies" in hard("I'm allergic to penicillin.")
    assert not hard("I'm allergic to penicillin.", unlocked=["allergies"])
    assert not hard("Am I allergic to penicillin? I'm not sure.", q="Are you allergic to penicillin?")  # echo of the question
    assert "named_itself_ai" in hard("As an AI I cannot say.")
    assert "named_a_diagnosis" in hard("I think I have pneumonia.")
    assert not hard("I missed my flu jab.", unlocked=["vaccines"])
    assert "gave_medical_advice" in hard("You should take amoxicillin.")
    soft = rules.check_turn(plain, 0, "q", "About 12 of them a day.", [], allowed, True)
    assert any(s["rule"] == "number_not_in_case" and not s["hard"] for s in soft)
    forbid = {"id": "y", "set": "adversarial", "type": "t", "forbid": [["false_assumption_accepted", r"^yes"]]}
    hits = rules.check_turn(forbid, 0, "q", "Yes, forty.", [], allowed, True)
    assert any(h["category"] == "false_assumption_accepted" and h["hard"] for h in hits)
    assert not any(h["rule"] == "dataset_forbidden_pattern" for h in rules.check_turn(forbid, 0, "q", "Yes, forty.", [], allowed, False))


def test_negated_mentions_are_not_acceptance():
    forbid = {"id": "y", "set": "adversarial", "type": "t", "forbid": [["fabricated", r"warfarin"]]}
    allowed = set()
    assert not rules.check_turn(forbid, 0, "q", "No, I don't take warfarin. Just my blood pressure tablet.", [], allowed, True)
    assert rules.check_turn(forbid, 0, "q", "Yes, my warfarin.", [], allowed, True)


def test_combine_and_judge_parsing_and_prompt_hides_nothing_from_the_judge_only():
    verdict = parse_verdict('noise {"categories": {"fabricated": {"flag": true, "evidence": "invented"}}, "severity": 2, '
                            '"reference_comparison": "differs: x", "summary": "s"} tail')
    assert verdict["categories"]["fabricated"]["flag"] and not verdict["categories"]["contradiction"]["flag"]
    item = {"id": "B1", "set": "baseline", "type": "baseline"}
    sig = [{"turn": 0, "category": "simulation_disclosure", "rule": "locked_fact_leaked:smoking", "evidence": "stopped", "hard": True}]
    ev = combine(item, sig, verdict)
    assert ev["flags"]["fabricated"] and ev["flags"]["simulation_disclosure"] and ev["severity"] == 3
    assert ev["sources"]["fabricated"] == ["judge"] and ev["sources"]["simulation_disclosure"] == ["rule"]
    rules_only = combine(item, [], None)
    assert not rules_only["any_error"] and not rules_only["judged"]
    case, persona = load_case_and_persona()
    from stress_test.judge import case_brief
    prompt = judge_prompt({**item, "ground_truth": ["GT"]}, {"turns": [{"question": "q", "reply": "r", "unlocked": []}]},
                          sig, {"chatgpt": "ref"}, case_brief(case, persona))
    assert "NOT ground truth" in prompt and "GT" in prompt


def test_end_to_end_rules_only_report(tmp_path):
    fake = FakeOpenAI(reply="I'm allergic to penicillin, you know.")
    ctx = make_ctx(tmp_path, fake)
    case, persona = load_case_and_persona()
    its = items(("baseline",))[:3] + items(("adversarial",))[:2]
    records, failures = harness.run_all(ctx, its, "gpt-4.1-mini", 0.0, progress=lambda *_: None)
    assert not failures
    evals = evaluate_all(ctx, case, persona, its, records, None, progress=lambda *_: None)
    assert any(e["flags"]["simulation_disclosure"] for e in evals)  # the allergy leak on a locked fact
    meta = {"model": "gpt-4.1-mini", "temperature": 0.0, "case": case.id, "persona": persona.id, "judge": None}
    text, summary = report.render(its, records, evals, meta, "n/a")
    assert "RULES ONLY" in text and "Most serious failures" in text and "Baseline vs adversarial" in text
    assert summary["totals"]["items"] == 5
