"""Plugin: Display-only Traditional Chinese subtitle for AI English replies (never spoken by TTS)."""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
import logging
import re

import httpx
from openai import AsyncOpenAI

from app.key_store import resolve_cloud_llm_api_key
from app.plugin_manager import BasePlugin, PluginContext

logger = logging.getLogger("english-tutor.bilingual_subtitle")

_LATIN_RE = re.compile(r"[A-Za-z]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)

_TRANSLATE_SYSTEM = (
    "Translate EVERY sentence of the following spoken English tutor reply completely and faithfully "
    "into natural Traditional Chinese (Hong Kong / Cantonese-friendly phrasing). "
    "Do NOT omit or summarize any sentence. "
    "Output ONLY pure Traditional Chinese — NO pinyin, NO romaji, NO original English words, and NO parentheses."
)

_TRANSLATE_JP_SYSTEM = (
    "Translate EVERY Japanese sentence in the following tutor reply completely into natural "
    "Traditional Chinese (Hong Kong / Cantonese-friendly phrasing), without omitting any sentence. "
    "Then on a new line starting with '讀音：', give the concise romaji reading of ONLY the Japanese sentences. "
    "Output ONLY the Chinese translation and the '讀音：...' line, with no extra explanation."
)

_TRANSLATE_KR_SYSTEM = (
    "Translate EVERY Korean sentence in the following tutor reply completely into natural "
    "Traditional Chinese (Hong Kong / Cantonese-friendly phrasing), without omitting any sentence. "
    "Then on a new line starting with '讀音：', give the concise romanized reading of ONLY the Korean sentences. "
    "Output ONLY the Chinese translation and the '讀音：...' line, with no extra explanation."
)


def _select_translate_prompt(text: str) -> str | None:
    """Return language-appropriate translation prompt, or None if reply is already Chinese."""
    if len(_KANA_RE.findall(text)) >= 2:
        return _TRANSLATE_JP_SYSTEM
    if len(_HANGUL_RE.findall(text)) >= 2:
        return _TRANSLATE_KR_SYSTEM
    latin_count = len(_LATIN_RE.findall(text))
    cjk_count = len(_CJK_RE.findall(text))
    if latin_count >= 4 and latin_count > cjk_count:
        return _TRANSLATE_SYSTEM
    return None


def _needs_chinese_subtitle(text: str) -> bool:
    """Translate when the AI reply contains English, Japanese (kana), or Korean (Hangul)."""
    return _select_translate_prompt(text) is not None


def _strip_think_tags(text: str) -> str:
    """Remove completed or in-progress <think> blocks from streamed model output."""
    cleaned = _THINK_RE.sub("", text)
    if "<think>" in cleaned:
        cleaned = cleaned.split("<think>", 1)[0]
    return cleaned.strip()


class BilingualSubtitlePlugin(BasePlugin):
    id = "bilingual_subtitle"
    name = "外語回覆中文字幕 (英/日/韓 · 僅暗色顯示、不朗讀)"
    icon = "🌐"
    description = "在 AI 英文、日文、韓文回覆下方非同步流式顯示暗色繁體中文翻譯，不影響語音延遲亦不會讀出。"

    async def on_assistant_reply(
        self,
        reply_text: str,
        ctx: PluginContext,
    ) -> str | None:
        latest: str | None = None
        async for partial in self.on_assistant_reply_stream(reply_text, ctx):
            latest = partial
        return latest

    async def on_assistant_reply_stream(
        self,
        reply_text: str,
        ctx: PluginContext,
    ) -> AsyncIterator[str]:
        cleaned = reply_text.strip()
        sys_prompt = _select_translate_prompt(cleaned) if cleaned else None
        if not cleaned or not sys_prompt:
            return

        settings = ctx.settings
        is_ollama = settings.llm_provider == "ollama"
        cloud_key = "" if is_ollama else resolve_cloud_llm_api_key(settings)
        if not is_ollama and not cloud_key:
            is_ollama = True

        try:
            if is_ollama:
                # Use Ollama native /api/chat streaming with `think: false` for immediate subtitles
                base = settings.ollama_base_url.rstrip("/")
                if base.endswith("/v1"):
                    base = base[:-3]
                accum = ""
                last_emitted = ""
                async with httpx.AsyncClient(timeout=25.0) as client:
                    async with client.stream(
                        "POST",
                        f"{base}/api/chat",
                        json={
                            "model": settings.ollama_model,
                            "messages": [
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": cleaned},
                            ],
                            "stream": True,
                            "think": False,
                            "keep_alive": "30m",
                            "options": {"num_ctx": 4096, "num_predict": 360, "temperature": 0.2},
                        },
                    ) as resp:
                        resp.raise_for_status()
                        async for line in resp.aiter_lines():
                            if not line.strip():
                                continue
                            try:
                                payload = json.loads(line)
                            except Exception:
                                continue
                            token = str(payload.get("message", {}).get("content", ""))
                            if token:
                                accum += token
                                visible = _strip_think_tags(accum)
                                if visible and visible != last_emitted:
                                    last_emitted = visible
                                    yield visible
                            if payload.get("done"):
                                break
                return

            client = AsyncOpenAI(
                base_url=settings.hybrid_llm_base_url,
                api_key=cloud_key,
                timeout=20.0,
            )
            stream = await client.chat.completions.create(
                model=settings.hybrid_llm_model,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": cleaned},
                ],
                temperature=0.2,
                max_tokens=360,
                stream=True,
            )
            accum = ""
            last_emitted = ""
            async for chunk in stream:
                choice = chunk.choices[0] if chunk.choices else None
                delta_content = choice.delta.content if choice and choice.delta else None
                if delta_content:
                    accum += delta_content
                    visible = _strip_think_tags(accum)
                    if visible and visible != last_emitted:
                        last_emitted = visible
                        yield visible
        except Exception as exc:
            logger.warning("Bilingual subtitle translation failed: %s", exc)


PLUGIN = BilingualSubtitlePlugin()
