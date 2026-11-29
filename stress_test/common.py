"""Paths, the read-only bridge to the production code, the response cache and the cost ledger."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
BACKEND = REPO / "backend"
for p in (BACKEND, BACKEND / "vector-retrival" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

DATA = ROOT / "data"
CACHE = ROOT / "cache"
RUNS = ROOT / "runs"

CASE_ID = "cough_and_fever"
PERSONA_ID = "stoic"  # Margaret Ellis, the persona whose bank is the demo patient

# USD per million tokens (input, output). OpenAI rates come from the production table (text_llm.RATES);
# Anthropic rates are from the Claude API price list (cached 2026-11-03). Verify before a large run.
ANTHROPIC_RATES = {
    "claude-sonnet-5-5": (Decimal("2.00"), Decimal("10.00")),
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50")),
    "claude-opus-5-5": (Decimal("4.00"), Decimal("20.00")),
}


def openai_rates() -> dict[str, tuple[Decimal, Decimal]]:
    from patient_sim.phase5_fallback import text_llm
    return {m: (r[0], r[2]) for m, r in text_llm.RATES.items()}


def rate_of(provider: str, model: str) -> tuple[Decimal, Decimal]:
    table = ANTHROPIC_RATES if provider == "anthropic" else openai_rates()
    if model not in table:
        raise SystemExit(f"No price known for {provider}:{model}. Add it to common.py so cost stays transparent.")
    return table[model]


def cost_usd(provider: str, model: str, n_in: int, n_out: int) -> float:
    r_in, r_out = rate_of(provider, model)
    return float((Decimal(n_in) * r_in + Decimal(n_out) * r_out) / Decimal(1_000_000))


def canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(obj: Any) -> str:
    return hashlib.sha256(canon(obj).encode()).hexdigest()[:24]


class Cache:
    """One JSON file per request, keyed by a hash of the whole request. A hit never touches the network."""

    def __init__(self, root: Path = CACHE):
        self.root = root

    def _path(self, stage: str, key: str) -> Path:
        return self.root / stage / f"{key}.json"

    def get(self, stage: str, request: Any) -> dict | None:
        p = self._path(stage, digest(request))
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
        return None

    def put(self, stage: str, request: Any, entry: dict) -> None:
        p = self._path(stage, digest(request))
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"request": request, **entry}, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)


@dataclass
class Ledger:
    """Every paid call, appended to a JSONL file, plus a hard cap. Cache hits cost nothing and are counted apart."""

    path: Path | None = None
    max_usd: float = 5.0
    spent: float = 0.0
    calls: int = 0
    cache_hits: int = 0
    by_stage: dict[str, float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def check(self, stage: str, projected: float) -> None:
        with self._lock:
            if self.spent + projected > self.max_usd:
                raise SystemExit(f"Budget cap ${self.max_usd:.2f} would be exceeded at stage '{stage}' "
                                 f"(spent ${self.spent:.4f}). Raise --max-usd or run what is left later; the cache keeps finished calls.")

    def record(self, stage: str, provider: str, model: str, n_in: int, n_out: int, usd: float) -> None:
        with self._lock:
            self.spent += usd
            self.calls += 1
            self.by_stage[stage] = self.by_stage.get(stage, 0.0) + usd
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(canon({"t": round(time.time()), "stage": stage, "provider": provider, "model": model,
                                   "in": n_in, "out": n_out, "usd": round(usd, 6)}) + "\n")

    def hit(self) -> None:
        with self._lock:
            self.cache_hits += 1

    def summary(self) -> str:
        parts = ", ".join(f"{k} ${v:.4f}" for k, v in sorted(self.by_stage.items())) or "none"
        return f"{self.calls} paid call(s), {self.cache_hits} cache hit(s), ${self.spent:.4f} spent ({parts}); cap ${self.max_usd:.2f}"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def load_case_and_persona():
    from app.cases import load_case
    case = load_case(REPO / "cases", CASE_ID)
    return case, case.persona(PERSONA_ID)
