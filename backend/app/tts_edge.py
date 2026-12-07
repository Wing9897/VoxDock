"""Free Microsoft Edge-TTS adapter (native HK Cantonese + English bilingual speech, 0 VRAM)."""

from __future__ import annotations

import asyncio
import io
import re

import av
import edge_tts
import numpy as np

_MARKDOWN_CLEAN_RE = re.compile(r"[*_`#~]+")


def _speed_to_rate_str(speed: float) -> str:
    pct = int(round((speed - 1.0) * 100))
    pct = max(-50, min(50, pct))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def _decode_mp3_to_24k_f32(mp3_bytes: bytes) -> np.ndarray:
    if not mp3_bytes:
        return np.zeros(0, dtype=np.float32)

    container = av.open(io.BytesIO(mp3_bytes), format="mp3")
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=24000)
    chunks: list[np.ndarray] = []
    for frame in container.decode(audio=0):
        for resampled in resampler.resample(frame):
            arr = resampled.to_ndarray()
            if arr.size:
                chunks.append(arr[0].astype(np.float32, copy=False))
    container.close()
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)


async def synthesize_edge_tts_24k(
    text: str,
    *,
    voice: str = "zh-HK-HiuGaaiNeural",
    speed: float = 1.0,
) -> np.ndarray:
    """Synthesize text via Microsoft Edge-TTS and return 24 kHz mono float32 PCM samples."""
    cleaned = _MARKDOWN_CLEAN_RE.sub("", text).strip()
    if not cleaned:
        return np.zeros(0, dtype=np.float32)

    comm = edge_tts.Communicate(cleaned, voice=voice, rate=_speed_to_rate_str(speed))
    mp3_buf = bytearray()
    async for chunk in comm.stream():
        if chunk.get("type") == "audio":
            mp3_buf.extend(chunk["data"])

    if not mp3_buf:
        return np.zeros(0, dtype=np.float32)

    return await asyncio.to_thread(_decode_mp3_to_24k_f32, bytes(mp3_buf))
