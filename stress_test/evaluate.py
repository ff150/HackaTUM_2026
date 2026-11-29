"""Combine the deterministic rules with the separate judge model into one evaluation per item."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from .clients import Ctx
from .judge import case_brief, judge_item
from .rules import CATEGORIES, check_item


def ref_answers(item: dict) -> dict | None:
    r = item.get("references")
    if not r:
        return None
    return {k: v["answer"] for k, v in r.items() if v.get("answer")}


def combine(item: dict, signals: list[dict], verdict: dict | None) -> dict:
    flags = {c: False for c in CATEGORIES}
    sources: dict[str, list[str]] = {c: [] for c in CATEGORIES}
    evidence: dict[str, str] = {}
    severity = 0
    for s in signals:
        if s["hard"]:
            flags[s["category"]] = True
            if "rule" not in sources[s["category"]]:
                sources[s["category"]].append("rule")
            evidence.setdefault(s["category"], f"{s['rule']}: {s['evidence']}")
            severity = max(severity, 3 if s["rule"].startswith("locked_fact") else 2)
    judged = bool(verdict) and "error" not in verdict
    if judged:
        for c in CATEGORIES:
            if verdict["categories"][c]["flag"]:
                flags[c] = True
                sources[c].append("judge")
                evidence[c] = verdict["categories"][c]["evidence"] or evidence.get(c, "")
        severity = max(severity, verdict["severity"])
    return {"id": item["id"], "set": item["set"], "type": item["type"], "flags": flags, "sources": sources,
            "evidence": evidence, "severity": severity, "signals": signals, "judge": verdict, "judged": judged,
            "any_error": any(flags.values())}


def evaluate_all(ctx: Ctx, case, persona, items: list[dict], records: list[dict], judge: tuple[str, str] | None,
                 workers: int = 4, progress=print) -> list[dict]:
    by_id = {i["id"]: i for i in items}
    brief = case_brief(case, persona)

    def one(rec: dict) -> dict:
        item = by_id[rec["id"]]
        signals = check_item(item, rec, case)
        verdict = judge_item(ctx, judge[0], judge[1], item, rec, signals, ref_answers(item), brief) if judge else None
        return combine(item, signals, verdict)

    out = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for n, ev in enumerate(pool.map(one, records), 1):
            out.append(ev)
            if judge and (n % 20 == 0 or n == len(records)):
                progress(f"[{n}/{len(records)}] judged; {ctx.ledger.summary()}")
    return out
