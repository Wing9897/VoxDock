"""Persistent scheduled event & nagging-reminder store (`backend/logs/events.json`)."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

EventStatus = Literal["pending", "reminding", "unacknowledged", "completed"]


class ReminderEvent(BaseModel):
    id: str
    title: str
    trigger_at: str  # ISO local datetime
    next_attempt_at: str  # ISO local datetime
    status: EventStatus = "pending"
    retry_interval_sec: int = 15
    max_retries: int = 3
    attempts: int = 0
    created_at: str = ""
    last_reminded_at: str = ""
    completed_at: str = ""


class EventStore:
    """Stores, polls, retries, and completes scheduled voice events in JSON."""

    def __init__(self, log_dir: Path) -> None:
        self._log_dir = log_dir
        self._file = log_dir / "events.json"

    def _read_raw(self) -> list[dict[str, Any]]:
        if not self._file.exists():
            return []
        try:
            data = json.loads(self._file.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _write_raw(self, items: list[dict[str, Any]]) -> None:
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._file.write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def create_event(
        self,
        *,
        title: str,
        trigger_at: dt.datetime,
        retry_interval_sec: int = 15,
        max_retries: int = 3,
    ) -> ReminderEvent:
        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        trig_iso = trigger_at.replace(microsecond=0).isoformat(timespec="seconds")
        ev = ReminderEvent(
            id=uuid.uuid4().hex[:8],
            title=title.strip() or "Reminder",
            trigger_at=trig_iso,
            next_attempt_at=trig_iso,
            status="pending",
            retry_interval_sec=max(5, int(retry_interval_sec)),
            max_retries=max(1, int(max_retries)),
            attempts=0,
            created_at=now_iso,
        )
        items = self._read_raw()
        items.append(ev.model_dump())
        self._write_raw(items[-200:])
        return ev

    def list_events(self, filter_mode: str = "unfinished") -> list[ReminderEvent]:
        """Return events filtered by `unfinished` | `completed` | `all`."""
        result: list[ReminderEvent] = []
        for raw in self._read_raw():
            try:
                ev = ReminderEvent(**raw)
            except Exception:
                continue
            if filter_mode == "unfinished" and ev.status == "completed":
                continue
            if filter_mode == "completed" and ev.status != "completed":
                continue
            result.append(ev)
        result.sort(key=lambda e: e.trigger_at)
        return result

    def pop_due_event(self, now: dt.datetime | None = None) -> ReminderEvent | None:
        """Return one due `pending`/`reminding` event and advance its retry/unacknowledged state."""
        cur = now or dt.datetime.now()
        items = self._read_raw()
        changed = False
        due_event: ReminderEvent | None = None

        for idx, raw in enumerate(items):
            status = raw.get("status", "pending")
            if status not in ("pending", "reminding"):
                continue
            try:
                next_at = dt.datetime.fromisoformat(str(raw.get("next_attempt_at", "")))
            except ValueError:
                continue
            if cur < next_at:
                continue

            attempts = int(raw.get("attempts", 0)) + 1
            max_retries = max(1, int(raw.get("max_retries", 3)))
            interval = max(5, int(raw.get("retry_interval_sec", 15)))

            raw["attempts"] = attempts
            raw["last_reminded_at"] = cur.replace(microsecond=0).isoformat(timespec="seconds")
            if attempts >= max_retries:
                # Keep marked unfinished (`unacknowledged`) so AI can still report it later
                raw["status"] = "unacknowledged"
            else:
                raw["status"] = "reminding"
                raw["next_attempt_at"] = (
                    (cur + dt.timedelta(seconds=interval))
                    .replace(microsecond=0)
                    .isoformat(timespec="seconds")
                )
            items[idx] = raw
            changed = True
            due_event = ReminderEvent(**raw)
            break

        if changed:
            self._write_raw(items)
        return due_event

    def complete_event(self, query_or_id: str = "") -> list[ReminderEvent]:
        """Mark matching unfinished event(s) completed; if empty, completes active reminding event(s)."""
        q = query_or_id.strip().lower()
        items = self._read_raw()
        now_iso = dt.datetime.now().replace(microsecond=0).isoformat(timespec="seconds")
        completed: list[ReminderEvent] = []

        # Pass 1: exact ID or title substring match among unfinished events
        for idx, raw in enumerate(items):
            if raw.get("status") == "completed":
                continue
            ev_id = str(raw.get("id", "")).lower()
            title = str(raw.get("title", "")).lower()
            if q and (q == ev_id or q in title):
                raw["status"] = "completed"
                raw["completed_at"] = now_iso
                items[idx] = raw
                completed.append(ReminderEvent(**raw))

        # Pass 2: if no query given (e.g. "I already took it"), complete currently reminding / unacknowledged event
        if not completed and not q:
            for idx, raw in enumerate(items):
                if raw.get("status") in ("reminding", "unacknowledged"):
                    raw["status"] = "completed"
                    raw["completed_at"] = now_iso
                    items[idx] = raw
                    completed.append(ReminderEvent(**raw))
                    break

        if completed:
            self._write_raw(items)
        return completed

    def delete_event(self, query_or_id: str = "") -> list[ReminderEvent]:
        """Delete matching event(s) by ID or title keyword; if empty, deletes the latest unfinished event."""
        q = query_or_id.strip().lower()
        items = self._read_raw()
        deleted: list[ReminderEvent] = []
        kept: list[dict[str, Any]] = []

        if q:
            for raw in items:
                ev_id = str(raw.get("id", "")).lower()
                title = str(raw.get("title", "")).lower()
                if q == ev_id or q in title:
                    deleted.append(ReminderEvent(**raw))
                else:
                    kept.append(raw)
        else:
            # Remove the most recently added unfinished event (or last item if none unfinished)
            target_idx = -1
            for idx in range(len(items) - 1, -1, -1):
                if items[idx].get("status") != "completed":
                    target_idx = idx
                    break
            if target_idx == -1 and items:
                target_idx = len(items) - 1
            for idx, raw in enumerate(items):
                if idx == target_idx:
                    deleted.append(ReminderEvent(**raw))
                else:
                    kept.append(raw)

        if deleted:
            self._write_raw(kept)
        return deleted
