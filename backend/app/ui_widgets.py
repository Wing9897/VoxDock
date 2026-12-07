"""Custom Qt6 widgets for the floating overlay (backdrop themes, real-time FFT waveform, hotkey)."""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from ctypes import wintypes
from datetime import datetime

from PySide6.QtCore import QAbstractNativeEventFilter, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from app.config import LLMProvider, UITheme

PROVIDER_SHORT_LABELS: dict[LLMProvider, str] = {
    "ollama": "Ollama",
    "gemini": "Gemini",
    "openai": "ChatGPT",
    "deepseek": "DeepSeek",
    "custom": "Custom",
}

EDGE_VOICES: tuple[tuple[str, str], ...] = (
    ("zh-HK-HiuGaaiNeural", "香港廣東話女聲 · HiuGaai (推薦中英混讀)"),
    ("zh-HK-HiuMaanNeural", "香港廣東話女聲 · HiuMaan"),
    ("zh-HK-WanLungNeural", "香港廣東話男聲 · WanLung"),
    ("zh-TW-HsiaoChenNeural", "台灣國語女聲 · HsiaoChen (中英混讀)"),
    ("en-US-AvaMultilingualNeural", "美式英文女聲 · Ava (多語支援)"),
    ("ja-JP-NanamiNeural", "日語女聲 · Nanami (自然日語)"),
    ("ko-KR-SunHiNeural", "韓語女聲 · SunHi (自然韓語)"),
)

THEME_OPTIONS: tuple[tuple[UITheme, str], ...] = (
    ("auto", "Auto (12月自動聖誕飄雪 ❄️)"),
    ("christmas", "Christmas Snow (聖誕飄雪 🎄)"),
    ("aurora", "Aurora Glow (極光流光 ✨)"),
    ("sakura", "Sakura Petals (春日飄櫻 🌸)"),
    ("midnight", "Midnight Minimal (極簡暗黑)"),
)

HOTKEY_ID = 0x4A11
MOD_ALT = 0x0001
VK_SPACE = 0x20
WM_HOTKEY = 0x0312


def _resolve_active_theme(theme: UITheme) -> str:
    if theme != "auto":
        return theme
    month = datetime.now().month
    if month == 12:
        return "christmas"
    if month in (3, 4):
        return "sakura"
    return "aurora"


class WinHotkeyFilter(QAbstractNativeEventFilter):
    """Listens for global Alt+Space hotkey on Windows to toggle the floating overlay."""

    def __init__(self, on_trigger: Callable[[], None]) -> None:
        super().__init__()
        self._on_trigger = on_trigger

    def nativeEventFilter(self, event_type: bytes, message: int) -> tuple[bool, int]:
        if event_type == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                self._on_trigger()
                return True, 0
        return False, 0


class GlassBackdropCard(QWidget):
    """Translucent glassmorphism card with live opacity & seasonal particle animations."""

    def __init__(
        self,
        *,
        opacity_pct: int = 92,
        theme: UITheme = "auto",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._opacity_pct = max(35, min(100, opacity_pct))
        self._theme: UITheme = theme
        self._phase = 0.0
        self._particles: list[dict[str, float]] = []
        self._init_particles()

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)  # ~30 fps
        self._anim_timer.timeout.connect(self._tick)
        self._anim_timer.start()

    def _init_particles(self) -> None:
        rng = random.Random(42)
        self._particles = [
            {
                "x": rng.uniform(0.0, 1.0),
                "y": rng.uniform(0.0, 1.0),
                "r": rng.uniform(1.2, 3.2),
                "vy": rng.uniform(0.0025, 0.0075),
                "vx": rng.uniform(-0.0018, 0.0018),
                "drift": rng.uniform(0.0, math.tau),
                "alpha": rng.uniform(0.35, 0.85),
            }
            for _ in range(28)
        ]

    def set_appearance(self, opacity_pct: int, theme: UITheme) -> None:
        self._opacity_pct = max(35, min(100, opacity_pct))
        self._theme = theme
        self.update()

    def _tick(self) -> None:
        active = _resolve_active_theme(self._theme)
        if active == "midnight":
            return
        self._phase = (self._phase + 0.04) % (math.tau * 100)
        if active in ("christmas", "sakura"):
            for pt in self._particles:
                pt["y"] += pt["vy"]
                pt["x"] += pt["vx"] + math.sin(self._phase + pt["drift"]) * 0.0012
                if pt["y"] > 1.05:
                    pt["y"] = -0.05
                    pt["x"] = (pt["x"] + 0.37) % 1.0
                if pt["x"] < -0.05:
                    pt["x"] = 1.05
                elif pt["x"] > 1.05:
                    pt["x"] = -0.05
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 22.0, 22.0)
        p.setClipPath(clip)

        alpha = int(round((self._opacity_pct / 100.0) * 255))
        active = _resolve_active_theme(self._theme)

        # Base translucent background
        if active == "christmas":
            bg_grad = QLinearGradient(0, 0, self.width(), self.height())
            bg_grad.setColorAt(0.0, QColor(14, 24, 42, alpha))
            bg_grad.setColorAt(0.6, QColor(12, 18, 32, alpha))
            bg_grad.setColorAt(1.0, QColor(24, 15, 28, alpha))
            p.fillRect(rect, bg_grad)
        elif active == "sakura":
            bg_grad = QLinearGradient(0, 0, self.width(), self.height())
            bg_grad.setColorAt(0.0, QColor(26, 17, 34, alpha))
            bg_grad.setColorAt(1.0, QColor(13, 17, 29, alpha))
            p.fillRect(rect, bg_grad)
        else:
            p.fillRect(rect, QColor(12, 17, 29, alpha))

        # Seasonal ambient glow & animated particles
        if active == "christmas":
            # Subtle festive twinkling fairy lights along top rim
            fairy_colors = (
                QColor(248, 113, 113),  # warm crimson
                QColor(52, 211, 153),   # pine emerald
                QColor(251, 191, 36),   # warm gold
                QColor(125, 211, 252),  # icy blue
            )
            for idx in range(8):
                lx = (idx + 0.5) * (self.width() / 8.0)
                ly = 6.0 + math.sin(idx * 1.1) * 2.0
                twinkle = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(self._phase * 1.8 + idx * 0.9))
                col = QColor(fairy_colors[idx % len(fairy_colors)])
                col.setAlpha(int(120 * twinkle))
                glow = QRadialGradient(lx, ly, 16.0)
                glow.setColorAt(0.0, col)
                glow.setColorAt(1.0, QColor(0, 0, 0, 0))
                p.setBrush(glow)
                p.setPen(Qt.NoPen)
                p.drawEllipse(QPoint(int(lx), int(ly)), 16, 16)

            # Drifting snowflakes
            p.setPen(Qt.NoPen)
            for pt in self._particles:
                sx = pt["x"] * self.width()
                sy = pt["y"] * self.height()
                r = pt["r"]
                c = QColor(226, 240, 255, int(195 * pt["alpha"]))
                p.setBrush(c)
                p.drawEllipse(QRectF(sx - r, sy - r, r * 2, r * 2))

        elif active == "aurora":
            # Soft drifting northern-lights ribbons
            shift = math.sin(self._phase * 0.5) * 45.0
            g1 = QRadialGradient(self.width() * 0.25 + shift, 18.0, 150.0)
            g1.setColorAt(0.0, QColor(52, 211, 153, 42))
            g1.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(rect, g1)

            g2 = QRadialGradient(self.width() * 0.78 - shift, self.height() * 0.85, 160.0)
            g2.setColorAt(0.0, QColor(139, 92, 246, 42))
            g2.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(rect, g2)

        elif active == "sakura":
            p.setPen(Qt.NoPen)
            for pt in self._particles:
                sx = pt["x"] * self.width()
                sy = pt["y"] * self.height()
                r = pt["r"] + 0.8
                c = QColor(251, 182, 206, int(165 * pt["alpha"]))
                p.setBrush(c)
                p.drawEllipse(QRectF(sx - r, sy - r * 0.65, r * 2.1, r * 1.3))

        # Crisp subtle glass border
        p.setClipping(False)
        border_col = (
            QColor(251, 191, 36, 75)
            if active == "christmas"
            else QColor(148, 163, 184, 58)
        )
        p.setPen(QPen(border_col, 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(rect, 22.0, 22.0)


class VoiceWaveformWidget(QWidget):
    """Pro studio-grade full-width 28-band mirrored real-audio FFT spectrum visualizer."""

    BAR_COUNT = 28

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(54)
        self.setMaximumHeight(58)
        self._state = "idle"
        self._triggered = False
        self._phase = 0.0
        self._target_bands = [0.0] * self.BAR_COUNT
        self._display_bands = [0.0] * self.BAR_COUNT

        self._timer = QTimer(self)
        self._timer.setInterval(25)  # smooth 40 fps decay/interpolation
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_state(self, state: str) -> None:
        self._state = state
        if state != "listening":
            self._triggered = False
        if state in ("idle", "muted", "connecting", "thinking"):
            self._target_bands = [0.0] * self.BAR_COUNT
        self.update()

    def set_triggered(self, triggered: bool) -> None:
        self._triggered = triggered
        self.update()

    def set_spectrum(self, bands: list[float]) -> None:
        """Feed real 28-band FFT magnitudes (0.0..1.0) from mic or speaker."""
        if not bands:
            return
        n = min(self.BAR_COUNT, len(bands))
        for i in range(n):
            v = max(0.0, min(1.0, float(bands[i])))
            # Fast attack for instant speech responsiveness
            if v > self._target_bands[i]:
                self._target_bands[i] = v
            else:
                self._target_bands[i] = self._target_bands[i] * 0.55 + v * 0.45

    def _tick(self) -> None:
        self._phase = (self._phase + 0.09) % (math.tau * 100)
        for i in range(self.BAR_COUNT):
            # Smooth exponential decay so real audio peaks fall gracefully
            self._target_bands[i] *= 0.88
            t = self._target_bands[i]
            cur = self._display_bands[i]
            if t > cur:
                self._display_bands[i] = cur * 0.35 + t * 0.65
            else:
                self._display_bands[i] = cur * 0.78 + t * 0.22
        self.update()

    def paintEvent(self, _event: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        mid_y = h / 2.0

        # Subtle dark studio meter well
        well = QRectF(0.5, 1.0, w - 1.0, h - 2.0)
        p.setBrush(QColor(8, 13, 24, 135))
        p.setPen(QPen(QColor(148, 163, 184, 28), 1.0))
        p.drawRoundedRect(well, 12.0, 12.0)

        # Center hairline axis
        axis_color = QColor(148, 163, 184, 38)
        if self._state == "listening" and self._triggered:
            axis_color = QColor(52, 211, 153, 80)
        elif self._state == "speaking":
            axis_color = QColor(56, 189, 248, 80)
        elif self._state == "thinking":
            axis_color = QColor(251, 191, 36, 70)
        elif self._state == "connecting":
            axis_color = QColor(167, 139, 250, 70)
        elif self._state == "muted":
            axis_color = QColor(248, 113, 113, 75)
        p.setPen(QPen(axis_color, 1.0))
        p.drawLine(QPoint(10, int(mid_y)), QPoint(int(w - 10), int(mid_y)))

        # Initializing / Thinking: clean scanning beam (NOT fake mic bars!)
        if self._state in ("connecting", "thinking"):
            scan_pos = (math.sin(self._phase * 0.85) * 0.5 + 0.5) * (w - 44.0) + 22.0
            c_beam = QColor(167, 139, 250) if self._state == "connecting" else QColor(251, 191, 36)
            glow = QRadialGradient(scan_pos, mid_y, 58.0)
            c_hi = QColor(c_beam)
            c_hi.setAlpha(155)
            glow.setColorAt(0.0, c_hi)
            glow.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(glow)
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(QRectF(10.0, mid_y - 10.0, w - 20.0, 20.0), 10.0, 10.0)

            bar_rect = QRectF(max(12.0, scan_pos - 26.0), mid_y - 2.0, 52.0, 4.0)
            p.setBrush(c_beam)
            p.drawRoundedRect(bar_rect, 2.0, 2.0)
            return

        # Colors per real audio state
        if self._state == "listening":
            if self._triggered:
                c_top, c_bot = QColor(110, 231, 183), QColor(16, 185, 129)  # vivid emerald
            else:
                c_top, c_bot = QColor(45, 212, 191, 130), QColor(15, 118, 110, 120)  # calm standby teal
        elif self._state == "speaking":
            c_top, c_bot = QColor(125, 211, 252), QColor(167, 139, 250)  # sky -> violet
        elif self._state == "muted":
            c_top, c_bot = QColor(248, 113, 113, 120), QColor(185, 28, 28, 120)
        else:
            c_top, c_bot = QColor(100, 116, 139, 110), QColor(51, 65, 85, 110)

        # Draw 28 mirrored real-FFT bars (symmetric from center outward for pro studio feel)
        pad_x = 12.0
        usable_w = max(40.0, w - pad_x * 2.0)
        step = usable_w / self.BAR_COUNT
        bar_w = max(3.0, step * 0.56)
        max_half_h = (h - 14.0) / 2.0

        p.setPen(Qt.NoPen)
        half = self.BAR_COUNT // 2
        for i in range(self.BAR_COUNT):
            # Map low/mid voice energy toward center for balanced studio look
            dist_from_center = abs(i - (half - 0.5)) / max(1.0, half)
            band_idx = min(self.BAR_COUNT - 1, int(dist_from_center * (self.BAR_COUNT - 1)))
            val = self._display_bands[band_idx]

            if self._state in ("idle", "muted"):
                half_bh = 2.0
            elif self._state == "listening" and not self._triggered:
                # Subtle real ambient noise floor while waiting
                half_bh = max(2.0, min(8.0, val * max_half_h * 0.45))
            else:
                half_bh = max(2.5, val * max_half_h)

            bx = pad_x + i * step + (step - bar_w) / 2.0
            by = mid_y - half_bh
            bh = half_bh * 2.0

            grad = QLinearGradient(bx, by, bx, by + bh)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(0.5, c_bot)
            grad.setColorAt(1.0, c_top)
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w / 2.0, bar_w / 2.0)


