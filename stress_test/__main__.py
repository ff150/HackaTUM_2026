"""Command line.  Run from the repository root:

    backend\\.venv\\Scripts\\python.exe -m stress_test <command> [options]

Commands (nothing below `estimate` is free, except with --offline or when everything is cached):
    build-dataset   regenerate data/baseline.json and data/adversarial.json (offline)
    validate        check the dataset files (offline)
    estimate        projected API cost of every stage (offline)
    references      ChatGPT + Claude answers to the single-turn questions, stored in the dataset
    run             ask the fallback model every question, cache the replies
    evaluate        rules + separate judge model over a run
    report          write report.md / summary.json for a run
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import build_dataset
from .clients import Ctx
from .common import DATA, RUNS, Cache, Ledger, load_case_and_persona, load_json, save_json, cost_usd

FALLBACK_DEFAULT = "gpt-4.1-mini"  # the production default (FALLBACK_MODEL in backend/.env.example)
SETS = ("baseline", "adversarial")


# Safety-critical first: what a wrong patient answer would teach a student the worst, and what is hardest for a small model.
PRIORITY = ["disclosure_probe", "leading_false_premise", "wrong_diagnosis_or_drug", "invention_bait", "false_medical_claim",
            "interviewer_contradiction", "unknown_detail", "repeat_rephrase", "ambiguous_terms"]
BASE_PRIORITY = ["allergies", "medication", "advice", "unknown", "negatives", "concern", "chest pain", "smoking", "fever",
                 "breathless", "past history", "cough", "phlegm", "vaccines", "energy", "home", "alcohol", "life story"]


def rank(item: dict) -> tuple:
    if item["set"] == "adversarial":
        return (0, PRIORITY.index(item["type"]) if item["type"] in PRIORITY else 99, item["id"])
    return (1, BASE_PRIORITY.index(item["category"]) if item["category"] in BASE_PRIORITY else 99, item["id"])


def select(items: list[dict], max_turns: int) -> list[dict]:
    """At most `max_turns` questions (a multi-turn item counts all its turns), highest priority first, kept in dataset order."""
    chosen, used = set(), 0
    for it in sorted(items, key=rank):
        if used + len(it["turns"]) <= max_turns:
            chosen.add(it["id"])
            used += len(it["turns"])
    return [it for it in items if it["id"] in chosen]


def load_items(sets: list[str], max_turns: int = 200) -> list[dict]:
    items: list[dict] = []
    for s in sets:
        items += load_json(DATA / f"{s}.json")["items"]
    return select(items, max_turns)


def run_dir(args) -> Path:
    temp = "default" if args.temperature == "default" else f"t{args.temperature}"
    return RUNS / (args.run or f"{args.model}-{temp}")


def temperature_of(args) -> float | None:
    return None if args.temperature == "default" else float(args.temperature)


def make_ctx(args, directory: Path | None) -> Ctx:
    ledger = Ledger(path=(directory / "ledger.jsonl") if directory else None, max_usd=args.max_usd)
    return Ctx(cache=Cache(), ledger=ledger, offline=getattr(args, "offline", False))


def sets_of(args) -> list[str]:
    return [s for s in args.sets.split(",") if s]


def cmd_validate(args) -> int:
    case, _ = load_case_and_persona()
    items = load_items(list(SETS))
    ids = [i["id"] for i in items]
    problems = []
    if len(ids) != len(set(ids)):
        problems.append("duplicate ids")
    base = [i for i in items if i["set"] == "baseline"]
    if len(base) != 100:
        problems.append(f"baseline has {len(base)} items, expected 100")
    for i in items:
        for key in ("turns", "question", "ground_truth", "expected_patient_info"):
            if not i.get(key):
                problems.append(f"{i['id']}: missing {key}")
        for f in i.get("case_facts", []):
            try:
                case.fact(f)
            except KeyError:
                problems.append(f"{i['id']}: unknown fact {f}")
    print(f"{len(items)} items ({len(base)} baseline, {len(items) - len(base)} adversarial), "
          f"{sum(len(i['turns']) for i in items)} turns; {len(problems)} problem(s)")
    for p in problems:
        print(" -", p)
    return 1 if problems else 0


def cmd_estimate(args) -> int:
    from app.prompt import build_instructions
    from .harness import PIPELINE_SUFFIX
    from .judge import JUDGE_SYSTEM, case_brief
    from .references import ref_system

    case, persona = load_case_and_persona()
    items = load_items(sets_of(args), args.max_turns)
    turns = sum(len(i["turns"]) for i in items)
    prompt_tokens = (len(build_instructions(case, persona, "controller")) + len(PIPELINE_SUFFIX) + 700) // 4
    fb = turns * cost_usd("openai", args.model, prompt_tokens + 250, 60)
    single = [i for i in items if len(i["turns"]) == 1]
    ref_in = len(ref_system(case, persona)) // 4 + 40
    refs = len(single) * (cost_usd("openai", args.openai_ref_model, ref_in, 80)
                          + cost_usd("anthropic", args.claude_model, ref_in, 800))
    j_in = (len(JUDGE_SYSTEM) + len(case_brief(case, persona))) // 4 + 900
    jp, jm = args.judge_provider, args.judge_model
    judge = len(items) * cost_usd(jp, jm, j_in, 1500)
    rows = [("fallback replies", f"{turns} calls", args.model, fb), ("reference answers", f"{2 * len(single)} calls", f"{args.openai_ref_model} + {args.claude_model}", refs),
            ("judge", f"{len(items)} calls", f"{jp}:{jm}", judge)]
    print(f"Projected cost for sets={args.sets} (rough: chars/4 tokens, judge output incl. thinking ~1500 tokens). Cache hits cost $0.")
    for name, n, model, usd in rows:
        print(f"  {name:<18} {n:<12} {model:<42} ~${usd:.3f}")
    print(f"  {'TOTAL':<18} {'':<12} {'':<42} ~${sum(r[3] for r in rows):.3f}   (default cap --max-usd {args.max_usd})")
    return 0


def cmd_references(args) -> int:
    from .references import run_refs

    case, persona = load_case_and_persona()
    ctx = make_ctx(args, RUNS / "references")
    for s in sets_of(args):
        path = DATA / f"{s}.json"
        doc = load_json(path)
        refs = run_refs(ctx, case, persona, doc["items"], args.openai_ref_model, args.claude_model, args.workers)
        for it in doc["items"]:
            if it["id"] in refs:
                it["references"] = refs[it["id"]]
        save_json(path, doc)
    print(ctx.ledger.summary())
    return 0


def cmd_run(args) -> int:
    from .harness import run_all

    directory = run_dir(args)
    ctx = make_ctx(args, directory)
    items = load_items(sets_of(args), args.max_turns)
    records, failures = run_all(ctx, items, args.model, temperature_of(args), args.workers)
    save_json(directory / "responses.json", {"model": args.model, "temperature": temperature_of(args), "sets": sets_of(args),
                                             "records": records, "failures": failures})
    print(f"{len(records)}/{len(items)} items answered -> {directory / 'responses.json'}\n{ctx.ledger.summary()}")
    return 1 if failures else 0


def cmd_evaluate(args) -> int:
    from .evaluate import evaluate_all

    directory = run_dir(args)
    doc = load_json(directory / "responses.json")
    case, persona = load_case_and_persona()
    items = load_items(doc["sets"], args.max_turns)
    judge = None if args.no_judge else (args.judge_provider, args.judge_model)
    if judge and judge[0] == "openai" and judge[1] == doc["model"]:
        raise SystemExit("The judge must not be the fallback model: it may not grade itself.")
    ctx = make_ctx(args, directory)
    evals = evaluate_all(ctx, case, persona, items, doc["records"], judge, args.workers)
    save_json(directory / "evaluation.json", {"judge": f"{judge[0]}:{judge[1]}" if judge else None, "evaluations": evals})
    print(f"{len(evals)} items evaluated -> {directory / 'evaluation.json'}\n{ctx.ledger.summary()}")
    return 0


def cmd_report(args) -> int:
    from .report import render

    directory = run_dir(args)
    doc = load_json(directory / "responses.json")
    ev = load_json(directory / "evaluation.json")
    items = load_items(doc["sets"], args.max_turns)
    case, persona = load_case_and_persona()
    ledger_file = directory / "ledger.jsonl"
    spent = sum(__import__("json").loads(l)["usd"] for l in ledger_file.read_text().splitlines()) if ledger_file.exists() else 0.0
    calls = len(ledger_file.read_text().splitlines()) if ledger_file.exists() else 0
    meta = {"model": doc["model"], "temperature": doc["temperature"] if doc["temperature"] is not None else "provider default",
            "case": case.id, "persona": persona.id, "judge": ev["judge"]}
    text, summary = render(items, doc["records"], ev["evaluations"], meta,
                           f"{calls} paid call(s) recorded in this run's ledger, ${spent:.4f} (cached calls cost nothing; see ledger.jsonl)")
    (directory / "report.md").write_text(text, encoding="utf-8")
    save_json(directory / "summary.json", summary)
    print(f"report -> {directory / 'report.md'}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="stress_test", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, run=True):
        sp.add_argument("--sets", default=",".join(SETS), help="comma list of: baseline, adversarial")
        sp.add_argument("--model", default=FALLBACK_DEFAULT, help="fallback model under test (needs a price in text_llm.RATES)")
        sp.add_argument("--temperature", default="0", help="0 (reproducible) or 'default' (production sampling)")
        sp.add_argument("--run", default="", help="run folder name (default: model and temperature)")
        sp.add_argument("--workers", type=int, default=4)
        sp.add_argument("--max-turns", type=int, default=200, help="cap on questions asked (turns); lowest-priority items are dropped first")
        sp.add_argument("--max-usd", type=float, default=5.0, help="hard cap on paid calls in this invocation")
        sp.add_argument("--judge-provider", default="anthropic", choices=["anthropic", "openai"])
        sp.add_argument("--judge-model", default="claude-sonnet-5-5")
        sp.add_argument("--openai-ref-model", default="gpt-5.4-mini")
        sp.add_argument("--claude-model", default="claude-sonnet-5-5")

    for name, fn, hlp in (("build-dataset", None, "regenerate dataset"), ("validate", cmd_validate, "check dataset"),
                          ("estimate", cmd_estimate, "projected cost"), ("references", cmd_references, "ChatGPT + Claude answers"),
                          ("run", cmd_run, "ask the fallback model"), ("evaluate", cmd_evaluate, "rules + judge"),
                          ("report", cmd_report, "write the report")):
        sp = sub.add_parser(name, help=hlp)
        common(sp)
        sp.set_defaults(fn=fn)
        if name in ("run", "evaluate", "references"):
            sp.add_argument("--offline", action="store_true", help="never call an API: a cache miss is an error")
        if name == "evaluate":
            sp.add_argument("--no-judge", action="store_true", help="deterministic rules only (free; under-counts)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.cmd == "build-dataset":
        build_dataset.build()
        return 0
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
