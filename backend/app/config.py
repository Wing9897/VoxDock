"""Centralized configuration loader for the Dual-Mode AI English Tutor."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

TutorMode = Literal["modular", "gemini_live"]
STTProvider = Literal["local", "groq", "openai", "custom"]
LLMProvider = Literal["ollama", "gemini", "openai", "deepseek", "custom"]
TTSPriority = Literal["cloud_first", "local_first"]
UITheme = Literal["auto", "christmas", "midnight", "aurora", "sakura"]
UILanguage = Literal["zh-HK", "en"]

STT_PROVIDER_PRESETS: dict[STTProvider, dict[str, str]] = {
    "local": {
        "label": "本地 Whisper (CUDA / CPU · 免費離線)",
        "base_url": "",
        "default_model": "large-v3-turbo",
    },
    "groq": {
        "label": "Groq Whisper (雲端極速 · 免費額度高)",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "whisper-large-v3-turbo",
    },
    "openai": {
        "label": "OpenAI Transcribe (雲端高精度 gpt-4o-transcribe)",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-transcribe",
    },
    "custom": {
        "label": "自訂 OpenAI 相容 STT API",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "whisper-large-v3",
    },
}

LLM_PROVIDER_PRESETS: dict[LLMProvider, dict[str, str]] = {
    "ollama": {
        "label": "Ollama (本地免費)",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "gemma3:4b",
    },
    "gemini": {
        "label": "Google Gemini (雲端)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "gemini-2.5-flash",
    },
    "openai": {
        "label": "OpenAI / ChatGPT (雲端)",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
    },
    "deepseek": {
        "label": "DeepSeek (雲端)",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
    },
    "custom": {
        "label": "自訂 OpenAI 相容 API",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openai/gpt-4o-mini",
    },
}

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent

for _env_path in (PROJECT_ROOT / ".env", BACKEND_DIR / ".env"):
    if _env_path.exists():
        load_dotenv(_env_path, override=False)


def resolve_project_path(raw_path: str) -> Path:
    """Resolve a relative path against the project root."""
    p = Path(raw_path)
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Step 1: Mode & 3-Layer Extensions (`prompts/` + `plugins/` + `mcp/`)
    default_tutor_mode: TutorMode = Field(default="modular")
    active_persona_plugin: str = Field(default="english_tutor")
    enabled_tool_plugins: str = Field(default="bilingual_subtitle,desktop_tools,web_search,event_scheduler")
    enabled_mcp_servers: str = Field(default="")

    @field_validator("active_persona_plugin", mode="before")
    @classmethod
    def _migrate_legacy_persona(cls, value: str) -> str:
        raw = str(value).strip().lower()
        if raw == "tutor":
            return "english_tutor"
        if raw == "assistant":
            return "general_assistant"
        return str(value).strip() or "english_tutor"

    @field_validator("default_tutor_mode", mode="before")
    @classmethod
    def _migrate_legacy_mode(cls, value: str) -> str:
        # Seamlessly migrate legacy `local` / `hybrid` values in existing .env files
        if str(value).strip().lower() in ("local", "hybrid"):
            return "modular"
        return value

    # Conversation & Sliding Context Window (protects 8GB VRAM from KV-cache OOM)
    max_history_turns: int = Field(default=18, ge=4, le=50)

    # Turn-Taking, Silero VAD & Wake-Word Gate
    silence_timeout_sec: float = Field(default=1.25, ge=0.4, le=4.0)
    vad_threshold: float = Field(default=0.56, ge=0.15, le=0.90)
    barge_in_threshold: float = Field(default=0.65, ge=0.30, le=0.95)
    wake_word_enabled: bool = Field(default=False)
    wake_word_custom: str = Field(default="")
    wake_followup_sec: float = Field(default=15.0, ge=0.0, le=120.0)

    # Modular Stage 1: STT (Local faster-whisper or Cloud OpenAI/Groq)
    stt_provider: STTProvider = Field(default="local")
    stt_device: str = Field(default="cuda")  # cuda | cpu
    stt_model: str = Field(default="large-v3-turbo")
    stt_compute_type: str = Field(default="int8")  # int8 | float16
    stt_language: str = Field(default="")  # empty = auto-detect EN + ZH
    stt_cpu_threads: int = Field(default=4)
    stt_cloud_base_url: str = Field(default="https://api.groq.com/openai/v1")
    stt_cloud_api_key: str = Field(default="")
    stt_cloud_model: str = Field(default="whisper-large-v3-turbo")

    # Modular Stage 2: Dynamic LLM (Ollama / Gemini / OpenAI / DeepSeek / Custom)
    llm_provider: LLMProvider = Field(default="ollama")
    ollama_base_url: str = Field(default="http://127.0.0.1:11434/v1")
    ollama_model: str = Field(default="gemma3:4b")
    ollama_api_key: str = Field(default="ollama")

    hybrid_llm_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta/openai/"
    )
    hybrid_llm_api_key: str = Field(default="")
    hybrid_llm_model: str = Field(default="gemini-2.5-flash")

    # Modular Stage 3: Composable TTS (Cloud Edge-TTS + Local Kokoro-82M + Priority)
    tts_cloud_enabled: bool = Field(default=True)
    tts_local_enabled: bool = Field(default=True)
    tts_priority: TTSPriority = Field(default="cloud_first")  # cloud_first | local_first
    edge_tts_voice: str = Field(default="zh-HK-HiuGaaiNeural")
    tts_device: str = Field(default="cpu")  # cpu | cuda
    kokoro_model_path: str = Field(default="backend/models/kokoro-v1.0.onnx")
    kokoro_voices_path: str = Field(default="backend/models/voices-v1.0.bin")
    kokoro_voice: str = Field(default="af_heart")
    kokoro_speed: float = Field(default=1.0)

    # Mode 2: Independent Gemini Live Native Audio-to-Audio
    google_api_key: str = Field(default="")
    gemini_live_model: str = Field(default="gemini-4-live")
    gemini_live_voice: str = Field(default="Aoede")
    gemini_thinking_budget: int = Field(default=0)

    # Desktop Overlay Appearance
    ui_opacity: int = Field(default=92, ge=35, le=100)
    ui_theme: UITheme = Field(default="auto")
    ui_language: UILanguage = Field(default="zh-HK")

    # Mistake Logger
    mistakes_log_dir: str = Field(default="backend/logs")

    @property
    def enabled_tool_plugin_list(self) -> list[str]:
        return [p.strip() for p in self.enabled_tool_plugins.split(",") if p.strip()]

    @property
    def enabled_mcp_server_list(self) -> list[str]:
        return [s.strip() for s in self.enabled_mcp_servers.split(",") if s.strip()]

    @property
    def resolved_mistakes_dir(self) -> Path:
        return resolve_project_path(self.mistakes_log_dir)

    @property
    def resolved_kokoro_model_path(self) -> Path:
        return resolve_project_path(self.kokoro_model_path)

    @property
    def resolved_kokoro_voices_path(self) -> Path:
        return resolve_project_path(self.kokoro_voices_path)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reload_settings() -> Settings:
    """Reload `.env` from disk and clear cached Settings."""
    for env_path in (PROJECT_ROOT / ".env", BACKEND_DIR / ".env"):
        if env_path.exists():
            load_dotenv(env_path, override=True)
    get_settings.cache_clear()
    return get_settings()
