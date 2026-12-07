"""Plugin: Safe Windows Desktop Agent Tools (Clipboard, Browser, Apps, Notes, Time)."""

from __future__ import annotations

import asyncio
import datetime as dt
import os
import subprocess
import sys
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

from app.config import TutorMode
from app.plugin_manager import BasePlugin, PluginContext, ToolExecutionResult

_SAFE_APPS: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "paint": ["mspaint.exe"],
    "settings": ["cmd", "/c", "start", "ms-settings:"],
    "chrome": ["cmd", "/c", "start", "chrome"],
    "edge": ["cmd", "/c", "start", "msedge"],
    "vscode": ["cmd", "/c", "code"],
    "spotify": ["cmd", "/c", "start", "spotify:"],
    "discord": ["cmd", "/c", "start", "discord:"],
}


def _read_windows_clipboard_sync() -> str:
    if sys.platform != "win32":
        return "(Clipboard reading is only supported on Windows.)"
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
            timeout=3,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        text = out.strip()
        return text[:1500] if text else "(Clipboard is empty.)"
    except Exception as exc:
        return f"(Failed to read clipboard: {exc})"


def _save_note_sync(log_dir: Path, title: str, content: str) -> str:
    log_dir.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now()
    note_file = log_dir / f"notes_{now.strftime('%Y-%m-%d')}.md"
    is_new = not note_file.exists() or note_file.stat().st_size == 0
    entry = f"\n## [{now.strftime('%H:%M:%S')}] {title.strip() or 'Quick Note'}\n{content.strip()}\n"
    with note_file.open("a", encoding="utf-8") as fh:
        if is_new:
            fh.write(f"# Voice Notes — {now.strftime('%Y-%m-%d')}\n")
        fh.write(entry)
    return f"Saved note to {note_file.name}"


class DesktopToolsPlugin(BasePlugin):
    id = "desktop_tools"
    name = "桌面 Agent 工具 (開網站、開 App、讀剪貼簿、記筆記、查時間)"
    icon = "🧰"
    description = "安全白名單桌面工具，讓語音 AI 可直接操作常用 Windows 功能。"

    def get_system_prompt(self, mode: TutorMode) -> str:
        del mode
        return """DESKTOP AGENT TOOLS:
- You have access to real desktop tools: `get_current_time`, `open_website`, `launch_app`, `read_clipboard`, and `save_quick_note`.
- Whenever the user asks you to check the time, open a website/search, launch an app, read/translate/proofread their clipboard, or save a quick note, call the appropriate tool immediately and give a brief spoken confirmation."""

    def get_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_current_time",
                    "description": "Get the current local date, day of week, and time.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "open_website",
                    "description": "Open a website URL or perform a Google search in the user's browser.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "url_or_query": {
                                "type": "string",
                                "description": "Full URL like https://youtube.com or a search query.",
                            }
                        },
                        "required": ["url_or_query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "launch_app",
                    "description": "Launch a common Windows desktop application.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "app_name": {
                                "type": "string",
                                "enum": list(_SAFE_APPS.keys()),
                            }
                        },
                        "required": ["app_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "read_clipboard",
                    "description": "Read text currently copied to the user's Windows clipboard.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "save_quick_note",
                    "description": "Save a dictated voice memo or quick note to today's Markdown notes file.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "content": {"type": "string"},
                        },
                        "required": ["title", "content"],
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
        if name == "get_current_time":
            val = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S (%A)")
            return ToolExecutionResult(text=val, ui_notice=f"🔧 Time: {val[11:16]}")

        if name == "open_website":
            raw = str(args.get("url_or_query", "")).strip()
            if not raw:
                return ToolExecutionResult(text="No URL or query provided.")
            if raw.startswith(("http://", "https://")):
                target = raw
            elif "." in raw and " " not in raw:
                target = f"https://{raw}"
            else:
                target = f"https://www.google.com/search?q={urllib.parse.quote_plus(raw)}"
            await asyncio.to_thread(webbrowser.open, target)
            return ToolExecutionResult(text=f"Opened {target}", ui_notice=f"🔧 Opened {raw[:20]}")

        if name == "launch_app":
            app_key = str(args.get("app_name", "")).strip().lower()
            cmd = _SAFE_APPS.get(app_key)
            if not cmd:
                return ToolExecutionResult(text=f"App '{app_key}' is not in the safe allowlist.")
            try:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
                return ToolExecutionResult(text=f"Launched {app_key}.", ui_notice=f"🔧 Launched {app_key}")
            except Exception as exc:
                return ToolExecutionResult(text=f"Failed to launch {app_key}: {exc}")

        if name == "read_clipboard":
            text = await asyncio.to_thread(_read_windows_clipboard_sync)
            return ToolExecutionResult(text=text, ui_notice="🔧 Read clipboard")

        if name == "save_quick_note":
            title = str(args.get("title", "Quick Note"))
            content = str(args.get("content", ""))
            msg = await asyncio.to_thread(
                _save_note_sync, ctx.settings.resolved_mistakes_dir, title, content
            )
            return ToolExecutionResult(text=msg, ui_notice="🔧 Saved note")

        return None


PLUGIN = DesktopToolsPlugin()
