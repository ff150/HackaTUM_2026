"""Settings, read once from the environment (backend/.env).

Every knob the team may want to turn lives here; see backend/.env.example for the
documented list. Tests build Settings(...) directly instead of reading the env.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent

MODES = ("prompt", "controller")  # prompt = M0 baseline (option A), controller = M1 (option B)
TRANSPORTS = ("sideband", "relay")
DELIVERIES = ("item", "instructions")
# live = one WebRTC call with the Realtime model (streams, with optional voice interruptions);
# turn = the browser records each question, the server transcribes it and returns the reply as audio
PIPELINES = ("live", "turn")


def _list(value: str) -> tuple[str, ...]:
    return tuple(v.strip() for v in value.split(",") if v.strip())


def _choice(name: str, value: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{name}={value!r} is not one of {', '.join(allowed)}")
    return value


@dataclass(frozen=True)
class Settings:
    openai_api_key: str = ""
    pitch_openai_api_key: str = ""
    budget_phase: str = "prototype"
    budget_opening_usd: str = "0"
    openai_base_url: str = "https://api.openai.com"
    openai_ws_url: str = "wss://api.openai.com/v1/realtime"
    realtime_model: str = "gpt-realtime-2.1-mini"
    # Tried in order; the first one the API accepts is used (and logged).
    transcribe_models: tuple[str, ...] = ("gpt-realtime-whisper", "gpt-transcribe", "gpt-4o-mini-transcribe")
    transcribe_language: str = "en"  # empty: let the model detect the language
    voice: str = ""  # empty: use the persona's voice from the case file
    answer_engine: bool = False  # ANSWER_ENGINE=1: approved answers from the vector bank (spoken with TTS) before the text model
    engine_qdrant_path: str = ""  # empty: backend/vector-retrival/.qdrant_data
    tts_model: str = "gpt-4o-mini-tts"  # speaks bank answers (turn pipeline)
    fallback_model: str = "gpt-4.1-mini"  # turn pipeline: answers what the bank cannot (needs a price in text_llm.RATES)
    tts_cache: bool = True  # TTS_CACHE=0 turns the spoken-answer cache off
    tts_cache_dir: Path | None = None  # empty: <LOG_DIR>/tts_cache
    tts_warmup: bool = False  # TTS_WARMUP=1: cache Margaret Ellis's bank audio at startup (bills missing clips)
    vad_threshold: float = 0.8
    vad_prefix_ms: int = 300
    vad_silence_ms: int = 900  # pause that ends the student's question; 500 cut students off mid-sentence
    live_interrupt_response: bool = True
    voice_pipeline: str = "live"  # the default in the picker
    allowed_pipelines: tuple[str, ...] = PIPELINES
    disclosure_mode: str = "controller"
    allowed_modes: tuple[str, ...] = MODES  # demo: "controller" only (baseline shows the case in dev tools)
    controller_transport: str = "sideband"
    unlock_delivery: str = "item"
    watchdog_ms: int = 3000  # browser sends its own response.create if the controller is silent this long
    noise_reduction: str = ""  # "" (off) | "near_field" (headset) | "far_field" (laptop mic)
    access_code: str = ""  # if set, starting a session needs this code (public staging URL)
    require_access_code: bool = False  # public server: refuse sessions until ACCESS_CODE is set
    feedback_llm: bool = True  # the LLM coach on the feedback screen; FEEDBACK_LLM=0 switches it off
    feedback_model: str = "gpt-5-mini"  # text model for the coach (Responses API)
    max_session_minutes: int = 20  # the browser hangs up after this long (cost cap)
    idle_stop_minutes: int = 4  # ... or after this long without anything the student said
    default_case: str = "cough_and_fever"
    # Cases offered in the UI (Daniel Reyes, Margaret Ellis); the rest have no answer bank yet.
    # SHOWN_CASES=all offers every case file.
    shown_cases: tuple[str, ...] = ("burning_chest_after_meals", "cough_and_fever")
    cases_dir: Path = field(default_factory=lambda: REPO_DIR / "cases")
    log_dir: Path = field(default_factory=lambda: REPO_DIR / "logs")
    cors_origins: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _choice("BUDGET_PHASE", self.budget_phase, ("prototype", "pitch"))
        try:
            opening = Decimal(self.budget_opening_usd)
            if not opening.is_finite() or opening < 0 or opening > 30:
                raise ValueError("BUDGET_OPENING_USD must be between 0 and 30")
        except InvalidOperation as e:
            raise ValueError("BUDGET_OPENING_USD must be a dollar amount") from e
        if self.pitch_openai_api_key and self.pitch_openai_api_key == self.openai_api_key:
            raise ValueError("The pitch and prototype need distinct OpenAI keys")
        for p in self.allowed_pipelines:
            _choice("ALLOWED_PIPELINES", p, PIPELINES)
        if self.voice_pipeline not in self.allowed_pipelines:
            raise ValueError(f"VOICE_PIPELINE={self.voice_pipeline!r} must be one of ALLOWED_PIPELINES")
        _choice("DISCLOSURE_MODE", self.disclosure_mode, MODES)
        for m in self.allowed_modes:
            _choice("ALLOWED_MODES", m, MODES)
        if self.disclosure_mode not in self.allowed_modes:
            raise ValueError(f"DISCLOSURE_MODE={self.disclosure_mode!r} must be one of ALLOWED_MODES")
        _choice("CONTROLLER_TRANSPORT", self.controller_transport, TRANSPORTS)
        _choice("UNLOCK_DELIVERY", self.unlock_delivery, DELIVERIES)
        if not self.transcribe_models:
            raise ValueError("TRANSCRIBE_MODELS must list at least one model")
        if not 0 <= self.vad_threshold <= 1 or not 0 <= self.vad_prefix_ms < 30_000 or not 100 <= self.vad_silence_ms < 30_000:
            raise ValueError("Invalid VAD threshold, prefix, or silence duration")
        _choice("NOISE_REDUCTION", self.noise_reduction, ("", "near_field", "far_field"))

    @classmethod
    def from_env(cls, env_file: Path | None = BACKEND_DIR / ".env") -> "Settings":
        if env_file is not None:
            load_dotenv(env_file)
        e = os.environ
        d = cls()

        def path(name: str, default: Path) -> Path:
            raw = e.get(name)
            if not raw:
                return default
            p = Path(raw)
            return p if p.is_absolute() else (BACKEND_DIR / p).resolve()

        return cls(
            openai_api_key=e.get("OPENAI_API_KEY", "").strip(),
            pitch_openai_api_key=e.get("PITCH_OPENAI_API_KEY", "").strip(),
            budget_phase=e.get("BUDGET_PHASE", d.budget_phase),
            budget_opening_usd=e.get("BUDGET_OPENING_USD", d.budget_opening_usd),
            openai_base_url=e.get("OPENAI_BASE_URL", d.openai_base_url).rstrip("/"),
            openai_ws_url=e.get("OPENAI_WS_URL", d.openai_ws_url),
            realtime_model=e.get("REALTIME_MODEL", d.realtime_model),
            transcribe_models=_list(e["TRANSCRIBE_MODELS"]) if e.get("TRANSCRIBE_MODELS") else d.transcribe_models,
            transcribe_language=e.get("TRANSCRIBE_LANGUAGE", d.transcribe_language),
            voice=e.get("VOICE", d.voice),
            answer_engine=e.get("ANSWER_ENGINE", "0").strip() == "1",
            engine_qdrant_path=e.get("ENGINE_QDRANT_PATH", d.engine_qdrant_path),
            tts_model=e.get("TTS_MODEL", d.tts_model),
            fallback_model=e.get("FALLBACK_MODEL", d.fallback_model),
            tts_cache=e.get("TTS_CACHE", "1").strip() != "0",
            tts_cache_dir=path("TTS_CACHE_DIR", d.tts_cache_dir) if e.get("TTS_CACHE_DIR") else None,
            tts_warmup=e.get("TTS_WARMUP", "0").strip() == "1",
            vad_threshold=float(e.get("VAD_THRESHOLD", d.vad_threshold)),
            vad_prefix_ms=int(e.get("VAD_PREFIX_MS", d.vad_prefix_ms)),
            vad_silence_ms=int(e.get("VAD_SILENCE_MS", d.vad_silence_ms)),
            live_interrupt_response=e.get("LIVE_INTERRUPT_RESPONSE", "1").strip() != "0",
            voice_pipeline=e.get("VOICE_PIPELINE", d.voice_pipeline),
            allowed_pipelines=_list(e["ALLOWED_PIPELINES"]) if e.get("ALLOWED_PIPELINES") else d.allowed_pipelines,
            disclosure_mode=e.get("DISCLOSURE_MODE", d.disclosure_mode),
            allowed_modes=_list(e["ALLOWED_MODES"]) if e.get("ALLOWED_MODES") else d.allowed_modes,
            controller_transport=e.get("CONTROLLER_TRANSPORT", d.controller_transport),
            unlock_delivery=e.get("UNLOCK_DELIVERY", d.unlock_delivery),
            watchdog_ms=int(e.get("WATCHDOG_MS", d.watchdog_ms)),
            noise_reduction=e.get("NOISE_REDUCTION", d.noise_reduction),
            access_code=e.get("ACCESS_CODE", d.access_code),
            require_access_code=e.get("REQUIRE_ACCESS_CODE", "0").strip() == "1",
            feedback_llm=e.get("FEEDBACK_LLM", "1").strip() != "0",
            feedback_model=e.get("FEEDBACK_MODEL", d.feedback_model),
            max_session_minutes=int(e.get("MAX_SESSION_MINUTES", d.max_session_minutes)),
            idle_stop_minutes=int(e.get("IDLE_STOP_MINUTES", d.idle_stop_minutes)),
            default_case=e.get("DEFAULT_CASE", d.default_case),
            shown_cases=d.shown_cases if "SHOWN_CASES" not in e else (() if e["SHOWN_CASES"] == "all" else _list(e["SHOWN_CASES"])),
            cases_dir=path("CASES_DIR", d.cases_dir),
            log_dir=path("LOG_DIR", d.log_dir),
            cors_origins=_list(e.get("CORS_ORIGINS", "")),
        )

    @property
    def budget_api_key(self) -> str:
        return self.pitch_openai_api_key if self.budget_phase == "pitch" else self.openai_api_key
