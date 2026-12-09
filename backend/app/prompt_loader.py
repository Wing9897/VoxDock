"""Pure System Prompt loader reading `backend/prompts/*.md` (zero code coupling)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.config import BACKEND_DIR

PROMPTS_DIR = BACKEND_DIR / "prompts"


@dataclass(frozen=True)
class PromptProfile:
    id: str
    name: str
    icon: str
    description: str
    greeting: str
    body: str
    default_plugins: tuple[str, ...] = ()
    exclude_plugins: tuple[str, ...] = ()
    tts_voice: str = ""
    tts_speed: float | None = None
    temperature: float | None = None
    stt_prompt: str = ""
    wake_names: tuple[str, ...] = ()


def _parse_csv(raw: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _parse_optional_float(raw: str) -> float | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_prompt_file(path: Path) -> PromptProfile:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = raw.strip()

    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            header, content = parts[1], parts[2]
            for line in header.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip()
            body = content.strip()

    pid = meta.get("id") or path.stem
    return PromptProfile(
        id=pid,
        name=meta.get("name") or pid,
        icon=meta.get("icon") or "💬",
        description=meta.get("description") or "",
        greeting=meta.get("greeting") or "Greet the user warmly in one short spoken sentence.",
        body=body,
        default_plugins=_parse_csv(meta.get("default_plugins", "")),
        exclude_plugins=_parse_csv(meta.get("exclude_plugins", "")),
        tts_voice=meta.get("tts_voice", "").strip(),
        tts_speed=_parse_optional_float(meta.get("tts_speed", "")),
        temperature=_parse_optional_float(meta.get("temperature", "")),
        stt_prompt=meta.get("stt_prompt", "").strip(),
        wake_names=_parse_csv(meta.get("wake_names", "")),
    )


def list_prompt_profiles(prompts_dir: Path | None = None) -> list[PromptProfile]:
    target = prompts_dir or PROMPTS_DIR
    if not target.exists():
        return []
    return [_parse_prompt_file(p) for p in sorted(target.glob("*.md"))]


def get_prompt_profile(prompt_id: str, prompts_dir: Path | None = None) -> PromptProfile | None:
    profiles = list_prompt_profiles(prompts_dir)
    for prof in profiles:
        if prof.id == prompt_id:
            return prof
    return profiles[0] if profiles else None
