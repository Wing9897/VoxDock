"""Async Markdown Mistake Logger for `backend/logs/mistakes_YYYY-MM-DD.md`."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel


class MistakeEntry(BaseModel):
    id: str
    date: str
    timestamp: str
    mode: str = "modular"
    category: str = "grammar"
    original: str
    corrected: str
    explanation: str


class MistakeLogger:
    """Appends structured English mistake notes to daily Markdown files."""

    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir
        self._lock = asyncio.Lock()

    @staticmethod
    def _sanitize_line(text: str) -> str:
        return " ".join(text.strip().splitlines()).strip()

    async def log_mistake(
        self,
        *,
        original: str,
        corrected: str,
        explanation: str,
        mode: str = "modular",
        category: str = "grammar",
    ) -> MistakeEntry:
        """Asynchronously append a single correction to today's Markdown log."""
        now = datetime.now()
        date_str = now.strftime("%Y-%m-%d")
        time_str = now.strftime("%H:%M:%S")

        entry = MistakeEntry(
            id=uuid.uuid4().hex[:10],
            date=date_str,
            timestamp=time_str,
            mode=mode.strip() or "modular",
            category=category.strip().lower() or "grammar",
            original=self._sanitize_line(original),
            corrected=self._sanitize_line(corrected),
            explanation=self._sanitize_line(explanation),
        )

        block = (
            f"\n## [{entry.timestamp}] ({entry.mode} | {entry.category}) <!-- id:{entry.id} -->\n"
            f"- **Original:** {entry.original}\n"
            f"- **Corrected:** {entry.corrected}\n"
            f"- **Explanation:** {entry.explanation}\n"
        )

        async with self._lock:
            await asyncio.to_thread(self._append_block_sync, date_str, block)

        return entry

    def _append_block_sync(self, date_str: str, block: str) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        target = self.log_dir / f"mistakes_{date_str}.md"
        is_new = not target.exists() or target.stat().st_size == 0
        with target.open("a", encoding="utf-8") as fh:
            if is_new:
                fh.write(f"# English Tutor Mistake Log — {date_str}\n")
            fh.write(block)
