from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]  # backend/vector-retrival


class Settings(BaseSettings):
    """All settings can be overridden with environment variables prefixed PSIM_ (e.g. PSIM_GATE_THRESHOLD=0.7)."""

    model_config = SettingsConfigDict(env_prefix="PSIM_")

    # storage
    qdrant_url: str = "http://localhost:6333"
    qdrant_path: str = ""  # if set, use embedded local storage at this path instead of qdrant_url
    # models
    model_cache_dir: str = str(ROOT / "models/fastembed")  # dense + BM25 models; fastembed defaults to the OS temp dir, which gets cleared
    cross_encoder_dir: str = str(ROOT / "models/quora-distilroberta-base")
    calibrator_path: str = str(ROOT / "models/calibrator.joblib")
    # matching
    gate_threshold: float = 0.6  # raw gate score (calibrator is identity). Edge sets: zero bad hits for every gate >= 0.2, see scripts/match_review.py
    top_k: int = 5
    max_scored: int = 2  # safe candidates sent to the cross-encoder (latency lever)
    # fallback (Phase 5) and miss queue (Phase 6)
    fallback_timeout_s: float = 8.0  # per attempt, external LLM call
    fallback_retries: int = 1  # extra attempts after the first one fails or times out
    fallback_history_turns: int = 6  # recent_history length sent to the fallback (CLAUDE.md: 4-6)
    # said when the fallback layer is down: neutral, no clinical content, and never logged as a miss
    fallback_error_reply: str = "Sorry, could you say that again?"
    miss_log_path: str = str(ROOT / "review_out/misses.jsonl")
