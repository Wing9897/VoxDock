"""Write-only / delete-only `.env` API key manager (keys are never returned to clients)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

from app.config import PROJECT_ROOT, Settings, reload_settings

ManagedKeyName = Literal["HYBRID_LLM_API_KEY", "GOOGLE_API_KEY", "STT_CLOUD_API_KEY"]

_ENV_PATH = PROJECT_ROOT / ".env"
_ENV_EXAMPLE_PATH = PROJECT_ROOT / ".env.example"


def _ensure_env_file() -> Path:
    if not _ENV_PATH.exists():
        if _ENV_EXAMPLE_PATH.exists():
            _ENV_PATH.write_text(_ENV_EXAMPLE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            _ENV_PATH.write_text("", encoding="utf-8")
    return _ENV_PATH


def is_key_configured(value: str) -> bool:
    v = value.strip()
    return bool(v) and not v.startswith("your-")


def resolve_cloud_llm_api_key(settings: Settings) -> str:
    """Resolve active cloud LLM API key (allowing GOOGLE_API_KEY fallback for Gemini)."""
    if is_key_configured(settings.hybrid_llm_api_key):
        return settings.hybrid_llm_api_key.strip()
    if settings.llm_provider == "gemini" and is_key_configured(settings.google_api_key):
        return settings.google_api_key.strip()
    return ""


def resolve_cloud_stt_api_key(settings: Settings) -> str:
    """Resolve active cloud STT API key (allowing HYBRID_LLM_API_KEY reuse for OpenAI)."""
    if is_key_configured(settings.stt_cloud_api_key):
        return settings.stt_cloud_api_key.strip()
    if (
        settings.stt_provider == "openai"
        and settings.llm_provider == "openai"
        and is_key_configured(settings.hybrid_llm_api_key)
    ):
        return settings.hybrid_llm_api_key.strip()
    return ""


def get_keys_status() -> dict[ManagedKeyName, dict[str, bool]]:
    """Return ONLY boolean configured status — never return key values or previews."""
    settings = reload_settings()
    return {
        "HYBRID_LLM_API_KEY": {"configured": is_key_configured(settings.hybrid_llm_api_key)},
        "GOOGLE_API_KEY": {"configured": is_key_configured(settings.google_api_key)},
        "STT_CLOUD_API_KEY": {"configured": is_key_configured(settings.stt_cloud_api_key)},
    }


def _update_env_var(key_name: ManagedKeyName, new_value: str) -> None:
    env_file = _ensure_env_file()
    lines = env_file.read_text(encoding="utf-8").splitlines()
    pattern = re.compile(rf"^\s*{re.escape(key_name)}\s*=.*$")

    replaced = False
    updated_lines: list[str] = []
    for line in lines:
        if pattern.match(line):
            if not replaced:
                updated_lines.append(f"{key_name}={new_value}")
                replaced = True
        else:
            updated_lines.append(line)

    if not replaced:
        if updated_lines and updated_lines[-1] != "":
            updated_lines.append("")
        updated_lines.append(f"{key_name}={new_value}")

    env_file.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
    os.environ[key_name] = new_value
    reload_settings()


def set_managed_key(key_name: ManagedKeyName, raw_value: str) -> None:
    """Set a key only if it is currently not configured (delete-then-add policy)."""
    cleaned = raw_value.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")

    status = get_keys_status()
    if status[key_name]["configured"]:
        raise FileExistsError(
            f"{key_name} is already configured. Delete it first before adding a new one."
        )

    _update_env_var(key_name, cleaned)


def update_env_settings(updates: dict[str, str]) -> None:
    """Persist non-secret configuration parameters to `.env` and reload settings."""
    if not updates:
        return
    env_file = _ensure_env_file()
    lines = env_file.read_text(encoding="utf-8").splitlines()
    remaining = {k.strip(): str(v).strip() for k, v in updates.items()}

    updated_lines: list[str] = []
    for line in lines:
        matched_key = None
        for key_name in remaining:
            if re.match(rf"^\s*{re.escape(key_name)}\s*=.*$", line):
                matched_key = key_name
                break
        if matched_key is not None:
            val = remaining.pop(matched_key)
            updated_lines.append(f"{matched_key}={val}")
            os.environ[matched_key] = val
        else:
            updated_lines.append(line)

    if remaining:
        if updated_lines and updated_lines[-1] != "":
            updated_lines.append("")
        for key_name, val in remaining.items():
            updated_lines.append(f"{key_name}={val}")
            os.environ[key_name] = val

    env_file.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
    reload_settings()


def delete_managed_key(key_name: ManagedKeyName) -> None:
    """Clear a managed API key from `.env` and current process environment."""
    _update_env_var(key_name, "")
