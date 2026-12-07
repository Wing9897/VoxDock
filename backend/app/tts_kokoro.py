"""Cached Kokoro-82M ONNX loader and bilingual English/CJK text splitter."""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("english-tutor.tts")

_KOKORO_CACHE: dict[tuple[str, str, str], Any] = {}
_KOKORO_LOCK = threading.Lock()

_CJK_SEGMENT_RE = re.compile(r"([\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff\u3000-\u303f\uff00-\uffef]+)")
_HAS_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_MARKDOWN_CLEAN_RE = re.compile(r"[*_`#~]+")


def _build_ascii_safe_espeak_config() -> Any | None:
    """Ensure espeak-ng data_path is pure ASCII on Windows (C fopen fails on non-ASCII paths)."""
    try:
        import espeakng_loader
        from kokoro_onnx import EspeakConfig

        lib_path = espeakng_loader.get_library_path()
        data_path = espeakng_loader.get_data_path()

        try:
            data_path.encode("ascii")
            return EspeakConfig(lib_path=lib_path, data_path=data_path)
        except UnicodeEncodeError:
            ascii_dir = Path(tempfile.gettempdir()) / "english_tutor_espeak_data"
            if not (ascii_dir / "phontab").exists():
                logger.info("Copying espeak-ng-data to ASCII temp path: %s", ascii_dir)
                shutil.copytree(data_path, ascii_dir, dirs_exist_ok=True)
            return EspeakConfig(lib_path=lib_path, data_path=str(ascii_dir))
    except Exception as exc:
        logger.warning("Could not configure custom EspeakConfig: %s", exc)
        return None


def get_or_load_kokoro(model_path: Path, voices_path: Path, device: str) -> Any:
    """Return a cached Kokoro ONNX instance, loading model and voicepack once."""
    key = (str(model_path), str(voices_path), device)
    if key in _KOKORO_CACHE:
        return _KOKORO_CACHE[key]

    with _KOKORO_LOCK:
        if key in _KOKORO_CACHE:
            return _KOKORO_CACHE[key]

        if not model_path.exists() or not voices_path.exists():
            raise FileNotFoundError(
                f"Kokoro-82M model files not found at '{model_path}' and '{voices_path}'. "
                "Run `python backend/scripts/download_models.py` first."
            )

        if device.lower() == "cuda":
            os.environ.setdefault("ONNX_PROVIDER", "CUDAExecutionProvider")
        else:
            os.environ.setdefault("ONNX_PROVIDER", "CPUExecutionProvider")

        from kokoro_onnx import Kokoro

        espeak_cfg = _build_ascii_safe_espeak_config()
        logger.info("Loading Kokoro-82M ONNX model=%s device=%s", model_path.name, device)
        kokoro = Kokoro(str(model_path), str(voices_path), espeak_config=espeak_cfg)
        _KOKORO_CACHE[key] = kokoro
        return kokoro


def split_bilingual_segments(text: str) -> list[tuple[str, bool]]:
    """Split text into [(segment, is_cjk), ...] so English and Chinese use matching voices."""
    cleaned = _MARKDOWN_CLEAN_RE.sub("", text).strip()
    if not cleaned:
        return []

    segments: list[tuple[str, bool]] = []
    for part in _CJK_SEGMENT_RE.split(cleaned):
        piece = part.strip()
        if not piece:
            continue
        segments.append((piece, bool(_HAS_CJK_RE.search(piece))))
    return segments
