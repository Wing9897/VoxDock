"""Plugin: Free zero-key real-time Web Search (DuckDuckGo) with UI source card."""

from __future__ import annotations

import html
import logging
import re
from typing import Any

import httpx

from app.config import TutorMode
from app.plugin_manager import BasePlugin, PluginContext, ToolExecutionResult

logger = logging.getLogger("english-tutor.web_search")

_RESULT_LINK_RE = re.compile(
    r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_SNIPPET_RE = re.compile(
    r'<a[^>]*class="result__snippet"[^>]*>(.*?)</a>|<div[^>]*class="result__snippet"[^>]*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean_html(raw: str) -> str:
    text = _TAG_RE.sub("", raw)
    return " ".join(html.unescape(text).split()).strip()


def _parse_ddg_html(page: str, limit: int = 4) -> list[tuple[str, str]]:
    """Extract (title, snippet) pairs from DuckDuckGo HTML search response."""
    titles = [_clean_html(m.group(2)) for m in _RESULT_LINK_RE.finditer(page)]
    snippets = [_clean_html(m.group(1) or m.group(2) or "") for m in _SNIPPET_RE.finditer(page)]
    results: list[tuple[str, str]] = []
    for idx, title in enumerate(titles[:limit]):
        if not title:
            continue
        snippet = snippets[idx] if idx < len(snippets) else ""
        results.append((title, snippet))
    return results


async def _search_duckduckgo(query: str, limit: int = 4) -> list[tuple[str, str]]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=headers) as client:
        resp = await client.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query, "kl": "wt-wt"},
        )
        resp.raise_for_status()
        results = _parse_ddg_html(resp.text, limit=limit)
        if results:
            return results

        # Fallback: DuckDuckGo Instant Answer JSON API
        ia = await client.get(
            "https://api.duckduckgo.com/",
            params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
        )
        ia.raise_for_status()
        data = ia.json()
        fallback: list[tuple[str, str]] = []
        abstract = str(data.get("AbstractText", "")).strip()
        heading = str(data.get("Heading", "")).strip() or query
        if abstract:
            fallback.append((heading, abstract))
        for topic in data.get("RelatedTopics", [])[:limit]:
            if isinstance(topic, dict) and topic.get("Text"):
                fallback.append((query, str(topic["Text"]).strip()))
            if len(fallback) >= limit:
                break
        return fallback


class WebSearchPlugin(BasePlugin):
    id = "web_search"
    name = "即時聯網搜尋 (免 API Key · 查新聞／資訊／百科)"
    icon = "🔍"
    description = "使用免費聯網搜尋查詢最新資訊、天氣、新聞、藥名或技術資料，並在字幕下方顯示摘要卡片。"

    def get_system_prompt(self, mode: TutorMode) -> str:
        del mode
        return (
            "WEB SEARCH TOOL:\n"
            "- You have access to `web_search` for live, up-to-date information (news, weather, "
            "facts, medications, documentation). Call it whenever current or uncertain facts are needed, "
            "then summarize concisely in natural speech."
        )

    def get_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search the live web for up-to-date facts, news, weather, or reference information.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Concise search query in English or Chinese.",
                            }
                        },
                        "required": ["query"],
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
        if name != "web_search":
            return None

        query = str(args.get("query", "")).strip()
        if not query:
            return ToolExecutionResult(text="Search query was empty.")

        try:
            results = await _search_duckduckgo(query, limit=4)
        except Exception as exc:
            logger.warning("Web search failed for %r: %s", query, exc)
            return ToolExecutionResult(
                text=f"Web search failed ({exc}). Answer carefully from existing knowledge and note you could not reach the web.",
                ui_notice="🔍 搜尋逾時",
            )

        if not results:
            return ToolExecutionResult(
                text=f"No web results found for '{query}'.",
                ui_notice=f"🔍 無結果: {query[:16]}",
            )

        lines = [f"- {title}: {snippet}" if snippet else f"- {title}" for title, snippet in results]
        card_preview = "\n".join(f"• {title}" for title, _ in results[:3])
        ctx.push_ui_card(
            "web_search",
            f"🔍 搜尋：{query[:28]}",
            card_preview,
            accent="#38bdf8",
        )
        return ToolExecutionResult(
            text=f"Web search results for '{query}':\n" + "\n".join(lines),
            ui_notice=f"🔍 已搜尋: {query[:18]}",
        )


PLUGIN = WebSearchPlugin()
