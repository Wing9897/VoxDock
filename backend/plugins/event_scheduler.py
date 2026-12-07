"""Plugin: Proactive Scheduled Event & Nagging Reminder Tools."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from app.config import TutorMode
from app.event_store import EventStore
from app.plugin_manager import BasePlugin, PluginContext, ToolExecutionResult

_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_REL_TIME_RE = re.compile(
    r"([零一二兩两三四五六七八九十\d]+)\s*(秒鐘|秒|分鐘|分|minutes?|mins?|seconds?|secs?|小時|個鐘|hours?|hrs?)\s*(?:後|之後|later|after)?\s*(?:提醒我|叫我|通知我|remind me to|remind me)?\s*(.+)?",
    re.IGNORECASE,
)
_AT_CLOCK_USER_RE = re.compile(
    r"(?:(\d{1,2})[:：點時](\d{1,2}|半)?)\s*(?:提醒我|叫我|通知我)?\s*(.+)",
    re.IGNORECASE,
)
_LIST_INTENT_RE = re.compile(r"(?:未做|未完成|有咩提醒|有什麼提醒|提醒清單|unfinished|pending reminders?|what reminders?)", re.IGNORECASE)
_DONE_INTENT_RE = re.compile(r"(?:已經|已|做完|食[咗左完]|吃[了完]|搞掂|completed|done|finished|took it|taken)", re.IGNORECASE)
_DELETE_INTENT_RE = re.compile(r"(?:刪除|刪走|取消|移除|唔使|不用|delete|cancel|remove)\s*(?:個|呢個|該|全部|所有)?\s*(?:提醒|事件|reminder|event)?", re.IGNORECASE)
_RESCHEDULE_INTENT_RE = re.compile(r"(?:改[為成去到]?|改時間|推遲|延後|reschedule|change\s+(?:time|to))", re.IGNORECASE)


def _parse_num(raw: str) -> int:
    s = raw.strip()
    if s.isdigit():
        return max(1, int(s))
    if s in _CN_DIGITS:
        return max(1, _CN_DIGITS[s])
    if s.startswith("十") and len(s) == 2 and s[1] in _CN_DIGITS:
        return 10 + _CN_DIGITS[s[1]]
    if len(s) == 2 and s[0] in _CN_DIGITS and s[1] == "十":
        return _CN_DIGITS[s[0]] * 10
    if len(s) == 3 and s[1] == "十" and s[0] in _CN_DIGITS and s[2] in _CN_DIGITS:
        return _CN_DIGITS[s[0]] * 10 + _CN_DIGITS[s[2]]
    return 1


def _parse_trigger_time(
    *,
    delay_seconds: Any = None,
    delay_minutes: Any = None,
    at_time: Any = None,
) -> dt.datetime:
    now = dt.datetime.now()
    if delay_seconds is not None and str(delay_seconds).strip() != "":
        sec = max(1, int(float(delay_seconds)))
        return now + dt.timedelta(seconds=sec)
    if delay_minutes is not None and str(delay_minutes).strip() != "":
        mins = max(0.05, float(delay_minutes))
        return now + dt.timedelta(seconds=round(mins * 60))

    raw_at = str(at_time or "").strip()
    if raw_at:
        m = _CLOCK_RE.match(raw_at)
        if m:
            hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
            target = now.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if target <= now:
                target += dt.timedelta(days=1)
            return target
        try:
            return dt.datetime.fromisoformat(raw_at)
        except ValueError:
            pass

    return now + dt.timedelta(minutes=1)


class EventSchedulerPlugin(BasePlugin):
    id = "event_scheduler"
    name = "排程事件與連續提醒 (定時叫人、未回應追問、查未完成)"
    icon = "⏰"
    description = "讓 AI 設定定時提醒（如食藥／開會），到時主動語音提醒並追問，直到你確認完成才標記結束。"

    def get_system_prompt(self, mode: TutorMode) -> str:
        del mode
        return (
            "SCHEDULED EVENTS & REMINDERS:\n"
            "- You have `schedule_event`, `list_events`, `complete_event`, and `delete_event` tools.\n"
            "- When the user asks to set a reminder, call `schedule_event`.\n"
            "- When the user asks to reschedule or change a reminder's time, call `delete_event` on the old one first, then `schedule_event` with the new time.\n"
            "- When the user asks to cancel/delete a reminder, call `delete_event`.\n"
            "- When the user asks what reminders or unfinished tasks exist, call `list_events`.\n"
            "- When the user confirms they finished a reminded task (e.g. '已經食咗藥', '做完啦', 'done'), "
            "call `complete_event` immediately."
        )

    def get_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "schedule_event",
                    "description": "Schedule a voice reminder event at a specific time or after a delay.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "title": {
                                "type": "string",
                                "description": "Short description of the event, e.g. '食藥' or 'Join meeting'.",
                            },
                            "delay_seconds": {
                                "type": "string",
                                "description": "Optional delay in seconds from now (e.g. '15').",
                            },
                            "delay_minutes": {
                                "type": "string",
                                "description": "Optional delay in minutes from now (e.g. '10').",
                            },
                            "at_time": {
                                "type": "string",
                                "description": "Optional clock time 'HH:MM' or ISO datetime.",
                            },
                            "retry_interval_sec": {
                                "type": "string",
                                "description": "Seconds between follow-up nags if unanswered (default '15').",
                            },
                            "max_retries": {
                                "type": "string",
                                "description": "Max voice reminder attempts per cycle (default '3').",
                            },
                        },
                        "required": ["title"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_events",
                    "description": "List scheduled or unfinished reminder events.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "filter_mode": {
                                "type": "string",
                                "enum": ["unfinished", "completed", "all"],
                            }
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "complete_event",
                    "description": "Mark a reminder event as completed once the user confirms they did it.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query_or_id": {
                                "type": "string",
                                "description": "Event ID or title keyword; leave empty to complete the active reminder.",
                            }
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "delete_event",
                    "description": "Delete/cancel a scheduled reminder event (use before schedule_event when rescheduling).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query_or_id": {
                                "type": "string",
                                "description": "Event ID or title keyword; leave empty to delete the latest unfinished event.",
                            }
                        },
                    },
                },
            },
        ]

    async def execute_tool(
        self,
        name: str,
        args: dict[str, Any],
        ctx: PluginContext,
    ) -> ToolExecutionResult | None:
        store = EventStore(ctx.settings.resolved_mistakes_dir)

        if name == "schedule_event":
            title = str(args.get("title", "")).strip() or "Reminder"
            trig = _parse_trigger_time(
                delay_seconds=args.get("delay_seconds"),
                delay_minutes=args.get("delay_minutes"),
                at_time=args.get("at_time"),
            )
            interval = int(float(args.get("retry_interval_sec") or 15))
            retries = int(float(args.get("max_retries") or 3))
            ev = store.create_event(
                title=title,
                trigger_at=trig,
                retry_interval_sec=interval,
                max_retries=retries,
            )
            time_str = trig.strftime("%H:%M:%S")
            ctx.push_ui_card(
                "events",
                f"⏰ 已設定提醒 · {time_str}",
                f"{ev.title} (每 {ev.retry_interval_sec}s 追問，最多 {ev.max_retries} 次)",
                accent="#fbbf24",
            )
            return ToolExecutionResult(
                text=f"Scheduled event #{ev.id} '{ev.title}' at {ev.trigger_at} (retry every {ev.retry_interval_sec}s, up to {ev.max_retries} times).",
                ui_notice=f"⏰ {ev.title[:16]} @ {time_str}",
            )

        if name == "list_events":
            mode = str(args.get("filter_mode") or "unfinished")
            events = store.list_events(filter_mode=mode)
            if not events:
                return ToolExecutionResult(text=f"No {mode} events found.")
            lines = [
                f"- #{e.id} [{e.status}] {e.title} @ {e.trigger_at} (reminded {e.attempts}/{e.max_retries}x)"
                for e in events
            ]
            ctx.push_ui_card(
                "events",
                f"⏰ 未完成事件 ({len(events)})",
                "\n".join(f"• {e.title} ({e.status})" for e in events[:4]),
                accent="#38bdf8",
            )
            return ToolExecutionResult(text="Events:\n" + "\n".join(lines))

        if name == "complete_event":
            query = str(args.get("query_or_id", "")).strip()
            done = store.complete_event(query)
            if not done:
                return ToolExecutionResult(text="No matching unfinished event found to complete.")
            titles = ", ".join(e.title for e in done)
            ctx.push_ui_card(
                "events",
                "✅ 已完成事件",
                titles,
                accent="#34d399",
            )
            return ToolExecutionResult(
                text=f"Marked completed: {titles}",
                ui_notice=f"✅ 已完成: {titles[:18]}",
            )

        if name == "delete_event":
            query = str(args.get("query_or_id", "")).strip()
            removed = store.delete_event(query)
            if not removed:
                return ToolExecutionResult(text="No matching event found to delete.")
            titles = ", ".join(e.title for e in removed)
            ctx.push_ui_card("events", "🗑️ 已刪除提醒", titles, accent="#94a3b8")
            return ToolExecutionResult(
                text=f"Deleted event(s): {titles}",
                ui_notice=f"🗑️ 已刪除: {titles[:18]}",
            )

        return None

    async def on_user_message(
        self,
        user_text: str,
        ctx: PluginContext,
    ) -> str | None:
        """Deterministic fallback for models without native Tool Calling (e.g. gemma3:4b)."""
        if ctx.supports_tools:
            return None

        text = user_text.strip()
        if not text:
            return None
        store = EventStore(ctx.settings.resolved_mistakes_dir)

        # 1. Check completion intent first when an active/unacknowledged reminder exists
        if _DONE_INTENT_RE.search(text):
            active = [e for e in store.list_events("unfinished") if e.status in ("reminding", "unacknowledged")]
            if active:
                done = store.complete_event("")
                if done:
                    titles = ", ".join(e.title for e in done)
                    ctx.push_ui_card("events", "✅ 已完成事件", titles, accent="#34d399")
                    ctx.extra_turn_notes.append(
                        f"【系統已完成】已將「{titles}」標記為完成並停止提醒。請用用戶剛才的語言（預設廣東話／繁體中文）簡短回應。"
                    )
                    return f"✅ 已完成: {titles[:18]}"

        # 2. Check list unfinished events intent
        if _LIST_INTENT_RE.search(text):
            events = store.list_events("unfinished")
            if not events:
                ctx.extra_turn_notes.append(
                    "【系統查詢結果】目前沒有未完成的提醒事件。請用用戶剛才的語言（預設廣東話／繁體中文）簡短告知。"
                )
            else:
                summary = "；".join(f"{e.title} ({e.status}, {e.trigger_at})" for e in events)
                ctx.push_ui_card(
                    "events",
                    f"⏰ 未完成事件 ({len(events)})",
                    "\n".join(f"• {e.title} ({e.status})" for e in events[:4]),
                    accent="#38bdf8",
                )
                ctx.extra_turn_notes.append(
                    f"【系統查詢結果】未完成提醒：{summary}。請用用戶剛才的語言（預設廣東話／繁體中文）清楚匯報。"
                )
            return "⏰ 已查詢事件"

        # 2.5 Check pure delete/cancel intent (without setting a new time)
        has_new_time = bool(_REL_TIME_RE.search(text) or _AT_CLOCK_USER_RE.search(text))
        if _DELETE_INTENT_RE.search(text) and not has_new_time and any(k in text.lower() for k in ("提醒", "事件", "reminder", "event")):
            # Try matching any existing unfinished event title inside user's sentence
            matched_kw = ""
            for ev in store.list_events("unfinished"):
                if ev.title.lower() in text.lower():
                    matched_kw = ev.title
                    break
            removed = store.delete_event(matched_kw)
            if removed:
                titles = "、".join(e.title for e in removed)
                ctx.push_ui_card("events", "🗑️ 已刪除提醒", titles, accent="#94a3b8")
                ctx.extra_turn_notes.append(
                    f"【系統已完成】已刪除提醒「{titles}」。請用用戶剛才的語言（預設廣東話／繁體中文）簡短確認已取消。"
                )
                return f"🗑️ 已刪除: {titles[:18]}"
            ctx.extra_turn_notes.append(
                "【系統查詢結果】找不到符合的待辦提醒可以刪除。請用用戶剛才的語言簡短告知。"
            )
            return "🗑️ 無可刪除事件"

        # 3. Check relative or clock-time schedule (or reschedule) intent
        if any(k in text.lower() for k in ("提醒", "叫我", "通知", "remind", "改", "reschedule")):
            m_rel = _REL_TIME_RE.search(text)
            if m_rel:
                qty = _parse_num(m_rel.group(1))
                unit = m_rel.group(2).lower()
                if any(u in unit for u in ("秒", "sec")):
                    trig = dt.datetime.now() + dt.timedelta(seconds=qty)
                elif any(u in unit for u in ("分", "min")):
                    trig = dt.datetime.now() + dt.timedelta(minutes=qty)
                elif any(u in unit for u in ("時", "個鐘", "hour", "hr")):
                    trig = dt.datetime.now() + dt.timedelta(hours=qty)
                else:
                    trig = dt.datetime.now() + dt.timedelta(minutes=qty)
                return self._commit_fallback_schedule(
                    store=store,
                    ctx=ctx,
                    user_text=text,
                    raw_title=(m_rel.group(3) or "").strip(" 。，,.!?"),
                    trig=trig,
                    delay_hint=f"（{qty}{unit}後）",
                )

            m_clk = _AT_CLOCK_USER_RE.search(text)
            if m_clk:
                hh = min(23, max(0, int(m_clk.group(1))))
                mm_raw = m_clk.group(2)
                mm = 30 if mm_raw == "半" else min(59, int(mm_raw or 0))
                now = dt.datetime.now()
                trig = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                if trig <= now:
                    trig += dt.timedelta(days=1)
                return self._commit_fallback_schedule(
                    store=store,
                    ctx=ctx,
                    user_text=text,
                    raw_title=(m_clk.group(3) or "").strip(" 。，,.!?"),
                    trig=trig,
                )

        return None

    @staticmethod
    def _commit_fallback_schedule(
        *,
        store: EventStore,
        ctx: PluginContext,
        user_text: str,
        raw_title: str,
        trig: dt.datetime,
        delay_hint: str = "",
    ) -> str:
        """Shared helper for creating or rescheduling a reminder in tool-less fallback mode."""
        is_reschedule = bool(_RESCHEDULE_INTENT_RE.search(user_text))
        replaced_note = ""
        title = raw_title
        if is_reschedule:
            target_kw = next(
                (ex.title for ex in store.list_events("unfinished") if ex.title.lower() in user_text.lower()),
                "",
            )
            removed = store.delete_event(target_kw)
            if removed:
                if not title or title in ("提醒", "提醒事項", "提醒我", "reminder"):
                    title = removed[0].title
                replaced_note = f"（已先刪除舊提醒「{removed[0].title}」）"

        ev = store.create_event(title=title or "提醒事項", trigger_at=trig)
        t_str = trig.strftime("%H:%M:%S")
        ctx.push_ui_card(
            "events",
            f"⏰ 已{'改期' if is_reschedule else '設定'}提醒 · {t_str}",
            f"{ev.title} (每 {ev.retry_interval_sec}s 追問，最多 {ev.max_retries} 次)",
            accent="#fbbf24",
        )
        ctx.extra_turn_notes.append(
            f"【系統已完成設定】{replaced_note}提醒「{ev.title}」已設定於 {t_str} 準時觸發{delay_hint}。"
            "請直接用與用戶相同的語言（預設廣東話／繁體中文）簡短確認此時間。"
        )
        return f"⏰ {ev.title[:16]} @ {t_str}"


PLUGIN = EventSchedulerPlugin()
