"""Persistent conversation history store (`backend/logs/history.json`)."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class ChatMessageRecord(BaseModel):
    role: str  # "user" | "assistant"
    text: str
    timestamp: str


class ChatSessionRecord(BaseModel):
    id: str
    started_at: str
    persona: str = "tutor"
    mode: str = "modular"
    messages: list[ChatMessageRecord] = Field(default_factory=list)


class HistoryStore:
    """Stores, lists, and deletes voice conversation sessions cleanly in JSON."""

    def __init__(self, log_dir: Path) -> None:
        self._file = log_dir / "history.json"
        self._log_dir = log_dir

    def _read_all_raw(self) -> list[dict[str, Any]]:
        if not self._file.exists():
            return []
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_all_raw(self, items: list[dict[str, Any]]) -> None:
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._file.write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def create_session(self, *, persona: str, mode: str) -> str:
        session_id = uuid.uuid4().hex[:10]
        rec = ChatSessionRecord(
            id=session_id,
            started_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            persona=persona,
            mode=mode,
            messages=[],
        )
        items = self._read_all_raw()
        items.insert(0, rec.model_dump())
        self._write_all_raw(items[:100])
        return session_id

    def append_message(self, session_id: str, role: str, text: str) -> None:
        cleaned = text.strip()
        if not cleaned or not session_id:
            return
        items = self._read_all_raw()
        now = dt.datetime.now().strftime("%H:%M:%S")
        for item in items:
            if item.get("id") == session_id:
                item.setdefault("messages", []).append(
                    {"role": role, "text": cleaned, "timestamp": now}
                )
                self._write_all_raw(items)
                return

    @staticmethod
    def _normalize_persona(persona: str) -> str:
        raw = persona.strip().lower()
        if raw == "tutor":
            return "english_tutor"
        if raw == "assistant":
            return "general_assistant"
        return persona.strip() or "english_tutor"

    def list_sessions(self, persona: str | None = None) -> list[ChatSessionRecord]:
        target = self._normalize_persona(persona) if persona else None
        result: list[ChatSessionRecord] = []
        for raw in self._read_all_raw():
            try:
                rec = ChatSessionRecord(**raw)
                if not rec.messages:
                    continue
                if target and self._normalize_persona(rec.persona) != target:
                    continue
                result.append(rec)
            except Exception:
                continue
        return result

    def delete_session(self, session_id: str) -> None:
        items = [it for it in self._read_all_raw() if it.get("id") != session_id]
        self._write_all_raw(items)

    def clear_all(self, persona: str | None = None) -> None:
        if not persona:
            self._write_all_raw([])
            return
        target = self._normalize_persona(persona)
        kept = [
            it
            for it in self._read_all_raw()
            if self._normalize_persona(str(it.get("persona", ""))) != target
        ]
        self._write_all_raw(kept)
