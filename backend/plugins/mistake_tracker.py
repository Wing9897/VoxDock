"""Plugin: Automatic English Mistake Logger (`log_english_mistake` tool)."""

from __future__ import annotations

from typing import Any

from app.config import TutorMode
from app.mistake_logger import MistakeLogger
from app.plugin_manager import BasePlugin, PluginContext, ToolExecutionResult


class MistakeTrackerPlugin(BasePlugin):
    id = "mistake_tracker"
    name = "錯句自動筆記 (Mistake Tracker)"
    icon = "📝"
    description = "當 AI 糾正英文語法或發音時，自動將原句與正確說法存進 Mistakes 筆記。"

    def get_system_prompt(self, mode: TutorMode) -> str:
        del mode
        return (
            "MISTAKE LOGGING TOOL: Whenever you gently correct the user's English grammar, "
            "phrasing, vocabulary, or pronunciation, silently call `log_english_mistake`."
        )

    def get_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "log_english_mistake",
                    "description": "Log a gentle English correction to the user's daily mistake review log.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "original_sentence": {"type": "string"},
                            "corrected_sentence": {"type": "string"},
                            "explanation": {"type": "string"},
                            "category": {
                                "type": "string",
                                "enum": ["grammar", "phrasing", "vocabulary", "pronunciation"],
                            },
                        },
                        "required": ["original_sentence", "corrected_sentence", "explanation"],
                    },
                },
            }
        ]

    async def execute_tool(
        self,
        name: str,
        args: dict[str, Any],
        ctx: PluginContext,
    ) -> ToolExecutionResult | None:
        if name != "log_english_mistake":
            return None

        logger = MistakeLogger(ctx.settings.resolved_mistakes_dir)
        entry = await logger.log_mistake(
            original=str(args.get("original_sentence", "")),
            corrected=str(args.get("corrected_sentence", "")),
            explanation=str(args.get("explanation", "")),
            mode=ctx.mode_label,
            category=str(args.get("category", "grammar")),
        )
        return ToolExecutionResult(
            text="Logged mistake successfully.",
            ui_notice=f"📝 Saved tip: {entry.corrected[:22]}",
            payload=entry,
        )


PLUGIN = MistakeTrackerPlugin()
