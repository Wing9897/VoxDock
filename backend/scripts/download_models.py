"""Download Kokoro-82M ONNX weights and pre-cache faster-whisper + Silero VAD.

Run once after installing `backend/requirements.txt`:
    python backend/scripts/download_models.py
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

# Allow running directly from project root or backend/
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402

KOKORO_FILES = {
    "kokoro-v1.0.onnx": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
    ),
    "voices-v1.0.bin": (
        "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"
    ),
}
SILERO_VAD_URL = (
    "https://raw.githubusercontent.com/snakers4/silero-vad/master/src/silero_vad/data/silero_vad.onnx"
)


def download_file(url: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 1_000_000:
        print(f"[OK] Already exists: {dest}")
        return

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[Downloading] {url} -> {dest}")

    def _progress(block_num: int, block_size: int, total_size: int) -> None:
        if total_size > 0:
            pct = min(100.0, (block_num * block_size / total_size) * 100.0)
            mb_done = (block_num * block_size) / (1024 * 1024)
            mb_total = total_size / (1024 * 1024)
            print(f"\r  {pct:5.1f}% ({mb_done:.1f} / {mb_total:.1f} MB)", end="", flush=True)

    urllib.request.urlretrieve(url, tmp, reporthook=_progress)
    print()
    tmp.replace(dest)
    print(f"[OK] Saved {dest}")


def main() -> None:
    settings = get_settings()

    print("=== 1/3: Downloading Kokoro-82M ONNX voice model ===")
    download_file(KOKORO_FILES["kokoro-v1.0.onnx"], settings.resolved_kokoro_model_path)
    download_file(KOKORO_FILES["voices-v1.0.bin"], settings.resolved_kokoro_voices_path)

    print("\n=== 2/3: Pre-caching faster-whisper STT model ===")
    try:
        from app.stt_whisper import get_or_load_whisper

        print(
            f"Loading faster-whisper ({settings.stt_model}, {settings.stt_device}, {settings.stt_compute_type})..."
        )
        get_or_load_whisper(
            settings.stt_model,
            settings.stt_device,
            settings.stt_compute_type,
            settings.stt_cpu_threads,
        )
        print("[OK] faster-whisper model cached.")
    except Exception as exc:
        print(f"[WARN] Skipped faster-whisper pre-cache: {exc}")

    print("\n=== 3/3: Downloading / Verifying Silero VAD ONNX ===")
    try:
        silero_dest = BACKEND_DIR / "models" / "silero_vad.onnx"
        download_file(SILERO_VAD_URL, silero_dest)
        from app.vad import SileroVAD

        SileroVAD(silero_dest)
        print("[OK] Silero VAD ONNX ready.")
    except Exception as exc:
        print(f"[WARN] Silero VAD check failed: {exc}")

    print("\nAll local voice models are ready!")


if __name__ == "__main__":
    main()
