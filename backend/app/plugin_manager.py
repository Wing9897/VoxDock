"""3-Layer Extension Orchestrator: System Prompts (`prompts/`) + Plugins (`plugins/`) + MCP (`mcp/`)."""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import BACKEND_DIR, Settings, TutorMode
from app.mcp_client import MCPHub
from app.prompt_loader import get_prompt_profile

logger = logging.getLogger("english-tutor.plugins")

PLUGINS_DIR = BACKEND_DIR / "plugins"


@dataclass
class UICard:
    """Lightweight extensible UI card that any Plugin can push into the floating overlay."""

    card_id: str
    title: str
    text: str
    accent: str = "#6366f1"


@dataclass
class PluginContext:
    settings: Settings
    mode_label: str
    on_ui_card: Callable[[UICard | str | None], None] | None = None
    supports_tools: bool = True
    extra_turn_notes: list[str] = field(default_factory=list)

    def push_ui_card(
        self,
        card_id: str,
        title: str,
        text: str,
        *,
        accent: str = "#6366f1",
    ) -> None:
        """Display or update a plugin card in the floating overlay (no Qt coupling)."""
        if self.on_ui_card is not None:
            self.on_ui_card(UICard(card_id=card_id, title=title, text=text, accent=accent))

    def clear_ui_card(self, card_id: str | None = None) -> None:
        """Remove a specific plugin card by ID, or clear all cards when `card_id` is None."""
        if self.on_ui_card is not None:
            self.on_ui_card(card_id)


@dataclass
class ToolExecutionResult:
    text: str
    ui_notice: str | None = None
    payload: Any | None = None


class BasePlugin:
    """Base contract for pure local Python Tool Plugins (`backend/plugins/*.py`)."""

    id: str = ""
    name: str = ""
    icon: str = "🧩"
    description: str = ""

    def get_system_prompt(self, mode: TutorMode) -> str:
        del mode
        return ""

    def get_tools(self) -> list[dict[str, Any]]:
        """Return OpenAI-format tool declarations (`{'type': 'function', 'function': ...}`)."""
        return []

    async def execute_tool(
        self,
        name: str,
        args: dict[str, Any],
        ctx: PluginContext,
    ) -> ToolExecutionResult | None:
        """Handle a tool call owned by this plugin, or return None if unhandled."""
        del name, args, ctx
        return None

    async def on_user_message(
        self,
        user_text: str,
        ctx: PluginContext,
    ) -> str | None:
        """Optional lifecycle hook fired when user speech/text arrives; may return a brief UI notice."""
        del user_text, ctx
        return None

    async def on_assistant_reply(
        self,
        reply_text: str,
        ctx: PluginContext,
    ) -> str | None:
        """Optional async post-reply hook returning a dimmed UI subtitle (never spoken by TTS)."""
        del reply_text, ctx
        return None

    async def on_assistant_reply_stream(
        self,
        reply_text: str,
        ctx: PluginContext,
    ) -> AsyncIterator[str]:
        """Optional streaming post-reply hook yielding cumulative subtitle text as it arrives."""
        note = await self.on_assistant_reply(reply_text, ctx)
        if note and note.strip():
            yield note.strip()

    async def on_turn_complete(
        self,
        user_text: str | None,
        reply_text: str,
        ctx: PluginContext,
    ) -> None:
        """Optional background lifecycle hook fired after a full user->assistant turn completes."""
        del user_text, reply_text, ctx


def openai_tools_to_gemini(openai_tools: list[dict[str, Any]]) -> list[Any]:
    """Convert OpenAI-format tool schemas into google-genai Tool declarations."""
    if not openai_tools:
        return []
    from google.genai import types

    decls: list[Any] = []
    for item in openai_tools:
        fn = item["function"]
        params = fn.get("parameters", {})
        props = {
            p_name: types.Schema(
                type=types.Type.STRING,
                description=p_spec.get("description", ""),
            )
            for p_name, p_spec in params.get("properties", {}).items()
        }
        decls.append(
            types.FunctionDeclaration(
                name=fn["name"],
                description=fn.get("description", ""),
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties=props,
                    required=params.get("required", []),
                )
                if props
                else None,
            )
        )
    return [types.Tool(function_declarations=decls)] if decls else []


class PluginManager:
    """Discovers local Tool Plugins (`backend/plugins/*.py`) and composes them with Prompts & MCP."""

    def __init__(self, plugins_dir: Path | None = None) -> None:
        self._dir = plugins_dir or PLUGINS_DIR
        self._plugins: dict[str, BasePlugin] = {}
        self.reload()

    def reload(self) -> None:
        self._plugins.clear()
        if not self._dir.exists():
            return

        for path in sorted(self._dir.glob("*.py")):
            if path.name.startswith("_"):
                continue
            try:
                module_name = f"tutor_plugin_{path.stem}"
                spec = importlib.util.spec_from_file_location(module_name, path)
                if spec is None or spec.loader is None:
                    continue
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)

                plugin = getattr(mod, "PLUGIN", None)
                if isinstance(plugin, BasePlugin) and plugin.id:
                    self._plugins[plugin.id] = plugin
                    logger.info("Loaded tool plugin: %s", plugin.id)
            except Exception as exc:
                logger.exception("Failed to load plugin %s: %s", path.name, exc)

    def list_tool_plugins(self) -> list[BasePlugin]:
        return list(self._plugins.values())

    def _active_tool_plugins(self, enabled_tool_ids: list[str]) -> list[BasePlugin]:
        return [self._plugins[tid] for tid in enabled_tool_ids if tid in self._plugins]

    def resolve_enabled_tools(
        self,
        *,
        prompt_id: str,
        user_enabled_ids: list[str],
    ) -> list[str]:
        """Resolve effective plugin IDs for a specific role (respecting role exclude/default bindings)."""
        profile = get_prompt_profile(prompt_id)
        if profile is None:
            return list(user_enabled_ids)
        base = list(user_enabled_ids) if user_enabled_ids else list(profile.default_plugins)
        excluded = set(profile.exclude_plugins)
        return [tid for tid in base if tid not in excluded]

    def build_system_prompt(
        self,
        *,
        prompt_id: str,
        enabled_tool_ids: list[str],
        mode: TutorMode,
        include_tool_prompts: bool = True,
    ) -> str:
        sections: list[str] = []
        profile = get_prompt_profile(prompt_id)
        if profile and profile.body:
            sections.append(profile.body)

        for plugin in self._active_tool_plugins(enabled_tool_ids):
            if not include_tool_prompts and plugin.get_tools():
                continue
            addon = plugin.get_system_prompt(mode).strip()
            if addon:
                sections.append(addon)

        if not include_tool_prompts:
            sections.append(
                "TOOL LIMITATION: You do NOT have access to any desktop, browser, file, or external tools in this session. "
                "Never claim you can open websites, launch apps, check live time, or execute actions; be honest if asked."
            )

        if mode == "gemini_live":
            sections.append(
                "NATIVE AUDIO (GEMINI LIVE): Respond with low latency and natural spoken tone."
            )
        return "\n\n".join(sections)

    def get_openai_tools(
        self,
        *,
        enabled_tool_ids: list[str],
        mcp_hub: MCPHub | None = None,
    ) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        for plugin in self._active_tool_plugins(enabled_tool_ids):
            tools.extend(plugin.get_tools())
        if mcp_hub is not None:
            tools.extend(mcp_hub.get_openai_tools())
        return tools

    def get_gemini_tools(
        self,
        *,
        enabled_tool_ids: list[str],
        mcp_hub: MCPHub | None = None,
    ) -> list[Any]:
        return openai_tools_to_gemini(
            self.get_openai_tools(enabled_tool_ids=enabled_tool_ids, mcp_hub=mcp_hub)
        )

    async def execute_tool(
        self,
        *,
        name: str,
        args: dict[str, Any],
        enabled_tool_ids: list[str],
        ctx: PluginContext,
        mcp_hub: MCPHub | None = None,
    ) -> ToolExecutionResult:
        for plugin in self._active_tool_plugins(enabled_tool_ids):
            result = await plugin.execute_tool(name, args, ctx)
            if result is not None:
                return result

        if mcp_hub is not None and mcp_hub.has_tool(name):
            out = await mcp_hub.execute_tool(name, args)
            return ToolExecutionResult(text=out, ui_notice=f"🔌 {name[:24]}")

        return ToolExecutionResult(text=f"Unknown tool: {name}")

    async def run_reply_hooks(
        self,
        *,
        reply_text: str,
        enabled_tool_ids: list[str],
        ctx: PluginContext,
    ) -> list[str]:
        """Run all enabled plugins' `on_assistant_reply` hooks and collect display-only subtitles."""
        notes: list[str] = []
        for plugin in self._active_tool_plugins(enabled_tool_ids):
            try:
                note = await plugin.on_assistant_reply(reply_text, ctx)
                if note and note.strip():
                    notes.append(note.strip())
            except Exception as exc:
                logger.warning("Plugin '%s' reply hook failed: %s", plugin.id, exc)
        return notes

    async def run_reply_hooks_stream(
        self,
        *,
        reply_text: str,
        enabled_tool_ids: list[str],
        ctx: PluginContext,
        on_update: Callable[[str], None],
    ) -> list[str]:
        """Stream all enabled plugins' reply hooks and push cumulative subtitle updates immediately."""
        completed_notes: list[str] = []
        for plugin in self._active_tool_plugins(enabled_tool_ids):
            latest = ""
            try:
                async for partial in plugin.on_assistant_reply_stream(reply_text, ctx):
                    cleaned = partial.strip()
                    if cleaned and cleaned != latest:
                        latest = cleaned
                        combined = " · ".join([*completed_notes, latest])
                        on_update(combined)
                if latest:
                    completed_notes.append(latest)
            except Exception as exc:
                logger.warning("Plugin '%s' streaming reply hook failed: %s", plugin.id, exc)
        return completed_notes

    async def emit_user_message(
        self,
        *,
        user_text: str,
        enabled_tool_ids: list[str],
        ctx: PluginContext,
    ) -> list[str]:
        """Dispatch `on_user_message` lifecycle event to active plugins and collect optional UI notices."""
        notices: list[str] = []
        for plugin in self._active_tool_plugins(enabled_tool_ids):
            try:
                notice = await plugin.on_user_message(user_text, ctx)
                if notice and notice.strip():
                    notices.append(notice.strip())
            except Exception as exc:
                logger.warning("Plugin '%s' on_user_message failed: %s", plugin.id, exc)
        return notices

    async def emit_turn_complete(
        self,
        *,
        user_text: str | None,
        reply_text: str,
        enabled_tool_ids: list[str],
        ctx: PluginContext,
    ) -> None:
        """Dispatch `on_turn_complete` lifecycle event to active plugins (isolated error handling)."""
        for plugin in self._active_tool_plugins(enabled_tool_ids):
            try:
                await plugin.on_turn_complete(user_text, reply_text, ctx)
            except Exception as exc:
                logger.warning("Plugin '%s' on_turn_complete failed: %s", plugin.id, exc)


_MANAGER: PluginManager | None = None


def get_plugin_manager() -> PluginManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = PluginManager()
    return _MANAGER
