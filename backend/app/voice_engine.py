"""Full-duplex, low-latency streaming voice engine (STT -> LLM -> Kokoro TTS & Gemini Live)."""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import re
import threading
import time
from typing import Any

import httpx
import numpy as np
import sounddevice as sd
from openai import AsyncOpenAI, BadRequestError
from PySide6.QtCore import QObject, Signal

from app.config import Settings, TutorMode, reload_settings
from app.event_store import EventStore
from app.history_store import HistoryStore
from app.key_store import is_key_configured, resolve_cloud_llm_api_key, resolve_cloud_stt_api_key
from app.mcp_client import MCPHub
from app.plugin_manager import PluginContext, get_plugin_manager
from app.prompt_loader import get_prompt_profile
from app.stt_whisper import get_or_load_whisper, transcribe_cloud_audio
from app.tts_edge import synthesize_edge_tts_24k
from app.tts_kokoro import get_or_load_kokoro, split_bilingual_segments
from app.vad import SileroVAD

logger = logging.getLogger("english-tutor.engine")

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？\n])\s+|(?<=[,;:])\s+(?=.{20,})")
_STAGE_DIRECTION_RE = re.compile(
    r"\((?:smiling|smiles?|laugh(?:s|ing)?|chuckl(?:es?|ing)|sighs?|nods?|pauses?|grins?|winks?)\)\s*",
    re.IGNORECASE,
)
_ROMAJI_PAREN_RE = re.compile(r"\s*\([A-Za-z][A-Za-z0-9\s,'\"?!.\-～~:;]+\)")
_HALLUCINATION_NORM_RE = re.compile(r"[\s.,!?;:\"'`~…，。！？；：「」『』（）()\[\]-]+")
_ALWAYS_HALLUCINATION_SUBSTRINGS = (
    "thanks for watching",
    "thank you for watching",
    "please subscribe",
    "like and subscribe",
    "subtitles by",
    "amara.org",
    "translated by",
    "謝謝觀看",
    "感謝觀看",
    "感謝收看",
    "請訂閱",
    "字幕組",
    "中文字幕",
)
_STRICT_HALLUCINATION_PHRASES = {
    "thankyou",
    "thanks",
    "thankyouverymuch",
    "you",
    "bye",
    "byebye",
    "goodbye",
    "yeah",
    "yes",
    "ok",
    "okay",
    "hmm",
    "hm",
    "uh",
    "um",
    "ah",
    "oh",
    "謝謝",
    "謝謝你",
    "感謝",
    "再見",
    "拜拜",
}
_MIN_SPEECH_RMS = 0.014
_MIN_PEAK_SPEECH_RMS = 0.022
_MIN_VOICED_FRAMES = 5  # ~160ms of voiced speech
_VAD_ONSET_FRAMES = 3  # ~96ms consecutive speech onset to ignore transient mic rubs/clicks
_KANA_DETECT_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_DETECT_RE = re.compile(r"[\uac00-\ud7af]")
_HANZI_DETECT_RE = re.compile(r"[\u4e00-\u9fff]")
_CANTONESE_MARKER_RE = re.compile(r"[唔係喺咁嘅咗啲咩喎啦吖嚟畀諗睇講聽識點樣冇]")
_JP_PHRASE_SPLIT_RE = re.compile(
    r"([「『\"'][^」』\"']*[\u3040-\u30ff][^」』\"']*[」』\"']"
    r"|[\u3040-\u30ff]+[\u3040-\u30ff\u4e00-\u9fffー〜・]*)"
)
_KO_PHRASE_SPLIT_RE = re.compile(
    r"([「『\"'][^」』\"']*[\uac00-\ud7af][^」』\"']*[」』\"']"
    r"|[\uac00-\ud7af]+(?:\s+[\uac00-\ud7af]+)*[?.!~]*)"
)
_STT_VOCAB_RE = re.compile(
    r"[A-Za-z][A-Za-z'-]{2,}"
    r"|[\u4e00-\u9fff]*[\u3040-\u30ff]+[\u4e00-\u9fff\u3040-\u30ffー]{1,8}"
    r"|[\uac00-\ud7af]{2,10}"
)
SPECTRUM_BANDS = 28


def _clean_for_tts(sentence: str) -> str:
    """Remove stage directions and parenthetical romaji/romanization so TTS never double-reads."""
    cleaned = _STAGE_DIRECTION_RE.sub("", sentence)
    cleaned = _ROMAJI_PAREN_RE.sub("", cleaned)
    return " ".join(cleaned.split()).strip()


def _split_cloud_tts_segments(
    sentence: str,
    role_tts_voice: str,
    fallback_voice: str,
) -> list[tuple[str, str]]:
    """Route mixed Cantonese/English + Japanese/Korean sentences to native Edge-TTS voices."""
    cleaned = sentence.strip()
    if not cleaned:
        return []
    primary = role_tts_voice if role_tts_voice and "-" in role_tts_voice else fallback_voice
    if primary == fallback_voice or not (primary.startswith("ja-") or primary.startswith("ko-")):
        return [(cleaned, primary)]

    if primary.startswith("ko-"):
        if not _HANGUL_DETECT_RE.search(cleaned):
            return [(cleaned, fallback_voice)]
        if not _HANZI_DETECT_RE.search(cleaned):
            return [(cleaned, primary)]
        parts = _KO_PHRASE_SPLIT_RE.split(cleaned)
        return [
            (p.strip(), primary if _HANGUL_DETECT_RE.search(p) else fallback_voice)
            for p in parts
            if p and p.strip()
        ]

    # Japanese role voice (`ja-*`)
    if not _KANA_DETECT_RE.search(cleaned):
        return [(cleaned, fallback_voice)]
    if not _CANTONESE_MARKER_RE.search(cleaned):
        return [(cleaned, primary)]
    parts = _JP_PHRASE_SPLIT_RE.split(cleaned)
    return [
        (p.strip(), primary if _KANA_DETECT_RE.search(p) else fallback_voice)
        for p in parts
        if p and p.strip()
    ]
_WARMED_OLLAMA_TS: dict[tuple[str, str], float] = {}
_NO_TOOLS_MODELS: set[tuple[str, str]] = set()
_VAD_INSTANCE: SileroVAD | None = None
_VAD_LOCK = threading.Lock()


def _get_or_load_vad() -> SileroVAD:
    global _VAD_INSTANCE
    with _VAD_LOCK:
        if _VAD_INSTANCE is None:
            _VAD_INSTANCE = SileroVAD()
        else:
            _VAD_INSTANCE.reset()
        return _VAD_INSTANCE


def compute_audio_spectrum(samples: np.ndarray, bands: int = SPECTRUM_BANDS) -> list[float]:
    """Compute a real logarithmic-spaced FFT magnitude spectrum (0.0..1.0) from raw audio frames."""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size < 32:
        return [0.0] * bands

    # Apply Hann window & real FFT
    windowed = arr * np.hanning(arr.size).astype(np.float32)
    mag = np.abs(np.fft.rfft(windowed))
    if mag.size <= 2:
        return [0.0] * bands

    # Focus on human voice band (~80 Hz .. ~4500 Hz)
    low_bin = 1
    high_bin = max(low_bin + bands, min(mag.size, int(mag.size * 0.65)))
    edges = np.geomspace(low_bin, high_bin, num=bands + 1)

    out: list[float] = []
    for i in range(bands):
        a = int(edges[i])
        b = max(a + 1, int(edges[i + 1]))
        band_val = float(np.mean(mag[a:b])) if a < mag.size else 0.0
        # Perceptual log scaling for crisp, responsive voice bars
        norm = min(1.0, float(np.log1p(band_val * 6.5) / 3.4))
        out.append(norm)
    return out
_TRAILING_INCOMPLETE_WORDS = {
    "a", "an", "the", "to", "in", "on", "at", "of", "for", "with", "from", "by",
    "and", "or", "but", "so", "because", "if", "when", "that", "which", "who",
    "i", "my", "we", "you", "he", "she", "they", "it", "is", "are", "was", "were",
    "am", "have", "has", "had", "do", "does", "did", "can", "could", "would", "should",
    "um", "uh", "er", "like", "just", "very", "really",
}


def _looks_incomplete(text: str) -> bool:
    """Heuristic: detect mid-thought pauses so we wait a bit longer before cutting off."""
    stripped = text.strip()
    if not stripped:
        return False
    if stripped.endswith(("...", "…", ",", "，", "、", "-")):
        return True
    if stripped[-1] in ".!?。！？":
        return False
    words = stripped.lower().split()
    if len(words) <= 2:
        return True
    last_word = words[-1].strip(".,!?;:\"'")
    return last_word in _TRAILING_INCOMPLETE_WORDS

class AudioPlayer24k:
    """Thread-safe 24 kHz mono float32 playback buffer with instant flush on barge-in."""

    SAMPLE_RATE = 24000

    def __init__(self) -> None:
        self._q: queue.Queue[np.ndarray] = queue.Queue()
        self._current: np.ndarray | None = None
        self._offset = 0
        self._lock = threading.Lock()
        self._stream: sd.OutputStream | None = None
        self.is_playing = False
        self.latest_spectrum: list[float] = [0.0] * SPECTRUM_BANDS

    def start(self) -> None:
        if self._stream is not None:
            return
        self._stream = sd.OutputStream(
            samplerate=self.SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=480,  # 20ms blocks
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        self.flush()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def push_f32(self, samples: np.ndarray) -> None:
        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return
        self._q.put(arr)
        self.is_playing = True

    def push_pcm16(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        self.push_f32(arr)

    def flush(self) -> None:
        with self._lock:
            while not self._q.empty():
                try:
                    self._q.get_nowait()
                except queue.Empty:
                    break
            self._current = None
            self._offset = 0
            self.is_playing = False

    def has_pending_audio(self) -> bool:
        with self._lock:
            return self._current is not None or not self._q.empty()

    def _callback(self, outdata: np.ndarray, frames: int, _time_info: Any, _status: Any) -> None:
        out = np.zeros(frames, dtype=np.float32)
        filled = 0

        with self._lock:
            while filled < frames:
                if self._current is None or self._offset >= self._current.size:
                    try:
                        self._current = self._q.get_nowait()
                        self._offset = 0
                    except queue.Empty:
                        self._current = None
                        break

                take = min(frames - filled, self._current.size - self._offset)
                out[filled : filled + take] = self._current[self._offset : self._offset + take]
                filled += take
                self._offset += take

            self.is_playing = (self._current is not None and self._offset < self._current.size) or (
                not self._q.empty()
            )

        outdata[:, 0] = out
        if filled > 0:
            self.latest_spectrum = compute_audio_spectrum(out)
        else:
            self.latest_spectrum = [0.0] * SPECTRUM_BANDS


class VoiceEngine(QObject):
    """Background asyncio voice engine emitting Qt signals for the floating overlay."""

    state_changed = Signal(str)  # idle | connecting | listening | thinking | speaking | muted
    user_transcript = Signal(str, bool)  # text, is_final
    ai_transcript = Signal(str, bool)  # text, is_final
    ai_subtitle = Signal(str)  # Display-only dimmed subtitle from plugins (never spoken)
    ui_card_updated = Signal(object)  # UICard (upsert) | str (remove card_id) | None (clear all)
    spectrum_updated = Signal(object)  # list[float] of real 28-band FFT magnitudes
    speech_triggered = Signal(bool)  # True while VAD detects active user speech
    tool_executed = Signal(str)  # Brief label when a Plugin / MCP tool runs
    error_occurred = Signal(str)
    status_note = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._mode: TutorMode = "modular"
        self._muted = False
        self._running = False
        self._clear_requested = threading.Event()
        self._deferred_reload_requested = threading.Event()
        self._deferred_mode: TutorMode | None = None
        self._prewarm_stop = threading.Event()
        self._manual_text_queue: queue.Queue[str] = queue.Queue()
        # In-memory per-launch role sessions: prompt_id -> (session_id, non_system_messages)
        self._role_sessions: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        self._active_prompt_id: str = ""

    def send_text_message(self, text: str) -> bool:
        """Queue a manual user text message (bypasses STT) for the active call."""
        cleaned = text.strip()
        if not cleaned or not self._running:
            return False
        self._manual_text_queue.put(cleaned)
        return True

    def prewarm_async(self) -> None:
        """Preload VAD, Whisper, Kokoro, and Ollama on app startup so Start Call is instant."""
        if self._running:
            return
        self._prewarm_stop.clear()
        threading.Thread(target=self._run_prewarm_thread, daemon=True).start()

    def _run_prewarm_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            settings = reload_settings()
            if settings.default_tutor_mode == "gemini_live":
                return
            loop.run_until_complete(
                self._warmup_pipeline(settings.default_tutor_mode, settings, self._prewarm_stop)
            )
        except Exception as exc:
            logger.debug("Startup prewarm note: %s", exc)
        finally:
            loop.close()
            if not self._running:
                try:
                    self.status_note.emit("")
                    self.state_changed.emit("idle")
                except RuntimeError:
                    pass

    def clear_conversation(self) -> None:
        """Reset in-memory LLM history (or reconnect Gemini Live) without hanging up."""
        if self._active_prompt_id:
            self._role_sessions.pop(self._active_prompt_id, None)
        if self._running and self._mode == "gemini_live":
            self.request_deferred_reload("gemini_live")
        else:
            self._clear_requested.set()

    def request_deferred_reload(self, next_mode: TutorMode) -> None:
        """Schedule a seamless reload after the current AI turn finishes (never interrupts mid-turn)."""
        self._deferred_mode = next_mode
        self._deferred_reload_requested.set()

    @property
    def is_running(self) -> bool:
        return self._running

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        if self._running:
            self.state_changed.emit("muted" if muted else "listening")

    def start(self, mode: TutorMode) -> None:
        self._prewarm_stop.set()
        if self._running:
            self.stop()
        while not self._manual_text_queue.empty():
            try:
                self._manual_text_queue.get_nowait()
            except queue.Empty:
                break
        self._mode = mode
        self._running = True
        stop_flag = threading.Event()
        self._stop_flag = stop_flag
        self._thread = threading.Thread(
            target=self._run_thread,
            args=(mode, stop_flag),
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._prewarm_stop.set()
        self._running = False
        if hasattr(self, "_stop_flag") and self._stop_flag is not None:
            self._stop_flag.set()
        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)
        self._thread = None
        self.state_changed.emit("idle")

    def _run_thread(self, mode: TutorMode, stop_flag: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        stop_event = asyncio.Event()
        if stop_flag.is_set():
            stop_event.set()
        self._loop = loop
        self._stop_event = stop_event
        try:
            loop.run_until_complete(self._main_async(mode, stop_event, stop_flag))
        except Exception as exc:
            if not stop_flag.is_set():
                logger.exception("VoiceEngine crashed: %s", exc)
                self.error_occurred.emit(str(exc))
        finally:
            # Only clear shared references if no newer session has replaced us
            if getattr(self, "_stop_flag", None) is stop_flag:
                self._running = False
                self._loop = None
                self._stop_event = None
                self.state_changed.emit("idle")
            loop.close()

    async def _main_async(
        self,
        mode: TutorMode,
        stop_event: asyncio.Event,
        stop_flag: threading.Event,
    ) -> None:
        cur_mode = mode
        while not stop_event.is_set() and not stop_flag.is_set():
            self._deferred_reload_requested.clear()
            self._deferred_mode = None
            settings = reload_settings()
            plugins = get_plugin_manager()
            plugins.reload()

            if cur_mode == "gemini_live":
                await self._run_gemini_live(settings, stop_event, stop_flag)
            else:
                await self._run_pipeline_mode(cur_mode, settings, stop_event, stop_flag)

            # If a deferred reload was requested after finishing a turn, seamlessly restart loop
            if self._deferred_reload_requested.is_set() and not stop_event.is_set() and not stop_flag.is_set():
                cur_mode = self._deferred_mode or reload_settings().default_tutor_mode
                self._mode = cur_mode
                continue
            break

    # --------------------------------------------------------------------------
    # Mode 1 & 2: Streaming faster-whisper + Streaming LLM + Streaming Kokoro TTS
    # --------------------------------------------------------------------------

    async def _warmup_pipeline(
        self,
        mode: TutorMode,
        settings: Settings,
        stop_flag: threading.Event,
    ) -> tuple[Any, Any, SileroVAD] | None:
        self.state_changed.emit("connecting")

        # 1. Load Silero VAD (cached in process)
        if _VAD_INSTANCE is None:
            self.status_note.emit("Loading Silero VAD...")
        vad = await asyncio.to_thread(_get_or_load_vad)
        if stop_flag.is_set():
            return None

        # 2. Load faster-whisper when local STT is active (or cloud STT key is missing)
        whisper: Any = None
        use_cloud_stt = settings.stt_provider != "local" and bool(resolve_cloud_stt_api_key(settings))
        if not use_cloud_stt:
            self.status_note.emit(
                f"Loading Whisper ({settings.stt_model}, {settings.stt_device}/{settings.stt_compute_type})..."
            )
            try:
                whisper = await asyncio.to_thread(
                    get_or_load_whisper,
                    settings.stt_model,
                    settings.stt_device,
                    settings.stt_compute_type,
                    settings.stt_cpu_threads,
                )
            except Exception as exc:
                logger.warning("Whisper %s failed (%s), falling back to CPU int8", settings.stt_device, exc)
                whisper = await asyncio.to_thread(
                    get_or_load_whisper,
                    settings.stt_model,
                    "cpu",
                    "int8",
                    settings.stt_cpu_threads,
                )
            if stop_flag.is_set():
                return None

        # 3. Preload Kokoro-82M only if local TTS is primary (or cloud TTS is disabled)
        kokoro: Any = None
        should_preload_kokoro = settings.tts_local_enabled and (
            settings.tts_priority == "local_first" or not settings.tts_cloud_enabled
        )
        if should_preload_kokoro:
            self.status_note.emit("Loading Kokoro-82M voice...")
            kokoro = await asyncio.to_thread(
                get_or_load_kokoro,
                settings.resolved_kokoro_model_path,
                settings.resolved_kokoro_voices_path,
                settings.tts_device,
            )
            if stop_flag.is_set():
                return None
            try:
                async for _samples, _sr in kokoro.create_stream(
                    "Hi.",
                    voice=settings.kokoro_voice,
                    speed=settings.kokoro_speed,
                    lang="en-us",
                ):
                    if stop_flag.is_set():
                        return None
            except Exception as exc:
                logger.warning("Kokoro warmup note: %s", exc)

        # 4. Pre-warm Ollama once per model (skip on Start Call if already hot in VRAM)
        if settings.llm_provider == "ollama" and not stop_flag.is_set():
            ollama_key = (settings.ollama_base_url.rstrip("/"), settings.ollama_model)
            last_warm = _WARMED_OLLAMA_TS.get(ollama_key, 0.0)
            if time.monotonic() - last_warm > 1500.0:  # 25 min < 30m keep_alive
                self.status_note.emit(f"Warming up Ollama ({settings.ollama_model})...")
                await self._warmup_ollama(settings)

        if stop_flag.is_set():
            return None
        return whisper, kokoro, vad

    async def _warmup_ollama(self, settings: Settings) -> None:
        base = settings.ollama_base_url.rstrip("/")
        if base.endswith("/v1"):
            base = base[:-3]
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                resp = await client.post(
                    f"{base}/api/chat",
                    json={
                        "model": settings.ollama_model,
                        "messages": [{"role": "user", "content": "hi"}],
                        "stream": False,
                        "think": False,
                        "keep_alive": "30m",
                        "options": {"num_predict": 1, "num_ctx": 4096},
                    },
                )
                if resp.status_code == 200:
                    _WARMED_OLLAMA_TS[(settings.ollama_base_url.rstrip("/"), settings.ollama_model)] = (
                        time.monotonic()
                    )
        except Exception as exc:
            logger.warning("Ollama warmup note: %s", exc)
            self.error_occurred.emit(
                f"Ollama ({settings.ollama_model}) not ready: {exc}. Make sure Ollama is running."
            )

    @staticmethod
    def _build_stt_prompt(
        history: list[dict[str, Any]],
        base_prompt: str = "",
        wake_names: tuple[str, ...] = (),
    ) -> str:
        """Build a role-aware dynamic Whisper prompt with recent EN/JP/KR vocabulary and wake names."""
        base = (
            base_prompt.strip()
            or "Natural spoken English with Hong Kong Cantonese (廣東話) or Mandarin Chinese."
        )
        words: list[str] = []
        seen: set[str] = set()
        for wn in wake_names:
            cleaned_wn = wn.strip()
            if cleaned_wn and cleaned_wn.lower() not in seen:
                seen.add(cleaned_wn.lower())
                words.append(cleaned_wn)
        for msg in history[-4:]:
            if msg.get("role") == "system":
                continue
            content = str(msg.get("content", ""))
            for w in _STT_VOCAB_RE.findall(content):
                low = w.lower()
                if low not in seen:
                    seen.add(low)
                    words.append(w)
                    if len(words) >= 18:
                        break
            if len(words) >= 18:
                break
        if not words:
            return base
        return f"{base} Context: {', '.join(words)}."

    @staticmethod
    def _match_wake_word(text: str, wake_names: tuple[str, ...]) -> tuple[bool, str]:
        """Return (matched, remainder_text) if user called one of the active AI wake names."""
        cleaned = text.strip()
        if not cleaned or not wake_names:
            return False, cleaned

        for raw_name in wake_names:
            name = raw_name.strip()
            if not name:
                continue
            escaped = re.escape(name)
            is_ascii = all(ord(ch) < 128 for ch in name)
            pat = rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])" if is_ascii else escaped
            m = re.search(pat, cleaned, flags=re.IGNORECASE)
            if m:
                before = cleaned[: m.start()].strip().rstrip(" ，,。.:：!！?？").strip()
                after = cleaned[m.end() :].strip().lstrip(" ，,。.:：!！?？").strip()
                # Drop common greeting prefixes immediately preceding the wake name
                before = re.sub(
                    r"^(?:hey|hi|hello|yo|ok|okay|喂|唔該|哈囉|你好)\s*$",
                    "",
                    before,
                    flags=re.IGNORECASE,
                ).strip()
                remainder = " ".join(part for part in (before, after) if part).strip()
                return True, remainder
        return False, cleaned

    @staticmethod
    def _filter_stt_hallucinations(
        text: str,
        *,
        max_no_speech: float = 0.0,
        min_logprob: float = 0.0,
        voiced_frames: int | None = None,
    ) -> str:
        cleaned = text.strip()
        if not cleaned:
            return ""

        lowered = cleaned.lower()
        if any(phrase in lowered for phrase in _ALWAYS_HALLUCINATION_SUBSTRINGS):
            logger.info("Filtered Whisper subtitle hallucination: %r", cleaned)
            return ""

        normalized = _HALLUCINATION_NORM_RE.sub("", lowered)
        if not normalized:
            return ""
        if normalized in _STRICT_HALLUCINATION_PHRASES:
            weak_voice = voiced_frames is not None and voiced_frames < 8
            if max_no_speech >= 0.35 or min_logprob <= -0.65 or weak_voice:
                logger.info(
                    "Filtered noise hallucination %r (no_speech=%.2f, logprob=%.2f, voiced_frames=%s)",
                    cleaned,
                    max_no_speech,
                    min_logprob,
                    voiced_frames,
                )
                return ""
        return cleaned

    def _transcribe_sync(
        self,
        whisper: Any,
        audio_16k: np.ndarray,
        language: str | None,
        *,
        beam_size: int = 1,
        voiced_frames: int | None = None,
        initial_prompt: str | None = None,
    ) -> str:
        if audio_16k.size < 1600:
            return ""
        segments, _info = whisper.transcribe(
            audio_16k,
            language=language,
            beam_size=beam_size,
            best_of=1,
            vad_filter=False,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
            compression_ratio_threshold=2.4,
            initial_prompt=initial_prompt
            or "Natural spoken English with Hong Kong Cantonese (廣東話) or Mandarin Chinese.",
        )

        kept_texts: list[str] = []
        max_no_speech = 0.0
        min_logprob = 0.0
        for s in segments:
            seg_text = s.text.strip()
            if not seg_text:
                continue
            no_speech = float(getattr(s, "no_speech_prob", 0.0) or 0.0)
            avg_lp = float(getattr(s, "avg_logprob", 0.0) or 0.0)
            comp_ratio = float(getattr(s, "compression_ratio", 1.0) or 1.0)
            if no_speech >= 0.65 or avg_lp <= -1.15 or comp_ratio >= 2.4:
                logger.debug(
                    "Dropped low-confidence STT segment %r (no_speech=%.2f, logprob=%.2f, comp=%.2f)",
                    seg_text,
                    no_speech,
                    avg_lp,
                    comp_ratio,
                )
                continue
            kept_texts.append(seg_text)
            max_no_speech = max(max_no_speech, no_speech)
            min_logprob = min(min_logprob, avg_lp)

        return self._filter_stt_hallucinations(
            " ".join(kept_texts),
            max_no_speech=max_no_speech,
            min_logprob=min_logprob,
            voiced_frames=voiced_frames,
        )

    async def _run_pipeline_mode(
        self,
        mode: TutorMode,
        settings: Settings,
        stop_event: asyncio.Event,
        stop_flag: threading.Event,
    ) -> None:
        is_ollama = settings.llm_provider == "ollama"
        if is_ollama:
            cloud_api_key = settings.ollama_api_key.strip() or "ollama"
            llm_base_url = settings.ollama_base_url
            llm_model = settings.ollama_model
        else:
            cloud_api_key = resolve_cloud_llm_api_key(settings)
            if not cloud_api_key:
                self.error_occurred.emit(
                    f"{settings.llm_provider.upper()} API Key 未設定，請在 ⚙ → 模型與語音 加入。"
                )
                return
            llm_base_url = settings.hybrid_llm_base_url
            llm_model = settings.hybrid_llm_model

        warmed = await self._warmup_pipeline(mode, settings, stop_flag)
        if warmed is None or stop_flag.is_set():
            return
        whisper, kokoro, vad = warmed
        stt_lang = settings.stt_language.strip() or None

        llm_client = AsyncOpenAI(
            base_url=llm_base_url,
            api_key=cloud_api_key,
            timeout=60.0 if is_ollama else 45.0,
        )

        # Build ordered TTS provider chain from user checkboxes & priority
        tts_chain: list[str] = []
        ordered = (
            ("cloud", "local")
            if settings.tts_priority == "cloud_first"
            else ("local", "cloud")
        )
        for p_name in ordered:
            if p_name == "cloud" and settings.tts_cloud_enabled:
                tts_chain.append("cloud")
            elif p_name == "local" and settings.tts_local_enabled:
                tts_chain.append("local")

        plugins = get_plugin_manager()
        prompt_id = settings.active_persona_plugin
        self._active_prompt_id = prompt_id
        role_profile = get_prompt_profile(prompt_id)
        role_tts_speed = (
            role_profile.tts_speed
            if role_profile and role_profile.tts_speed is not None
            else settings.kokoro_speed
        )
        role_tts_voice = role_profile.tts_voice if role_profile and role_profile.tts_voice else ""
        role_temperature = (
            role_profile.temperature
            if role_profile and role_profile.temperature is not None
            else 0.7
        )
        role_stt_prompt = role_profile.stt_prompt if role_profile else ""
        if settings.wake_word_custom.strip():
            active_wake_names = tuple(
                p.strip()
                for p in re.split(r"[,，]", settings.wake_word_custom)
                if p.strip()
            )
        elif role_profile and role_profile.wake_names:
            active_wake_names = role_profile.wake_names
        else:
            active_wake_names = ("Nova",)
        wake_active_until = 0.0
        enabled_tools = plugins.resolve_enabled_tools(
            prompt_id=prompt_id,
            user_enabled_ids=settings.enabled_tool_plugin_list,
        )
        mcp_hub = MCPHub()
        await mcp_hub.start(settings.enabled_mcp_server_list)

        model_key = (llm_base_url.rstrip("/"), llm_model)
        # Gemma3 models on Ollama do not support native OpenAI tool calling
        if is_ollama and "gemma3" in llm_model.lower():
            _NO_TOOLS_MODELS.add(model_key)
        openai_tools = plugins.get_openai_tools(
            enabled_tool_ids=enabled_tools,
            mcp_hub=mcp_hub,
        )
        supports_tools = bool(openai_tools) and (model_key not in _NO_TOOLS_MODELS)
        system_prompt = plugins.build_system_prompt(
            prompt_id=prompt_id,
            enabled_tool_ids=enabled_tools,
            mode=mode,
            include_tool_prompts=supports_tools,
        )
        plugin_ctx = PluginContext(
            settings=settings,
            mode_label=f"{mode}:{settings.llm_provider}",
            on_ui_card=self.ui_card_updated.emit,
            supports_tools=supports_tools,
        )

        history_store = HistoryStore(settings.resolved_mistakes_dir)
        self._clear_requested.clear()
        saved_role_sess = self._role_sessions.get(prompt_id)
        if saved_role_sess is not None:
            session_id, saved_msgs = saved_role_sess
            history = [{"role": "system", "content": system_prompt}, *[dict(m) for m in saved_msgs]]
        else:
            session_id = history_store.create_session(persona=prompt_id, mode=mode)
            history = [{"role": "system", "content": system_prompt}]
            self._role_sessions[prompt_id] = (session_id, [])

        player = AudioPlayer24k()
        player.start()

        mic_queue: asyncio.Queue[np.ndarray] = asyncio.Queue(maxsize=200)
        loop = asyncio.get_running_loop()

        def mic_callback(indata: np.ndarray, _frames: int, _time_info: Any, _status: Any) -> None:
            chunk = indata[:, 0].copy()
            try:
                loop.call_soon_threadsafe(mic_queue.put_nowait, chunk)
            except asyncio.QueueFull:
                pass

        mic_stream = sd.InputStream(
            samplerate=SileroVAD.SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=SileroVAD.WINDOW_SAMPLES,
            callback=mic_callback,
        )
        mic_stream.start()

        active_turn_task: asyncio.Task[None] | None = None

        async def cancel_ai_turn() -> None:
            nonlocal active_turn_task
            player.flush()
            if active_turn_task and not active_turn_task.done():
                active_turn_task.cancel()
                try:
                    await active_turn_task
                except asyncio.CancelledError:
                    pass
            active_turn_task = None

        async def _speak_via_cloud(sentence: str) -> None:
            for seg_text, seg_voice in _split_cloud_tts_segments(
                sentence, role_tts_voice, settings.edge_tts_voice
            ):
                pcm = await synthesize_edge_tts_24k(
                    seg_text,
                    voice=seg_voice,
                    speed=role_tts_speed,
                )
                if pcm.size > 0:
                    player.push_f32(pcm)

        async def _speak_via_local(sentence: str) -> None:
            nonlocal kokoro
            if kokoro is None:
                kokoro = await asyncio.to_thread(
                    get_or_load_kokoro,
                    settings.resolved_kokoro_model_path,
                    settings.resolved_kokoro_voices_path,
                    settings.tts_device,
                )

            segments = split_bilingual_segments(sentence)
            if not segments:
                return
            available_voices = (
                set(getattr(kokoro, "voices", {}).keys()) if hasattr(kokoro, "voices") else set()
            )
            for piece, is_cjk in segments:
                voice = (
                    role_tts_voice
                    if role_tts_voice and role_tts_voice in available_voices
                    else settings.kokoro_voice
                )
                lang = "en-us"
                if is_cjk:
                    lang = "cmn"
                    if "zf_xiaobei" in available_voices:
                        voice = "zf_xiaobei"
                try:
                    stream = kokoro.create_stream(
                        piece,
                        voice=voice,
                        speed=role_tts_speed,
                        lang=lang,
                    )
                    async for samples, _sr in stream:
                        if samples is not None and len(samples) > 0:
                            player.push_f32(samples)
                except Exception as exc:
                    if is_cjk:
                        logger.warning("Skipping CJK TTS segment: %s", exc)
                    else:
                        raise

        async def speak_sentence(sentence: str) -> None:
            if not tts_chain:
                return  # Text-only silent mode when both TTS providers are disabled
            last_exc: Exception | None = None
            for provider in tts_chain:
                try:
                    if provider == "cloud":
                        await _speak_via_cloud(sentence)
                    else:
                        await _speak_via_local(sentence)
                    return
                except Exception as exc:
                    last_exc = exc
                    logger.warning("TTS provider '%s' failed (%s), trying fallback...", provider, exc)
            if last_exc:
                raise last_exc

        async def run_ai_turn(
            user_text: str,
            *,
            proactive_instruction: str | None = None,
        ) -> None:
            nonlocal history, session_id, system_prompt
            try:
                if self._clear_requested.is_set():
                    self._clear_requested.clear()
                    history = [{"role": "system", "content": system_prompt}]
                    session_id = history_store.create_session(persona=prompt_id, mode=mode)
                    self._role_sessions[prompt_id] = (session_id, [])

                self.ai_subtitle.emit("")
                self.ui_card_updated.emit(None)
                self.state_changed.emit("thinking")
                plugin_ctx.extra_turn_notes.clear()
                plugin_ctx.supports_tools = bool(openai_tools) and (model_key not in _NO_TOOLS_MODELS)

                if proactive_instruction:
                    req_messages = list(history) + [{"role": "user", "content": proactive_instruction}]
                else:
                    if user_text and enabled_tools:
                        for notice in await plugins.emit_user_message(
                            user_text=user_text,
                            enabled_tool_ids=enabled_tools,
                            ctx=plugin_ctx,
                        ):
                            self.tool_executed.emit(notice)
                    history.append({"role": "user", "content": user_text})
                    await asyncio.to_thread(history_store.append_message, session_id, "user", user_text)

                    # Sliding context window to prevent KV-cache OOM on RTX 3060 Ti
                    max_items = max(8, settings.max_history_turns * 2)
                    if len(history) > max_items + 1:
                        history = [history[0]] + history[-max_items:]
                    self._role_sessions[prompt_id] = (session_id, [dict(m) for m in history[1:]])

                    req_messages = list(history)
                    if plugin_ctx.extra_turn_notes:
                        req_messages.append(
                            {"role": "system", "content": "\n".join(plugin_ctx.extra_turn_notes)}
                        )

                tts_queue: asyncio.Queue[str | None] = asyncio.Queue()
                # Sentence-level parallel streaming translation for cloud LLMs;
                # for local single-GPU Ollama, stream immediately after main LLM finishes
                # (still in parallel with TTS playback, without contending on the GPU).
                use_parallel_sentence_subtitles = (not is_ollama) and bool(enabled_tools)
                translate_queue: asyncio.Queue[str | None] | None = (
                    asyncio.Queue() if use_parallel_sentence_subtitles else None
                )

                async def tts_worker() -> None:
                    first_audio_sent = False
                    while True:
                        sentence = await tts_queue.get()
                        if sentence is None:
                            break
                        spoken = _clean_for_tts(sentence)
                        if not spoken:
                            continue
                        if not first_audio_sent:
                            self.state_changed.emit("speaking")
                            first_audio_sent = True
                        await speak_sentence(spoken)
                    while player.has_pending_audio():
                        await asyncio.sleep(0.05)

                async def translate_worker() -> None:
                    assert translate_queue is not None
                    done_sentences: list[str] = []
                    while True:
                        sentence = await translate_queue.get()
                        if sentence is None:
                            break
                        latest_for_sentence = ""

                        def _emit_sentence_partial(partial: str) -> None:
                            nonlocal latest_for_sentence
                            latest_for_sentence = partial
                            combined = " ".join([*done_sentences, partial]).strip()
                            if combined:
                                self.ai_subtitle.emit(combined)

                        await plugins.run_reply_hooks_stream(
                            reply_text=sentence,
                            enabled_tool_ids=enabled_tools,
                            ctx=plugin_ctx,
                            on_update=_emit_sentence_partial,
                        )
                        if latest_for_sentence:
                            done_sentences.append(latest_for_sentence)

                async def stream_llm_once(
                    call_kwargs: dict[str, Any],
                ) -> tuple[str, dict[int, dict[str, str]]]:
                    nonlocal full_reply
                    step_reply = ""
                    sentence_buf = ""
                    collected_tools: dict[int, dict[str, str]] = {}
                    stream = await llm_client.chat.completions.create(**call_kwargs)
                    async for chunk in stream:
                        choice = chunk.choices[0] if chunk.choices else None
                        if not choice:
                            continue
                        delta = choice.delta

                        if delta.content:
                            token = delta.content
                            if full_reply and not step_reply and not full_reply.endswith((" ", "\n")):
                                full_reply += " "
                            step_reply += token
                            full_reply += token
                            sentence_buf += token
                            self.ai_transcript.emit(full_reply, False)

                            parts = _SENTENCE_SPLIT_RE.split(sentence_buf)
                            if len(parts) > 1:
                                for completed in parts[:-1]:
                                    sent = completed.strip()
                                    if sent:
                                        await tts_queue.put(sent)
                                        if translate_queue is not None:
                                            await translate_queue.put(sent)
                                sentence_buf = parts[-1]

                        if delta.tool_calls:
                            for tc in delta.tool_calls:
                                entry = collected_tools.setdefault(
                                    tc.index, {"id": tc.id or "", "name": "", "arguments": ""}
                                )
                                if tc.function:
                                    if tc.function.name:
                                        entry["name"] += tc.function.name
                                    if tc.function.arguments:
                                        entry["arguments"] += tc.function.arguments

                    if sentence_buf.strip():
                        tail = sentence_buf.strip()
                        await tts_queue.put(tail)
                        if translate_queue is not None:
                            await translate_queue.put(tail)
                    return step_reply, collected_tools

                tts_task = asyncio.create_task(tts_worker())
                subtitle_task: asyncio.Task[Any] | None = (
                    asyncio.create_task(translate_worker()) if translate_queue is not None else None
                )
                full_reply = ""

                # Universal Multi-Step Agent Loop (supports chained Plugin / MCP tool calls)
                max_agent_steps = 4
                loop_messages: list[dict[str, Any]] = list(req_messages)

                for step_idx in range(max_agent_steps):
                    step_kwargs: dict[str, Any] = {
                        "model": llm_model,
                        "messages": loop_messages,
                        "stream": True,
                        "temperature": role_temperature,
                    }
                    allow_tools = (
                        bool(openai_tools)
                        and model_key not in _NO_TOOLS_MODELS
                        and step_idx < max_agent_steps - 1
                    )
                    if allow_tools:
                        step_kwargs["tools"] = openai_tools
                    if is_ollama:
                        step_kwargs["extra_body"] = {
                            "think": False,
                            "keep_alive": "30m",
                            "options": {"num_ctx": 4096},
                        }

                    try:
                        step_reply, tool_calls_acc = await stream_llm_once(step_kwargs)
                    except BadRequestError as exc:
                        if "does not support tools" in str(exc).lower() and "tools" in step_kwargs:
                            logger.warning(
                                "Model %s does not support tools; retrying without tools.", llm_model
                            )
                            _NO_TOOLS_MODELS.add(model_key)
                            step_kwargs.pop("tools", None)
                            system_prompt = plugins.build_system_prompt(
                                prompt_id=prompt_id,
                                enabled_tool_ids=enabled_tools,
                                mode=mode,
                                include_tool_prompts=False,
                            )
                            if history and history[0].get("role") == "system":
                                history[0]["content"] = system_prompt
                            if loop_messages and loop_messages[0].get("role") == "system":
                                loop_messages[0]["content"] = system_prompt
                            step_kwargs["messages"] = loop_messages
                            step_reply, tool_calls_acc = await stream_llm_once(step_kwargs)
                        else:
                            raise

                    if not tool_calls_acc:
                        break

                    # Execute all invoked Plugin / MCP tools for this step and feed results back
                    tool_response_msgs: list[dict[str, Any]] = []
                    ordered_tcs = [
                        (i, tc) for i, tc in enumerate(tool_calls_acc.values())
                    ]
                    for i, tc in ordered_tcs:
                        fn_name = tc["name"]
                        tc_id = tc["id"] or f"call_{step_idx}_{i}"
                        try:
                            args = json.loads(tc["arguments"]) if tc["arguments"].strip() else {}
                        except Exception:
                            args = {}
                        result = await plugins.execute_tool(
                            name=fn_name,
                            args=args,
                            enabled_tool_ids=enabled_tools,
                            ctx=plugin_ctx,
                            mcp_hub=mcp_hub,
                        )
                        if result.ui_notice:
                            self.tool_executed.emit(result.ui_notice)
                        tool_response_msgs.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "content": result.text,
                            }
                        )

                    loop_messages.append(
                        {
                            "role": "assistant",
                            "content": step_reply,
                            "tool_calls": [
                                {
                                    "id": tc["id"] or f"call_{step_idx}_{i}",
                                    "type": "function",
                                    "function": {"name": tc["name"], "arguments": tc["arguments"]},
                                }
                                for i, tc in ordered_tcs
                            ],
                        }
                    )
                    loop_messages.extend(tool_response_msgs)

                async def _stream_reply_subtitles(text_to_hook: str) -> list[str]:
                    return await plugins.run_reply_hooks_stream(
                        reply_text=text_to_hook,
                        enabled_tool_ids=enabled_tools,
                        ctx=plugin_ctx,
                        on_update=self.ai_subtitle.emit,
                    )

                if translate_queue is not None:
                    await translate_queue.put(None)
                elif full_reply.strip() and enabled_tools:
                    # Stream translation immediately while TTS audio is still playing (no UI wait)
                    subtitle_task = asyncio.create_task(_stream_reply_subtitles(full_reply.strip()))

                await tts_queue.put(None)
                await tts_task

                if full_reply.strip():
                    self.ai_transcript.emit(full_reply.strip(), True)
                    history.append({"role": "assistant", "content": full_reply.strip()})
                    self._role_sessions[prompt_id] = (session_id, [dict(m) for m in history[1:]])
                    await asyncio.to_thread(
                        history_store.append_message, session_id, "assistant", full_reply.strip()
                    )
                    if enabled_tools:
                        asyncio.create_task(
                            plugins.emit_turn_complete(
                                user_text=user_text,
                                reply_text=full_reply.strip(),
                                enabled_tool_ids=enabled_tools,
                                ctx=plugin_ctx,
                            )
                        )
                if subtitle_task is not None and not subtitle_task.done():
                    try:
                        await asyncio.wait_for(subtitle_task, timeout=10.0)
                    except Exception:
                        pass

            except asyncio.CancelledError:
                player.flush()
                if "tts_task" in locals() and not tts_task.done():
                    tts_task.cancel()
                if "subtitle_task" in locals() and subtitle_task is not None and not subtitle_task.done():
                    subtitle_task.cancel()
                raise
            except Exception as exc:
                logger.exception("AI turn error: %s", exc)
                self.error_occurred.emit(f"LLM/TTS error: {exc}")
            finally:
                if not proactive_instruction and settings.wake_word_enabled and settings.wake_followup_sec > 0:
                    nonlocal wake_active_until
                    wake_active_until = time.monotonic() + settings.wake_followup_sec
                if not self._muted:
                    self.state_changed.emit("listening")

        # Go straight to listening (0ms delay, no wasted LLM greeting turn)
        self.status_note.emit("")
        self.state_changed.emit("listening")

        # Real-time VAD + Streaming STT loop
        speech_active = False
        speech_frames: list[np.ndarray] = []
        pre_roll: list[np.ndarray] = []
        silence_frames = 0
        barge_in_frames = 0
        vad_onset_frames = 0
        voiced_frames = 0
        peak_rms = 0.0
        last_partial_ts = 0.0
        partial_task: asyncio.Task[None] | None = None
        last_partial_text = ""

        stt_cloud_key = "" if settings.stt_provider == "local" else resolve_cloud_stt_api_key(settings)
        use_cloud_stt = settings.stt_provider != "local" and bool(stt_cloud_key)

        async def _transcribe_final(audio_16k: np.ndarray, stt_prompt: str, voiced_count: int) -> str:
            nonlocal whisper
            if use_cloud_stt:
                try:
                    raw_text = await transcribe_cloud_audio(
                        audio_16k,
                        base_url=settings.stt_cloud_base_url,
                        api_key=stt_cloud_key,
                        model=settings.stt_cloud_model,
                        language=stt_lang,
                        prompt=stt_prompt,
                    )
                    return self._filter_stt_hallucinations(raw_text, voiced_frames=voiced_count)
                except Exception as exc:
                    logger.warning("Cloud STT (%s) failed (%s), falling back to local Whisper", settings.stt_provider, exc)
            if whisper is None:
                whisper = await asyncio.to_thread(
                    get_or_load_whisper,
                    settings.stt_model,
                    settings.stt_device,
                    settings.stt_compute_type,
                    settings.stt_cpu_threads,
                )
            return await asyncio.to_thread(
                self._transcribe_sync,
                whisper,
                audio_16k,
                stt_lang,
                beam_size=3,
                voiced_frames=voiced_count,
                initial_prompt=stt_prompt,
            )

        async def emit_partial(audio_snapshot: np.ndarray, voiced_count: int) -> None:
            nonlocal last_partial_text
            if whisper is None:
                return
            try:
                stt_prompt = self._build_stt_prompt(history, role_stt_prompt, active_wake_names)
                text = await asyncio.to_thread(
                    self._transcribe_sync,
                    whisper,
                    audio_snapshot,
                    stt_lang,
                    voiced_frames=voiced_count,
                    initial_prompt=stt_prompt,
                )
                if text and text != last_partial_text and speech_active:
                    last_partial_text = text
                    self.user_transcript.emit(text, False)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        # Tunable VAD & silence turn-taking parameters from Settings
        vad_start_thresh = settings.vad_threshold
        vad_continue_thresh = max(0.15, vad_start_thresh - 0.06)
        barge_in_thresh = settings.barge_in_threshold
        base_silence_frames = max(12, int(round(settings.silence_timeout_sec / 0.032)))
        extra_grace_frames = 14  # +0.45s extra patience when user pauses mid-thought
        event_store = EventStore(settings.resolved_mistakes_dir)
        last_event_poll_ts = 0.0

        try:
            while not stop_event.is_set() and not stop_flag.is_set():
                # Check for manual text input first (works even while muted or mid-reply)
                manual_text: str | None = None
                try:
                    manual_text = self._manual_text_queue.get_nowait()
                except queue.Empty:
                    pass

                if manual_text:
                    if partial_task and not partial_task.done():
                        partial_task.cancel()
                    await cancel_ai_turn()
                    wake_active_until = time.monotonic() + settings.wake_followup_sec
                    speech_active = False
                    self.speech_triggered.emit(False)
                    speech_frames = []
                    pre_roll.clear()
                    silence_frames = 0
                    vad_onset_frames = 0
                    voiced_frames = 0
                    peak_rms = 0.0
                    last_partial_text = ""
                    self.ai_subtitle.emit("")
                    self.user_transcript.emit(manual_text, True)
                    active_turn_task = asyncio.create_task(run_ai_turn(manual_text))
                    continue

                try:
                    frame = await asyncio.wait_for(mic_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue

                if self._muted:
                    self.spectrum_updated.emit([0.0] * SPECTRUM_BANDS)
                    continue

                rms = float(np.sqrt(np.mean(frame * frame)))

                prob = vad.prob(frame)
                ai_speaking = player.has_pending_audio() or (
                    active_turn_task is not None and not active_turn_task.done()
                )

                # Apply deferred settings reload cleanly once the AI finishes its current turn
                if not ai_speaking and not speech_active and self._deferred_reload_requested.is_set():
                    logger.info("Applying deferred settings reload between turns.")
                    break

                # Proactive scheduled event & follow-up reminder check
                if (
                    not ai_speaking
                    and not speech_active
                    and "event_scheduler" in enabled_tools
                    and (time.monotonic() - last_event_poll_ts) >= 1.0
                ):
                    last_event_poll_ts = time.monotonic()
                    due_ev = event_store.pop_due_event()
                    if due_ev is not None:
                        self.tool_executed.emit(
                            f"⏰ {due_ev.title[:16]} ({due_ev.attempts}/{due_ev.max_retries})"
                        )
                        if due_ev.attempts <= 1:
                            proactive_msg = (
                                f"[SYSTEM SCHEDULED EVENT] Reminder due now: '{due_ev.title}' "
                                f"(Attempt 1/{due_ev.max_retries}). Proactively speak to the user right now "
                                f"to remind them naturally in 1-2 short sentences."
                            )
                        else:
                            proactive_msg = (
                                f"[SYSTEM FOLLOW-UP REMINDER] The user has NOT responded yet to your previous "
                                f"reminder(s) about '{due_ev.title}' (Attempt {due_ev.attempts}/{due_ev.max_retries}). "
                                f"Gently follow up using different wording and ask if they have completed it yet."
                            )
                        active_turn_task = asyncio.create_task(
                            run_ai_turn("", proactive_instruction=proactive_msg)
                        )
                        continue

                # Emit real FFT spectrum: speaker audio when AI speaks, mic audio when listening
                if player.is_playing:
                    self.spectrum_updated.emit(player.latest_spectrum)
                elif not ai_speaking:
                    self.spectrum_updated.emit(compute_audio_spectrum(frame))

                # Instant Barge-In when user speaks over AI
                if ai_speaking:
                    if prob >= barge_in_thresh and rms >= _MIN_SPEECH_RMS:
                        barge_in_frames += 1
                        pre_roll.append(frame)
                        if len(pre_roll) > 10:
                            pre_roll.pop(0)
                        if barge_in_frames >= 4:  # ~128ms sustained user speech
                            logger.info("Barge-in detected! Interrupting AI.")
                            await cancel_ai_turn()
                            speech_active = True
                            speech_frames = list(pre_roll)
                            pre_roll.clear()
                            silence_frames = 0
                            barge_in_frames = 0
                            vad_onset_frames = 0
                            voiced_frames = 4
                            peak_rms = rms
                            last_partial_ts = time.monotonic()
                            last_partial_text = ""
                    else:
                        barge_in_frames = 0
                    continue

                # Normal listening state
                if not speech_active:
                    pre_roll.append(frame)
                    if len(pre_roll) > 8:  # ~256ms pre-roll
                        pre_roll.pop(0)
                    if prob >= vad_start_thresh and rms >= _MIN_SPEECH_RMS:
                        vad_onset_frames += 1
                        if vad_onset_frames >= _VAD_ONSET_FRAMES:
                            speech_active = True
                            self.speech_triggered.emit(True)
                            speech_frames = list(pre_roll)
                            pre_roll.clear()
                            silence_frames = 0
                            voiced_frames = vad_onset_frames
                            vad_onset_frames = 0
                            peak_rms = rms
                            last_partial_ts = time.monotonic()
                            last_partial_text = ""
                    else:
                        vad_onset_frames = 0
                else:
                    speech_frames.append(frame)
                    if rms > peak_rms:
                        peak_rms = rms
                    if prob >= vad_continue_thresh and rms >= _MIN_SPEECH_RMS:
                        silence_frames = 0
                        voiced_frames += 1
                    else:
                        silence_frames += 1

                    # Stream live partial transcript every ~450ms while talking
                    now = time.monotonic()
                    if (
                        now - last_partial_ts >= 0.45
                        and len(speech_frames) >= 12
                        and voiced_frames >= _MIN_VOICED_FRAMES
                        and (partial_task is None or partial_task.done())
                    ):
                        last_partial_ts = now
                        snapshot = np.concatenate(speech_frames)
                        partial_task = asyncio.create_task(emit_partial(snapshot, voiced_frames))

                    # Adaptive pause threshold: give extra grace if user stopped mid-sentence
                    required_silence = base_silence_frames + (
                        extra_grace_frames if _looks_incomplete(last_partial_text) else 0
                    )
                    if silence_frames >= required_silence:
                        if partial_task and not partial_task.done():
                            partial_task.cancel()
                        full_audio = np.concatenate(speech_frames)
                        utterance_voiced = voiced_frames
                        utterance_peak_rms = peak_rms
                        speech_active = False
                        self.speech_triggered.emit(False)
                        speech_frames = []
                        silence_frames = 0
                        voiced_frames = 0
                        peak_rms = 0.0
                        last_partial_text = ""

                        # Drop brief mic rubs / low-energy static before calling Whisper
                        if utterance_voiced < _MIN_VOICED_FRAMES or utterance_peak_rms < _MIN_PEAK_SPEECH_RMS:
                            logger.debug(
                                "Ignored transient noise (voiced_frames=%d, peak_rms=%.4f)",
                                utterance_voiced,
                                utterance_peak_rms,
                            )
                            continue

                        self.ai_subtitle.emit("")
                        self.state_changed.emit("thinking")
                        stt_prompt = self._build_stt_prompt(history, role_stt_prompt, active_wake_names)
                        final_text = await _transcribe_final(full_audio, stt_prompt, utterance_voiced)
                        if final_text:
                            turn_input = final_text
                            if settings.wake_word_enabled and time.monotonic() > wake_active_until:
                                matched, remainder = self._match_wake_word(final_text, active_wake_names)
                                if not matched:
                                    logger.debug("Ignored speech without wake word (%s): %r", active_wake_names, final_text)
                                    self.state_changed.emit("listening")
                                    continue
                                wake_active_until = time.monotonic() + settings.wake_followup_sec
                                turn_input = remainder or final_text
                            self.user_transcript.emit(final_text, True)
                            active_turn_task = asyncio.create_task(run_ai_turn(turn_input))
                        else:
                            self.state_changed.emit("listening")
        finally:
            if partial_task and not partial_task.done():
                partial_task.cancel()
            await cancel_ai_turn()
            mic_stream.stop()
            mic_stream.close()
            player.stop()
            await mcp_hub.close_all()

    # --------------------------------------------------------------------------
    # Mode 3: Google Gemini Multimodal Live API (Native Audio-to-Audio)
    # --------------------------------------------------------------------------

    async def _run_gemini_live(
        self,
        settings: Settings,
        stop_event: asyncio.Event,
        stop_flag: threading.Event,
    ) -> None:
        if not is_key_configured(settings.google_api_key):
            self.error_occurred.emit("GOOGLE_API_KEY is not set. Add it in Keys.")
            return

        from google import genai
        from google.genai import types

        self.state_changed.emit("connecting")
        self.status_note.emit(f"Connecting to {settings.gemini_live_model}...")

        client = genai.Client(api_key=settings.google_api_key)
        player = AudioPlayer24k()
        player.start()

        mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=200)
        loop = asyncio.get_running_loop()

        def mic_callback(indata: np.ndarray, _frames: int, _time_info: Any, _status: Any) -> None:
            mono = indata[:, 0]
            pcm_i16 = (np.clip(mono, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            spec = player.latest_spectrum if player.is_playing else compute_audio_spectrum(mono)
            try:
                loop.call_soon_threadsafe(self.spectrum_updated.emit, spec)
                loop.call_soon_threadsafe(mic_queue.put_nowait, pcm_i16)
            except asyncio.QueueFull:
                pass

        mic_stream = sd.InputStream(
            samplerate=16000,
            channels=1,
            dtype="float32",
            blocksize=512,
            callback=mic_callback,
        )

        plugins = get_plugin_manager()
        prompt_id = settings.active_persona_plugin
        self._active_prompt_id = prompt_id
        enabled_tools = plugins.resolve_enabled_tools(
            prompt_id=prompt_id,
            user_enabled_ids=settings.enabled_tool_plugin_list,
        )
        mcp_hub = MCPHub()
        await mcp_hub.start(settings.enabled_mcp_server_list)

        history_store = HistoryStore(settings.resolved_mistakes_dir)
        saved_role_sess = self._role_sessions.get(prompt_id)
        if saved_role_sess is not None:
            session_id = saved_role_sess[0]
        else:
            session_id = history_store.create_session(persona=prompt_id, mode="gemini_live")
            self._role_sessions[prompt_id] = (session_id, [])
        gemini_tools = plugins.get_gemini_tools(
            enabled_tool_ids=enabled_tools,
            mcp_hub=mcp_hub,
        )
        plugin_ctx = PluginContext(
            settings=settings,
            mode_label="gemini_live",
            on_ui_card=self.ui_card_updated.emit,
        )

        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            system_instruction=plugins.build_system_prompt(
                prompt_id=prompt_id,
                enabled_tool_ids=enabled_tools,
                mode="gemini_live",
            ),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=settings.gemini_live_voice
                    )
                )
            ),
            thinking_config=types.ThinkingConfig(thinking_budget=settings.gemini_thinking_budget),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            tools=gemini_tools if gemini_tools else None,
        )

        try:
            async with client.aio.live.connect(
                model=settings.gemini_live_model,
                config=config,
            ) as session:
                self.status_note.emit("")
                self.state_changed.emit("listening")
                mic_stream.start()

                async def send_mic_loop() -> None:
                    while not stop_event.is_set() and not stop_flag.is_set():
                        manual_text: str | None = None
                        try:
                            manual_text = self._manual_text_queue.get_nowait()
                        except queue.Empty:
                            pass
                        if manual_text:
                            player.flush()
                            self.ai_subtitle.emit("")
                            self.user_transcript.emit(manual_text, True)
                            await asyncio.to_thread(
                                history_store.append_message, session_id, "user", manual_text
                            )
                            await session.send_client_content(
                                turns=types.Content(
                                    role="user",
                                    parts=[types.Part(text=manual_text)],
                                ),
                                turn_complete=True,
                            )
                            continue

                        try:
                            pcm_bytes = await asyncio.wait_for(mic_queue.get(), timeout=0.1)
                        except asyncio.TimeoutError:
                            continue
                        if self._muted:
                            continue
                        await session.send_realtime_input(
                            audio=types.Blob(data=pcm_bytes, mime_type="audio/pcm;rate=16000")
                        )

                async def receive_loop() -> None:
                    user_buf = ""
                    ai_buf = ""
                    async for msg in session.receive():
                        if stop_event.is_set() or stop_flag.is_set():
                            break

                        sc = getattr(msg, "server_content", None)
                        if sc:
                            if getattr(sc, "interrupted", False):
                                player.flush()
                                self.state_changed.emit("listening")

                            in_tr = getattr(sc, "input_transcription", None)
                            if in_tr and getattr(in_tr, "text", None):
                                user_buf += in_tr.text
                                self.user_transcript.emit(user_buf.strip(), False)

                            out_tr = getattr(sc, "output_transcription", None)
                            if out_tr and getattr(out_tr, "text", None):
                                ai_buf += out_tr.text
                                self.ai_transcript.emit(ai_buf.strip(), False)

                            model_turn = getattr(sc, "model_turn", None)
                            if model_turn and model_turn.parts:
                                self.state_changed.emit("speaking")
                                for part in model_turn.parts:
                                    inline = getattr(part, "inline_data", None)
                                    if inline and inline.data:
                                        player.push_pcm16(inline.data)

                            if getattr(sc, "turn_complete", False):
                                if user_buf.strip():
                                    self.user_transcript.emit(user_buf.strip(), True)
                                    await asyncio.to_thread(
                                        history_store.append_message, session_id, "user", user_buf.strip()
                                    )
                                    user_buf = ""
                                if ai_buf.strip():
                                    final_ai = ai_buf.strip()
                                    self.ai_transcript.emit(final_ai, True)
                                    await asyncio.to_thread(
                                        history_store.append_message, session_id, "assistant", final_ai
                                    )
                                    notes = await plugins.run_reply_hooks(
                                        reply_text=final_ai,
                                        enabled_tool_ids=enabled_tools,
                                        ctx=plugin_ctx,
                                    )
                                    self.ai_subtitle.emit(" · ".join(notes) if notes else "")
                                    ai_buf = ""
                                while player.has_pending_audio():
                                    await asyncio.sleep(0.05)
                                if self._deferred_reload_requested.is_set():
                                    break
                                if not self._muted:
                                    self.state_changed.emit("listening")

                        tool_call = getattr(msg, "tool_call", None)
                        if tool_call and tool_call.function_calls:
                            responses = []
                            for fc in tool_call.function_calls:
                                result = await plugins.execute_tool(
                                    name=fc.name,
                                    args=dict(fc.args or {}),
                                    enabled_tool_ids=enabled_tools,
                                    ctx=plugin_ctx,
                                    mcp_hub=mcp_hub,
                                )
                                if result.ui_notice:
                                    self.tool_executed.emit(result.ui_notice)
                                responses.append(
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=fc.name,
                                        response={"result": result.text},
                                    )
                                )
                            if responses:
                                await session.send_tool_response(function_responses=responses)

                await asyncio.gather(send_mic_loop(), receive_loop())
        finally:
            mic_stream.stop()
            mic_stream.close()
            player.stop()
            await mcp_hub.close_all()
