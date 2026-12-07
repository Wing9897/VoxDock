"""Cached faster-whisper loader for streaming local STT (RTX 3060 Ti CUDA / CPU)."""

from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger("english-tutor.stt")

_WHISPER_CACHE: dict[tuple[str, str, str, int], Any] = {}
_WHISPER_LOCK = threading.Lock()
_CUDA_DLL_HANDLES: list[Any] = []
_CUDA_DLLS_REGISTERED = False


def _register_windows_cuda_dlls() -> None:
    """Register CUDA 12 DLL directories (e.g. Ollama's bundled cublas64_12.dll) on Windows."""
    global _CUDA_DLLS_REGISTERED
    if _CUDA_DLLS_REGISTERED or sys.platform != "win32":
        return
    _CUDA_DLLS_REGISTERED = True

    candidates: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Ollama" / "lib" / "ollama" / "cuda_v12")

    # Also check pip-installed nvidia-cublas-cu12 / nvidia-cudnn-cu12 inside the active venv
    venv_site = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if venv_site.exists():
        for bin_dir in venv_site.glob("*/bin"):
            candidates.append(bin_dir)

    current_path = os.environ.get("PATH", "")
    path_entries = [p for p in current_path.split(os.pathsep) if p]

    for directory in candidates:
        if not directory.is_dir():
            continue
        dir_str = str(directory)
        try:
            _CUDA_DLL_HANDLES.append(os.add_dll_directory(dir_str))
        except Exception:
            pass
        if dir_str not in path_entries:
            path_entries.insert(0, dir_str)
            logger.info("Registered CUDA DLL directory: %s", dir_str)

    os.environ["PATH"] = os.pathsep.join(path_entries)


def get_or_load_whisper(
    model_size: str,
    device: str,
    compute_type: str,
    cpu_threads: int,
) -> Any:
    """Return a cached WhisperModel instance, verifying CUDA runtime on first load."""
    key = (model_size, device, compute_type, cpu_threads)
    if key in _WHISPER_CACHE:
        return _WHISPER_CACHE[key]

    with _WHISPER_LOCK:
        if key in _WHISPER_CACHE:
            return _WHISPER_CACHE[key]

        if device.lower() == "cuda":
            _register_windows_cuda_dlls()

        from faster_whisper import WhisperModel

        logger.info(
            "Loading faster-whisper model=%s device=%s compute_type=%s cpu_threads=%d",
            model_size,
            device,
            compute_type,
            cpu_threads,
        )
        model = WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            cpu_threads=cpu_threads,
        )

        # Probe a tiny silent clip so missing CUDA DLLs fail immediately during warmup
        if device.lower() == "cuda":
            segs, _ = model.transcribe(np.zeros(4000, dtype=np.float32), beam_size=1)
            list(segs)

        _WHISPER_CACHE[key] = model
        return model
