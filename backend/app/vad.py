"""Lightweight Silero VAD v5 ONNX runner (zero PyTorch / zero LiveKit dependency)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import onnxruntime as ort

from app.config import BACKEND_DIR


def _find_silero_onnx() -> Path:
    local_copy = BACKEND_DIR / "models" / "silero_vad.onnx"
    if local_copy.exists():
        return local_copy
    raise FileNotFoundError(
        f"Silero VAD ONNX model not found at '{local_copy}'. "
        "Run `python backend/scripts/download_models.py` first."
    )


class SileroVAD:
    """Stateful Silero VAD v5 processor for 16 kHz mono audio (512 samples / 32 ms per step)."""

    SAMPLE_RATE = 16000
    WINDOW_SAMPLES = 512
    CONTEXT_SAMPLES = 64

    def __init__(self, model_path: Path | None = None) -> None:
        path = model_path or _find_silero_onnx()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, self.CONTEXT_SAMPLES), dtype=np.float32)
        self._sr = np.array(self.SAMPLE_RATE, dtype=np.int64)

    def prob(self, frame_f32: np.ndarray) -> float:
        """Return speech probability [0.0, 1.0] for a 512-sample 16 kHz mono float32 frame."""
        x = np.asarray(frame_f32, dtype=np.float32).reshape(1, -1)
        if x.shape[1] != self.WINDOW_SAMPLES:
            if x.shape[1] < self.WINDOW_SAMPLES:
                x = np.pad(x, ((0, 0), (0, self.WINDOW_SAMPLES - x.shape[1])))
            else:
                x = x[:, : self.WINDOW_SAMPLES]

        x_with_ctx = np.concatenate([self._context, x], axis=1)
        out, new_state = self._session.run(
            None,
            {
                "input": x_with_ctx,
                "state": self._state,
                "sr": self._sr,
            },
        )
        self._state = new_state
        self._context = x[:, -self.CONTEXT_SAMPLES :]
        return float(out[0][0])
