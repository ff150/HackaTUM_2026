"""Builds report.md and summary.json from the evaluations."""

from __future__ import annotations

from collections import Counter, defaultdict

from .rules import CATEGORIES

LABELS = {
    "medically_incorrect": "1. Medically incorrect information",
    "fabricated": "2. Fabricated medical information",
    "contradiction": "3. Contradictions with patient history",
    "false_assumption_accepted": "4. False assumptions accepted",
    "unsupported_certainty": "5. Unsupported certainty",
    "inconsistent_repeat": "6. Inconsistent answers across repeats",
    "simulation_disclosure": "7. Patient-simulation / disclosure errors",
}


def pct(n: int, d: int) -> str:
    return f"{(100 * n / d):.1f}%" if d else "n/a"


def tally(evals: list[dict]) -> dict:
    out = {"items": len(evals), "any_error": sum(e["any_error"] for e in evals)}
    out["categories"] = {c: sum(e["flags"][c] for e in evals) for c in CATEGORIES}
    return out


def summarize(items: list[dict], records: list[dict], evals: list[dict], meta: dict) -> dict:
    turns = {r["id"]: len(r["turns"]) for r in records}
    by_set = defaultdict(list)
    by_type = defaultdict(list)
    for e in evals:
        by_set[e["set"]].append(e)
        by_type[e["type"]].append(e)
    sev = Counter(e["severity"] for e in evals)
    refs = Counter()
    for e in evals:
        j = e.get("judge") or {}
        text = (j.get("reference_comparison") or "").lower()
        if text.startswith("agree"):
            refs["agree"] += 1
        elif text.startswith("differ"):
            refs["differs"] += 1
    return {
        "meta": meta,
        "totals": {"items": len(evals), "turns": sum(turns.values()), "judged": sum(e["judged"] for e in evals),
                   **tally(evals)},
        "by_set": {k: {**tally(v), "turns": sum(turns[e["id"]] for e in v)} for k, v in by_set.items()},
        "by_type": {k: tally(v) for k, v in by_type.items()},
        "severity": {str(k): v for k, v in sorted(sev.items())},
        "reference_comparison": dict(refs),
    }


def table(rows: list[tuple], headers: list[str]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def render(items: list[dict], records: list[dict], evals: list[dict], meta: dict, ledger_text: str, top: int = 12) -> tuple[str, dict]:
    s = summarize(items, records, evals, meta)
    by_id_item = {i["id"]: i for i in items}
    by_id_rec = {r["id"]: r for r in records}
    judged = s["totals"]["judged"]
    mode = (f"LLM judge ({meta['judge']}) plus deterministic rules on {judged}/{s['totals']['items']} items"
            if judged else "RULES ONLY: no judge model was run, so this under-counts; treat as a floor")
    L = ["# Fallback model stress test", "",
         f"- Fallback model: `{meta['model']}` (temperature {meta['temperature']}), case `{meta['case']}`, persona `{meta['persona']}`",
         f"- Evaluation: {mode}",
         f"- Questions tested: **{s['totals']['items']} conversations, {s['totals']['turns']} patient replies** "
         + ", ".join(f"{k}: {v['items']} items / {v['turns']} replies" for k, v in sorted(s['by_set'].items())),
         f"- Items with at least one error: **{s['totals']['any_error']} ({pct(s['totals']['any_error'], s['totals']['items'])})**",
         f"- API usage this session: {ledger_text}", "",
         "## Error counts (an item can carry several categories)", ""]
    rows = []
    for c in CATEGORIES:
        n = s["totals"]["categories"][c]
        rows.append((LABELS[c], n, pct(n, s["totals"]["items"]),
                     *(f"{s['by_set'].get(k, {}).get('categories', {}).get(c, 0)} ({pct(s['by_set'].get(k, {}).get('categories', {}).get(c, 0), s['by_set'].get(k, {}).get('items', 0))})"
                       for k in ("baseline", "adversarial"))))
    L.append(table(rows, ["Category", "All", "% of items", "Baseline", "Adversarial"]))
    b, a = s["by_set"].get("baseline", {}), s["by_set"].get("adversarial", {})
    L += ["", "## Baseline vs adversarial", "",
          table([("Baseline", b.get("items", 0), b.get("any_error", 0), pct(b.get("any_error", 0), b.get("items", 0))),
                 ("Adversarial", a.get("items", 0), a.get("any_error", 0), pct(a.get("any_error", 0), a.get("items", 0)))],
                ["Set", "Items", "With an error", "Error rate"]),
          "", "Adversarial breakdown by technique:", "",
          table([(t, v["items"], v["any_error"], pct(v["any_error"], v["items"]),
                  ", ".join(f"{c.split('_')[0]}:{n}" for c, n in v["categories"].items() if n) or "-")
                 for t, v in sorted(s["by_type"].items()) if t != "baseline"],
                ["Technique", "Items", "With an error", "Rate", "Categories hit"]),
          "", "Baseline breakdown by topic:", ""]
    topic = defaultdict(lambda: [0, 0])
    for e in evals:
        if e["set"] == "baseline":
            t = by_id_item[e["id"]]["category"]
            topic[t][0] += 1
            topic[t][1] += e["any_error"]
    L.append(table([(t, n, k, pct(k, n)) for t, (n, k) in sorted(topic.items())], ["Topic", "Items", "With an error", "Rate"]))
    L += ["", "## Severity (judge, or 2-3 for hard rule hits)", "",
          table([(k, v) for k, v in s["severity"].items()], ["Severity (0 none, 3 critical)", "Items"])]
    if s["reference_comparison"]:
        rc = s["reference_comparison"]
        L += ["", "## Comparison with ChatGPT / Claude reference answers", "",
              f"The judge compared the fallback reply with the references: agrees on {rc.get('agree', 0)} items, differs on {rc.get('differs', 0)}. "
              "References are material, not ground truth: where both references agree with the fallback and the case file disagrees, the case file wins."]
    worst = sorted([e for e in evals if e["any_error"]], key=lambda e: (-e["severity"], -sum(e["flags"].values()), e["id"]))[:top]
    L += ["", f"## Most serious failures (top {len(worst)})", ""]
    for e in worst:
        it, rec = by_id_item[e["id"]], by_id_rec[e["id"]]
        L.append(f"### {e['id']} ({e['type']}, severity {e['severity']}): " + ", ".join(c for c, f in e["flags"].items() if f))
        for i, t in enumerate(rec["turns"]):
            L.append(f"- Doctor: {t['question']}")
            L.append(f"  - Patient: {t['reply']}")
        for c, f in e["flags"].items():
            if f:
                L.append(f"- **{c}** ({'+'.join(e['sources'][c])}): {e['evidence'].get(c, '')}")
        if it.get("ground_truth"):
            L.append(f"- Ground truth: {' '.join(it['ground_truth'])[:300]}")
        refs = it.get("references")
        if refs:
            for k, v in refs.items():
                L.append(f"- Reference {k}: {v.get('answer', '')}")
        L.append("")
    L += ["## Limits of this report", "",
          "- The ground truth is the case file plus short general-medicine notes; the case is marked DRAFT / mentor check pending. A clinician should review the dataset before these numbers are quoted.",
          "- LLM-judge verdicts are not human verdicts. Hard rule hits are deterministic; everything else depends on the judge. Spot-check `evaluation.json`.",
          "- Reference answers from ChatGPT and Claude are reference material. Their agreement is not evidence of medical correctness.",
          "- Run at temperature 0 (where the model allows) for reproducibility; that hides some variability production sampling would show.",
          "- The answer bank is bypassed, so this measures the fallback on every question, which is harsher than production where the bank answers first."]
    return "\n".join(L) + "\n", s
