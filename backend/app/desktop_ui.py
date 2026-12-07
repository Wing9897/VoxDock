"""Samsung Gemini-style bottom-right floating desktop overlay for Windows (PySide6)."""

from __future__ import annotations

import ctypes
import sys
import time

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.config import Settings, TutorMode, UILanguage, UITheme, reload_settings
from app.event_store import EventStore
from app.key_store import update_env_settings
from app.plugin_manager import UICard
from app.prompt_loader import get_prompt_profile, list_prompt_profiles
from app.settings_dialog import SettingsDialog
from app.ui_widgets import (
    HOTKEY_ID,
    MOD_ALT,
    PROVIDER_SHORT_LABELS,
    VK_SPACE,
    GlassBackdropCard,
    VoiceWaveformWidget,
    WinHotkeyFilter,
)
from app.voice_engine import VoiceEngine

_POPUP_MENU_QSS = """
QMenu {
    background: #0f172a;
    color: #e2e8f0;
    border: 1px solid rgba(148, 163, 184, 0.28);
    border-radius: 10px;
    padding: 5px;
    font-family: 'Segoe UI', 'Microsoft JhengHei UI';
    font-size: 12px;
}
QMenu::item { padding: 6px 14px; border-radius: 6px; }
QMenu::item:selected { background: rgba(99, 102, 241, 0.28); color: #f8fafc; }
QMenu::item:disabled { color: #475569; }
QMenu::separator { height: 1px; background: rgba(148, 163, 184, 0.18); margin: 4px 8px; }
"""

UI_STRINGS: dict[UILanguage, dict[str, str]] = {
    "zh-HK": {
        "start_call": "開始通話",
        "end_call": "結束通話",
        "mute": "靜音",
        "unmute": "取消靜音",
        "ready": "待命 · Alt+Space",
        "listening": "● 聆聽中",
        "listening_active": "● 收音中",
        "speaking": "● 回覆中",
        "muted": "已靜音",
        "prompt_idle": "按開始通話，即可用英文或廣東話對話...",
        "cleared": "已清空本次對話記憶",
        "clear_tip": "清空本次對話記憶",
        "collapse_captions": "收起對話字幕",
        "expand_captions": "展開對話字幕",
        "full_chat_menu": "本次通話完整紀錄",
        "full_chat_title": "本次通話完整對話",
        "full_chat_empty": "本次通話暫時未有對話紀錄。",
        "events_menu": "排程提醒事件",
        "events_title": "排程與未完成事件",
        "events_empty": "暫時未有排程或未完成事件。",
        "manual_input_menu": "手動文字輸入 (Ctrl+K)",
        "manual_input_placeholder": "輸入正確字詞或句子，按 Enter 送出...",
        "send_btn": "送出",
        "settings_menu": "設定",
        "quit_menu": "退出程式",
        "mode_modular": "組合式管線 (STT + LLM + TTS)",
        "mode_gemini_live": "Gemini Live (端到端語音)",
    },
    "en": {
        "start_call": "Start Call",
        "end_call": "End Call",
        "mute": "Mute",
        "unmute": "Unmute",
        "ready": "Ready · Alt+Space",
        "listening": "● Listening",
        "listening_active": "● Hearing You",
        "speaking": "● Speaking",
        "muted": "Mic Muted",
        "prompt_idle": "Tap Start Call to speak in English or Chinese...",
        "cleared": "Current conversation cleared",
        "clear_tip": "Clear current conversation memory",
        "collapse_captions": "Collapse live captions",
        "expand_captions": "Expand live captions",
        "full_chat_menu": "Current session transcript",
        "full_chat_title": "Current Session Transcript",
        "full_chat_empty": "No messages in the current session yet.",
        "events_menu": "Scheduled reminders",
        "events_title": "Scheduled & Unfinished Events",
        "events_empty": "No scheduled or unfinished events.",
        "manual_input_menu": "Manual text input (Ctrl+K)",
        "manual_input_placeholder": "Type exact word or sentence, press Enter...",
        "send_btn": "Send",
        "settings_menu": "Settings",
        "quit_menu": "Quit",
        "mode_modular": "Modular Pipeline (STT + LLM + TTS)",
        "mode_gemini_live": "Gemini Live (Native Audio)",
    },
}


def _format_mode_pill(mode: TutorMode, settings: Settings) -> str:
    profile = get_prompt_profile(settings.active_persona_plugin)
    icon = profile.icon if profile else "💬"
    if mode == "gemini_live":
        return f"{icon} Gemini Live"
    return f"{icon} {PROVIDER_SHORT_LABELS.get(settings.llm_provider, 'LLM')}"


class SessionTranscriptDialog(QDialog):
    """Non-blocking popup showing the complete transcript of the current voice session."""

    def __init__(self, title: str, empty_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.resize(440, 480)
        self._empty_text = empty_text
        self.setStyleSheet(
            "QDialog { background: #0f172a; color: #f8fafc; font-family: 'Segoe UI'; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self._box = QWidget()
        self._box.setStyleSheet("background: transparent;")
        self._lay = QVBoxLayout(self._box)
        self._lay.setSpacing(8)
        self._scroll.setWidget(self._box)
        root.addWidget(self._scroll, 1)

    def refresh(self, messages: list[dict[str, str]]) -> None:
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not messages:
            empty = QLabel(self._empty_text)
            empty.setStyleSheet("color: #94a3b8; padding: 16px;")
            self._lay.addWidget(empty)
        else:
            for msg in messages:
                is_user = msg.get("role") == "user"
                card = QWidget()
                bg = "rgba(16,185,129,0.14)" if is_user else "rgba(30,41,59,0.88)"
                bd = "rgba(52,211,153,0.35)" if is_user else "#334155"
                card.setStyleSheet(
                    f"background: {bg}; border: 1px solid {bd}; border-radius: 10px; padding: 8px;"
                )
                c_lay = QVBoxLayout(card)
                c_lay.setSpacing(3)

                who = QLabel("You" if is_user else "AI")
                who.setStyleSheet(
                    f"color: {'#6ee7b7' if is_user else '#7dd3fc'}; font-size: 11px; font-weight: 700; border: none;"
                )
                body = QLabel(msg.get("text", ""))
                body.setWordWrap(True)
                body.setTextInteractionFlags(Qt.TextSelectableByMouse)
                body.setStyleSheet("color: #f8fafc; font-size: 12px; border: none;")
                c_lay.addWidget(who)
                c_lay.addWidget(body)

                sub = msg.get("subtitle", "").strip()
                if sub:
                    sub_lbl = QLabel(sub)
                    sub_lbl.setWordWrap(True)
                    sub_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    sub_lbl.setStyleSheet("color: #64748b; font-size: 11px; border: none;")
                    c_lay.addWidget(sub_lbl)

                self._lay.addWidget(card)

        self._lay.addStretch()
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())


class EventsDialog(QDialog):
    """Non-blocking popup to inspect, complete, or clear scheduled reminder events."""

    def __init__(self, title: str, empty_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.resize(440, 420)
        self._empty_text = empty_text
        self.setStyleSheet(
            "QDialog { background: #090e1a; color: #f8fafc; font-family: 'Segoe UI', 'Microsoft JhengHei UI'; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        refresh_btn = QPushButton("重新整理")
        refresh_btn.setCursor(Qt.PointingHandCursor)
        refresh_btn.setStyleSheet(
            "background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-radius: 8px; padding: 4px 10px; font-size: 11px;"
        )
        refresh_btn.clicked.connect(self.refresh)
        top.addStretch()
        top.addWidget(refresh_btn)
        root.addLayout(top)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        self._box = QWidget()
        self._box.setStyleSheet("background: transparent;")
        self._lay = QVBoxLayout(self._box)
        self._lay.setSpacing(8)
        scroll.setWidget(self._box)
        root.addWidget(scroll, 1)
        self.refresh()

    def refresh(self) -> None:
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        store = EventStore(reload_settings().resolved_mistakes_dir)
        events = store.list_events("all")
        if not events:
            empty = QLabel(self._empty_text)
            empty.setStyleSheet("color: #94a3b8; padding: 16px;")
            self._lay.addWidget(empty)
        else:
            status_map = {
                "pending": ("待觸發", "#fbbf24"),
                "reminding": ("追問中", "#38bdf8"),
                "unacknowledged": ("未回應", "#f87171"),
                "completed": ("已完成", "#34d399"),
            }
            for ev in events:
                label_txt, accent = status_map.get(ev.status, (ev.status, "#94a3b8"))
                card = QWidget()
                card.setStyleSheet(
                    f"background: rgba(15,23,42,0.88); border: 1px solid rgba(148,163,184,0.20); "
                    f"border-left: 3px solid {accent}; border-radius: 9px; padding: 6px;"
                )
                c_lay = QHBoxLayout(card)
                c_lay.setSpacing(8)

                info = QLabel(
                    f"<b>{ev.title}</b><br>"
                    f"<span style='color:#94a3b8; font-size:11px;'>[{label_txt}] {ev.trigger_at.replace('T', ' ')} · 提醒 {ev.attempts}/{ev.max_retries} 次</span>"
                )
                info.setWordWrap(True)
                info.setStyleSheet("border: none; color: #f8fafc; font-size: 12px;")
                c_lay.addWidget(info, 1)

                if ev.status != "completed":
                    done_btn = QPushButton("完成")
                    done_btn.setCursor(Qt.PointingHandCursor)
                    done_btn.setFixedHeight(24)
                    done_btn.setStyleSheet(
                        "background: rgba(16,185,129,0.22); color: #6ee7b7; border: 1px solid rgba(52,211,153,0.4); border-radius: 6px; padding: 2px 8px; font-size: 11px;"
                    )
                    done_btn.clicked.connect(lambda _=False, eid=ev.id, st=store: (st.complete_event(eid), self.refresh()))
                    c_lay.addWidget(done_btn)

                del_btn = QPushButton("刪除")
                del_btn.setCursor(Qt.PointingHandCursor)
                del_btn.setFixedHeight(24)
                del_btn.setStyleSheet(
                    "background: rgba(239,68,68,0.18); color: #fecaca; border: 1px solid rgba(248,113,113,0.35); border-radius: 6px; padding: 2px 8px; font-size: 11px;"
                )
                del_btn.clicked.connect(lambda _=False, eid=ev.id, st=store: (st.delete_event(eid), self.refresh()))
                c_lay.addWidget(del_btn)

                self._lay.addWidget(card)
        self._lay.addStretch()


class FloatingTutorWindow(QWidget):
    """Compact Samsung-style bottom-right floating voice assistant overlay."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(420, 320)

        settings = reload_settings()
        self._drag_pos: QPoint | None = None
        self._mode: TutorMode = settings.default_tutor_mode
        self._lang: UILanguage = settings.ui_language
        self._muted = False
        self._show_transcript = True
        self._show_manual_input = False
        self._current_state = "idle"
        self._state_started_ts = 0.0
        self._custom_status_note = ""
        self._settings_dlg: SettingsDialog | None = None
        self._session_dlg: SessionTranscriptDialog | None = None
        self._events_dlg: EventsDialog | None = None
        self._active_role_id: str = settings.active_persona_plugin
        self._role_ui_sessions: dict[str, list[dict[str, str]]] = {}
        self._session_messages: list[dict[str, str]] = []
        self._latest_turn_subtitle: str = ""

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(100)
        self._elapsed_timer.timeout.connect(self._refresh_status_pill)

        self._engine = VoiceEngine(self)
        self._engine.state_changed.connect(self._on_state_changed)
        self._engine.user_transcript.connect(self._on_user_transcript)
        self._engine.ai_transcript.connect(self._on_ai_transcript)
        self._engine.ai_subtitle.connect(self._on_ai_subtitle)
        self._engine.ui_card_updated.connect(self._on_ui_card_updated)
        self._engine.spectrum_updated.connect(self._on_spectrum_updated)
        self._engine.speech_triggered.connect(self._on_speech_triggered)
        self._engine.tool_executed.connect(self._on_tool_executed)
        self._engine.error_occurred.connect(self._on_error)
        self._engine.status_note.connect(self._on_status_note)

        self._build_ui(settings.ui_opacity, settings.ui_theme)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._toggle_manual_input)
        self._dock_bottom_right()
        self._setup_tray()
        # Preload models in background immediately after window renders
        QTimer.singleShot(120, self._engine.prewarm_async)

    def _tr(self, key: str) -> str:
        return UI_STRINGS.get(self._lang, UI_STRINGS["zh-HK"]).get(key, key)

    def _build_ui(self, opacity_pct: int, theme: UITheme) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)

        self._card = GlassBackdropCard(opacity_pct=opacity_pct, theme=theme)
        self._card.setStyleSheet(
            """
            QLabel { color: #f8fafc; font-family: 'Segoe UI', 'Microsoft JhengHei UI'; background: transparent; }
            QPushButton {
                background: rgba(255, 255, 255, 16);
                color: #e2e8f0;
                border: 1px solid rgba(148, 163, 184, 34);
                border-radius: 11px;
                padding: 5px 10px;
                font-family: 'Segoe UI', 'Microsoft JhengHei UI';
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover { background: rgba(255, 255, 255, 30); border-color: rgba(148, 163, 184, 60); }
            QPushButton#IconBtn {
                padding: 0px;
                border-radius: 7px;
                font-size: 13px;
                color: #94a3b8;
                background: transparent;
                border: none;
            }
            QPushButton#IconBtn:hover {
                background: rgba(148, 163, 184, 0.22);
                color: #f8fafc;
            }
            """
        )
        outer.addWidget(self._card)

        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(14, 11, 14, 12)
        lay.setSpacing(8)

        # Ultra-Clean Top Bar: [Role·Engine Pill] [Status Badge] [⋯] [—]
        top = QHBoxLayout()
        top.setSpacing(6)

        self._mode_btn = QPushButton(_format_mode_pill(self._mode, reload_settings()))
        self._mode_btn.setCursor(Qt.PointingHandCursor)
        self._mode_btn.setToolTip("點擊快速切換 AI 角色或通話模式")
        self._mode_btn.clicked.connect(self._show_quick_switch_menu)

        self._status_lbl = QLabel(self._tr("ready"))
        self._status_lbl.setAlignment(Qt.AlignCenter)
        self._apply_status_pill_style("idle")

        self._more_btn = QPushButton("⋯")
        self._more_btn.setObjectName("IconBtn")
        self._more_btn.setCursor(Qt.PointingHandCursor)
        self._more_btn.setFixedSize(26, 26)
        self._more_btn.setToolTip("更多功能（靜音、打字、字幕、紀錄、設定）")
        self._more_btn.clicked.connect(self._show_more_menu)

        hide_btn = QPushButton("—")
        hide_btn.setObjectName("IconBtn")
        hide_btn.setCursor(Qt.PointingHandCursor)
        hide_btn.setFixedSize(26, 26)
        hide_btn.setToolTip("隱藏至系統匣 (Alt+Space 重新喚出)")
        hide_btn.clicked.connect(self.hide)

        top.addWidget(self._mode_btn)
        top.addWidget(self._status_lbl, 1)
        top.addWidget(self._more_btn)
        top.addWidget(hide_btn)
        lay.addLayout(top)

        # Slim Real-Time FFT Waveform Strip
        self._waveform = VoiceWaveformWidget()
        self._waveform.setFixedHeight(38)
        lay.addWidget(self._waveform)

        # High-Legibility Scrollable Conversation Panel
        self._captions_wrap = QScrollArea()
        self._captions_wrap.setWidgetResizable(True)
        self._captions_wrap.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._captions_wrap.setStyleSheet(
            """
            QScrollArea {
                background: rgba(2, 6, 23, 0.42);
                border: 1px solid rgba(148, 163, 184, 0.14);
                border-radius: 12px;
            }
            QScrollBar:vertical { background: transparent; width: 5px; margin: 4px 2px; }
            QScrollBar::handle:vertical { background: rgba(148, 163, 184, 0.35); border-radius: 2px; min-height: 16px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
            """
        )

        captions_inner = QWidget()
        captions_inner.setStyleSheet("background: transparent;")
        captions = QVBoxLayout(captions_inner)
        captions.setContentsMargins(10, 8, 10, 8)
        captions.setSpacing(6)

        self._user_caption = QLabel(self._tr("prompt_idle"))
        self._user_caption.setWordWrap(True)
        self._user_caption.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._user_caption.setStyleSheet("color: #6ee7b7; font-size: 12px; font-weight: 500;")

        self._ai_caption = QLabel("")
        self._ai_caption.setWordWrap(True)
        self._ai_caption.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._ai_caption.setStyleSheet("color: #f8fafc; font-size: 13px; font-weight: 500;")

        self._ai_subtitle = QLabel("")
        self._ai_subtitle.setWordWrap(True)
        self._ai_subtitle.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._ai_subtitle.setStyleSheet("color: #94a3b8; font-size: 11px;")
        self._ai_subtitle.hide()

        self._plugin_cards: dict[str, QWidget] = {}
        self._cards_wrap = QWidget()
        self._cards_layout = QVBoxLayout(self._cards_wrap)
        self._cards_layout.setContentsMargins(0, 2, 0, 0)
        self._cards_layout.setSpacing(4)
        self._cards_wrap.hide()

        captions.addWidget(self._user_caption)
        captions.addWidget(self._ai_caption)
        captions.addWidget(self._ai_subtitle)
        captions.addWidget(self._cards_wrap)
        captions.addStretch()
        self._captions_wrap.setWidget(captions_inner)
        lay.addWidget(self._captions_wrap, 1)

        # Collapsible Manual Text Input Row (Ctrl+K or ⌨ button)
        self._input_row = QWidget()
        input_lay = QHBoxLayout(self._input_row)
        input_lay.setContentsMargins(0, 0, 0, 0)
        input_lay.setSpacing(6)

        self._manual_input = QLineEdit()
        self._manual_input.setPlaceholderText(self._tr("manual_input_placeholder"))
        self._manual_input.setStyleSheet(
            """
            QLineEdit {
                color: #f8fafc;
                background: rgba(2, 6, 23, 0.72);
                border: 1px solid rgba(148, 163, 184, 0.28);
                border-radius: 12px;
                padding: 5px 11px;
                font-size: 12px;
            }
            QLineEdit:focus {
                border: 1px solid rgba(129, 140, 248, 0.80);
            }
            """
        )
        self._manual_input.returnPressed.connect(self._send_manual_text)

        self._send_btn = QPushButton(self._tr("send_btn"))
        self._send_btn.setCursor(Qt.PointingHandCursor)
        self._send_btn.setFixedHeight(30)
        self._send_btn.setStyleSheet(
            """
            QPushButton {
                color: white;
                background: #4f46e5;
                border: none;
                border-radius: 12px;
                padding: 0 13px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover { background: #6366f1; }
            """
        )
        self._send_btn.clicked.connect(self._send_manual_text)

        input_lay.addWidget(self._manual_input, 1)
        input_lay.addWidget(self._send_btn)
        self._input_row.hide()
        lay.addWidget(self._input_row)

        # Full-Width Primary Call CTA at Bottom
        self._call_btn = QPushButton(self._tr("start_call"))
        self._call_btn.setCursor(Qt.PointingHandCursor)
        self._call_btn.setFixedHeight(34)
        self._call_btn.clicked.connect(self._toggle_call)

        self._set_call_button_active(False)
        lay.addWidget(self._call_btn)

    def _apply_status_pill_style(self, state: str) -> None:
        styles = {
            "idle": "color: #94a3b8; background: rgba(148,163,184,0.10); border: 1px solid rgba(148,163,184,0.20);",
            "connecting": "color: #ddd6fe; background: rgba(167,139,250,0.18); border: 1px solid rgba(167,139,250,0.38);",
            "listening": "color: #6ee7b7; background: rgba(52,211,153,0.14); border: 1px solid rgba(52,211,153,0.34);",
            "thinking": "color: #fde68a; background: rgba(251,191,36,0.18); border: 1px solid rgba(251,191,36,0.42);",
            "speaking": "color: #7dd3fc; background: rgba(56,189,248,0.16); border: 1px solid rgba(56,189,248,0.38);",
            "muted": "color: #fecaca; background: rgba(248,113,113,0.16); border: 1px solid rgba(248,113,113,0.38);",
        }
        base = "border-radius: 10px; padding: 3px 8px; font-size: 11px; font-weight: 700;"
        self._status_lbl.setStyleSheet(base + styles.get(state, styles["idle"]))

    def _refresh_status_pill(self) -> None:
        elapsed = max(0.0, time.monotonic() - self._state_started_ts)
        if self._current_state == "thinking":
            self._status_lbl.setText(f"Thinking · {elapsed:.1f}s")
        elif self._current_state == "connecting":
            prefix = self._custom_status_note or "Warming up"
            if len(prefix) > 18:
                prefix = prefix[:17] + "…"
            self._status_lbl.setText(f"{prefix} · {elapsed:.1f}s")

    def _dock_bottom_right(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if not screen:
            return
        geo = screen.availableGeometry()
        x = geo.right() - self.width() - 16
        y = geo.bottom() - self.height() - 16
        self.move(x, y)

    def _make_tray_icon(self) -> QIcon:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        grad = QRadialGradient(24, 24, 36)
        grad.setColorAt(0.0, QColor(52, 211, 153))
        grad.setColorAt(1.0, QColor(56, 189, 248))
        p.setBrush(grad)
        p.setPen(QPen(Qt.NoPen))
        path = QPainterPath()
        path.addEllipse(6, 6, 52, 52)
        p.drawPath(path)
        p.end()
        return QIcon(pm)

    def _setup_tray(self) -> None:
        self._tray = QSystemTrayIcon(self._make_tray_icon(), self)
        self._tray.setToolTip("AI Voice Assistant (Alt+Space)")
        menu = QMenu()
        menu.setStyleSheet(_POPUP_MENU_QSS)

        show_act = QAction("Show / Hide (Alt+Space)", self)
        show_act.triggered.connect(self.toggle_visibility)
        settings_act = QAction("Settings", self)
        settings_act.triggered.connect(self._open_settings)
        quit_act = QAction("Quit", self)
        quit_act.triggered.connect(self._quit_app)

        menu.addAction(show_act)
        menu.addAction(settings_act)
        menu.addSeparator()
        menu.addAction(quit_act)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(
            lambda reason: self.toggle_visibility()
            if reason == QSystemTrayIcon.Trigger
            else None
        )
        self._tray.show()

    def toggle_visibility(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self._dock_bottom_right()
            self.show()
            self.raise_()
            self.activateWindow()

    def _quit_app(self) -> None:
        self._elapsed_timer.stop()
        self._engine.stop()
        self._tray.hide()
        QApplication.quit()

    def _show_quick_switch_menu(self) -> None:
        """Pop up a sleek menu beneath the top-left pill to switch Role or Mode in one click."""
        settings = reload_settings()
        active_role = settings.active_persona_plugin

        menu = QMenu(self)
        menu.setStyleSheet(_POPUP_MENU_QSS)

        for prof in list_prompt_profiles():
            prefix = "✓ " if prof.id == active_role else "   "
            act = QAction(f"{prefix}{prof.icon} {prof.name}", menu)
            act.triggered.connect(lambda _=False, pid=prof.id: self._switch_role(pid))
            menu.addAction(act)

        menu.addSeparator()
        for mode_id, label in (
            ("modular", self._tr("mode_modular")),
            ("gemini_live", self._tr("mode_gemini_live")),
        ):
            prefix = "✓ " if mode_id == self._mode else "   "
            act = QAction(f"{prefix}{label}", menu)
            act.triggered.connect(lambda _=False, m=mode_id: self._switch_mode(m))
            menu.addAction(act)

        pos = self._mode_btn.mapToGlobal(QPoint(0, self._mode_btn.height() + 4))
        menu.exec(pos)

    def _show_more_menu(self) -> None:
        """Open compact overflow menu containing Mute, Keyboard Input, Transcript, Clear, Settings."""
        menu = QMenu(self)
        menu.setStyleSheet(_POPUP_MENU_QSS)

        mute_label = f"🔇 {self._tr('unmute')}" if self._muted else f"🎙 {self._tr('mute')}"
        mute_act = QAction(mute_label, menu)
        mute_act.setEnabled(self._engine.is_running)
        mute_act.triggered.connect(self._toggle_mute)
        menu.addAction(mute_act)

        kb_prefix = "✓ " if self._show_manual_input else ""
        kb_act = QAction(f"{kb_prefix}⌨ {self._tr('manual_input_menu')}", menu)
        kb_act.triggered.connect(self._toggle_manual_input)
        menu.addAction(kb_act)

        cap_label = (
            f"▾ {self._tr('collapse_captions')}"
            if self._show_transcript
            else f"▴ {self._tr('expand_captions')}"
        )
        cap_act = QAction(cap_label, menu)
        cap_act.triggered.connect(self._toggle_transcript)
        menu.addAction(cap_act)

        hist_act = QAction(f"≡ {self._tr('full_chat_menu')}", menu)
        hist_act.triggered.connect(self._open_session_transcript)
        menu.addAction(hist_act)

        ev_act = QAction(f"⏰ {self._tr('events_menu')}", menu)
        ev_act.triggered.connect(self._open_events_dialog)
        menu.addAction(ev_act)

        clear_act = QAction(f"↺ {self._tr('clear_tip')}", menu)
        clear_act.triggered.connect(self._clear_current_chat)
        menu.addAction(clear_act)

        menu.addSeparator()
        cfg_act = QAction(f"⚙ {self._tr('settings_menu')}", menu)
        cfg_act.triggered.connect(self._open_settings)
        menu.addAction(cfg_act)

        quit_act = QAction(f"⏻ {self._tr('quit_menu')}", menu)
        quit_act.triggered.connect(self._quit_app)
        menu.addAction(quit_act)

        pos = self._more_btn.mapToGlobal(QPoint(self._more_btn.width() - 170, self._more_btn.height() + 4))
        menu.exec(pos)

    def _activate_role_ui_session(self, role_id: str) -> None:
        """Save current role's in-launch messages and restore target role's last in-launch session."""
        if self._active_role_id and self._active_role_id != role_id:
            self._role_ui_sessions[self._active_role_id] = [dict(m) for m in self._session_messages]
        self._active_role_id = role_id
        restored = [dict(m) for m in self._role_ui_sessions.get(role_id, [])]
        self._session_messages = restored
        self._on_ui_card_updated(None)

        if restored:
            last_user = next((m["text"] for m in reversed(restored) if m.get("role") == "user"), "")
            last_ai = next((m for m in reversed(restored) if m.get("role") == "assistant"), None)
            self._user_caption.setText(f"You: {last_user}" if last_user else "...")
            self._ai_caption.setText(last_ai["text"] if last_ai else "")
            sub = last_ai.get("subtitle", "") if last_ai else ""
            if sub:
                self._ai_subtitle.setText(sub)
                self._ai_subtitle.show()
            else:
                self._ai_subtitle.setText("")
                self._ai_subtitle.hide()
        else:
            self._user_caption.setText("..." if self._engine.is_running else self._tr("prompt_idle"))
            self._ai_caption.setText("")
            self._ai_subtitle.setText("")
            self._ai_subtitle.hide()

        if self._session_dlg and self._session_dlg.isVisible():
            self._session_dlg.refresh(self._session_messages)

    def _switch_role(self, role_id: str) -> None:
        settings = reload_settings()
        if settings.active_persona_plugin == role_id:
            return
        update_env_settings({"ACTIVE_PERSONA_PLUGIN": role_id})
        latest = reload_settings()
        self._mode_btn.setText(_format_mode_pill(self._mode, latest))
        self._activate_role_ui_session(role_id)
        prof = get_prompt_profile(role_id)
        if prof:
            self._status_lbl.setText(f"{prof.icon} {prof.name.split('(')[0].strip()}")
        if self._engine.is_running:
            self._engine.request_deferred_reload(self._mode)

    def _switch_mode(self, next_mode: TutorMode) -> None:
        if next_mode == self._mode:
            return
        self._mode = next_mode
        update_env_settings({"DEFAULT_TUTOR_MODE": next_mode})
        self._mode_btn.setText(_format_mode_pill(self._mode, reload_settings()))
        if self._engine.is_running:
            self._engine.request_deferred_reload(self._mode)

    def _set_call_button_active(self, active: bool) -> None:
        if active:
            self._call_btn.setText(self._tr("end_call"))
            self._call_btn.setStyleSheet(
                "background: #ef4444; color: #ffffff; border: none; border-radius: 14px; "
                "padding: 7px 14px; font-size: 12px; font-weight: 700;"
            )
        else:
            self._call_btn.setText(self._tr("start_call"))
            self._call_btn.setStyleSheet(
                "background: #10b981; color: #052e16; border: none; border-radius: 14px; "
                "padding: 7px 14px; font-size: 12px; font-weight: 700;"
            )

    def _start_call_session(self) -> None:
        self._activate_role_ui_session(self._active_role_id)
        if not self._session_messages:
            self._user_caption.setText("...")
        self._engine.start(self._mode)
        self._set_call_button_active(True)

    def _toggle_call(self) -> None:
        if self._engine.is_running:
            self._role_ui_sessions[self._active_role_id] = [dict(m) for m in self._session_messages]
            self._engine.stop()
            self._set_call_button_active(False)
            self._muted = False
        else:
            self._start_call_session()

    def _toggle_mute(self) -> None:
        self._muted = not self._muted
        self._engine.set_muted(self._muted)

    def _clear_current_chat(self) -> None:
        self._session_messages.clear()
        self._latest_turn_subtitle = ""
        self._role_ui_sessions.pop(self._active_role_id, None)
        self._on_ui_card_updated(None)
        self._user_caption.setText(self._tr("cleared"))
        self._ai_caption.setText("")
        self._ai_subtitle.setText("")
        self._ai_subtitle.hide()
        if self._session_dlg and self._session_dlg.isVisible():
            self._session_dlg.refresh(self._session_messages)
        if self._engine.is_running:
            self._engine.clear_conversation()

    def _open_session_transcript(self) -> None:
        if self._session_dlg is not None and self._session_dlg.isVisible():
            self._session_dlg.refresh(self._session_messages)
            self._session_dlg.raise_()
            self._session_dlg.activateWindow()
            return

        dlg = SessionTranscriptDialog(
            self._tr("full_chat_title"),
            self._tr("full_chat_empty"),
            self,
        )
        dlg.refresh(self._session_messages)
        self._session_dlg = dlg
        dlg.show()

    def _open_events_dialog(self) -> None:
        if self._events_dlg is not None and self._events_dlg.isVisible():
            self._events_dlg.refresh()
            self._events_dlg.raise_()
            self._events_dlg.activateWindow()
            return

        dlg = EventsDialog(
            self._tr("events_title"),
            self._tr("events_empty"),
            self,
        )
        self._events_dlg = dlg
        dlg.show()

    def _update_window_size(self) -> None:
        base_h = 320 if self._show_transcript else 144
        extra_h = 40 if self._show_manual_input else 0
        self.setFixedSize(420, base_h + extra_h)
        self._dock_bottom_right()

    def _toggle_transcript(self) -> None:
        self._show_transcript = not self._show_transcript
        self._captions_wrap.setVisible(self._show_transcript)
        self._update_window_size()

    def _toggle_manual_input(self) -> None:
        self._show_manual_input = not self._show_manual_input
        self._input_row.setVisible(self._show_manual_input)
        self._update_window_size()
        if self._show_manual_input:
            self.activateWindow()
            self._manual_input.setFocus()

    def _send_manual_text(self) -> None:
        text = self._manual_input.text().strip()
        if not text:
            return
        if not self._engine.is_running:
            self._start_call_session()
        if self._engine.send_text_message(text):
            self._manual_input.clear()

    def _open_settings(self) -> None:
        # Non-modal so active AI voice call & waveform continue uninterrupted while editing settings
        if self._settings_dlg is not None and self._settings_dlg.isVisible():
            self._settings_dlg.raise_()
            self._settings_dlg.activateWindow()
            return

        dlg = SettingsDialog(
            self,
            active_mode=self._mode,
            on_preview_appearance=self._card.set_appearance,
        )
        dlg.settings_saved.connect(self._on_settings_saved)
        dlg.finished.connect(self._on_settings_closed)
        self._settings_dlg = dlg
        dlg.show()

    def _on_settings_saved(self, engine_changed: bool, selected_mode: str) -> None:
        latest = reload_settings()
        self._mode = selected_mode  # type: ignore[assignment]
        self._lang = latest.ui_language
        self._mode_btn.setText(_format_mode_pill(self._mode, latest))
        if latest.active_persona_plugin != self._active_role_id:
            self._activate_role_ui_session(latest.active_persona_plugin)
        self._card.set_appearance(latest.ui_opacity, latest.ui_theme)
        self._set_call_button_active(self._engine.is_running)
        self._manual_input.setPlaceholderText(self._tr("manual_input_placeholder"))
        self._send_btn.setText(self._tr("send_btn"))
        if self._current_state == "idle":
            self._status_lbl.setText(self._tr("ready"))
        if engine_changed and self._engine.is_running:
            # Deferred reload: never interrupts current AI response or tool execution
            self._engine.request_deferred_reload(self._mode)

    def _on_settings_closed(self) -> None:
        # Revert unsaved appearance preview if closed without saving
        latest = reload_settings()
        self._card.set_appearance(latest.ui_opacity, latest.ui_theme)
        self._settings_dlg = None

    def _on_state_changed(self, state: str) -> None:
        self._current_state = state
        self._waveform.set_state(state)
        self._apply_status_pill_style(state)

        if state in ("thinking", "connecting"):
            self._state_started_ts = time.monotonic()
            self._refresh_status_pill()
            if not self._elapsed_timer.isActive():
                self._elapsed_timer.start()
        else:
            self._elapsed_timer.stop()
            self._custom_status_note = ""
            labels = {
                "idle": self._tr("ready"),
                "listening": self._tr("listening"),
                "speaking": self._tr("speaking"),
                "muted": self._tr("muted"),
            }
            self._status_lbl.setText(labels.get(state, state))

        if state == "idle":
            self._set_call_button_active(False)

    def _on_speech_triggered(self, active: bool) -> None:
        self._waveform.set_triggered(active)
        if self._current_state == "listening":
            self._status_lbl.setText(self._tr("listening_active") if active else self._tr("listening"))

    def _on_status_note(self, note: str) -> None:
        self._custom_status_note = note
        if note and self._current_state == "connecting":
            self._refresh_status_pill()

    def _scroll_captions_to_bottom(self) -> None:
        bar = self._captions_wrap.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_user_transcript(self, text: str, is_final: bool) -> None:
        prefix = "You: " if is_final else "You (live): "
        self._user_caption.setText(f"{prefix}{text}")
        self._scroll_captions_to_bottom()
        if is_final and text.strip():
            self._session_messages.append({"role": "user", "text": text.strip(), "subtitle": ""})
            if self._session_dlg and self._session_dlg.isVisible():
                self._session_dlg.refresh(self._session_messages)

    def _on_ai_transcript(self, text: str, is_final: bool) -> None:
        self._ai_caption.setText(text)
        self._scroll_captions_to_bottom()
        if is_final and text.strip():
            self._session_messages.append(
                {
                    "role": "assistant",
                    "text": text.strip(),
                    "subtitle": self._latest_turn_subtitle,
                }
            )
            if self._session_dlg and self._session_dlg.isVisible():
                self._session_dlg.refresh(self._session_messages)

    def _on_ai_subtitle(self, text: str) -> None:
        cleaned = text.strip()
        self._latest_turn_subtitle = cleaned
        if cleaned:
            self._ai_subtitle.setText(cleaned)
            self._ai_subtitle.show()
            self._scroll_captions_to_bottom()
            if self._session_messages and self._session_messages[-1].get("role") == "assistant":
                self._session_messages[-1]["subtitle"] = cleaned
                if self._session_dlg and self._session_dlg.isVisible():
                    self._session_dlg.refresh(self._session_messages)
        else:
            self._ai_subtitle.setText("")
            self._ai_subtitle.hide()

    def _on_ui_card_updated(self, payload: object) -> None:
        if payload is None:
            for w in self._plugin_cards.values():
                self._cards_layout.removeWidget(w)
                w.deleteLater()
            self._plugin_cards.clear()
            self._cards_wrap.hide()
            return

        if isinstance(payload, str):
            existing = self._plugin_cards.pop(payload, None)
            if existing is not None:
                self._cards_layout.removeWidget(existing)
                existing.deleteLater()
            if not self._plugin_cards:
                self._cards_wrap.hide()
            return

        if isinstance(payload, UICard):
            card_w = self._plugin_cards.get(payload.card_id)
            if card_w is None:
                card_w = QWidget()
                card_w.setObjectName("PluginCard")
                c_lay = QVBoxLayout(card_w)
                c_lay.setContentsMargins(9, 6, 9, 6)
                c_lay.setSpacing(2)
                title_lbl = QLabel()
                title_lbl.setStyleSheet("color: #cbd5e1; font-size: 10px; font-weight: 700; border: none; background: transparent;")
                body_lbl = QLabel()
                body_lbl.setWordWrap(True)
                body_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
                body_lbl.setStyleSheet("color: #e2e8f0; font-size: 11px; border: none; background: transparent;")
                c_lay.addWidget(title_lbl)
                c_lay.addWidget(body_lbl)
                card_w._title_lbl = title_lbl  # type: ignore[attr-defined]
                card_w._body_lbl = body_lbl  # type: ignore[attr-defined]
                self._plugin_cards[payload.card_id] = card_w
                self._cards_layout.addWidget(card_w)

            accent = payload.accent or "#6366f1"
            card_w.setStyleSheet(
                f"QWidget#PluginCard {{ background: rgba(15, 23, 42, 0.62); border: 1px solid rgba(148, 163, 184, 0.22); "
                f"border-left: 3px solid {accent}; border-radius: 8px; }}"
            )
            card_w._title_lbl.setText(payload.title)  # type: ignore[attr-defined]
            card_w._title_lbl.setVisible(bool(payload.title.strip()))  # type: ignore[attr-defined]
            card_w._body_lbl.setText(payload.text)  # type: ignore[attr-defined]
            self._cards_wrap.show()
            self._scroll_captions_to_bottom()

    def _on_spectrum_updated(self, bands: list[float]) -> None:
        self._waveform.set_spectrum(bands)

    def _on_tool_executed(self, label: str) -> None:
        self._status_lbl.setText(label[:26])

    def _on_error(self, message: str) -> None:
        self._ai_caption.setText(f"⚠ {message}")

    # Drag support
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_pos = QCursor.pos() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self.move(QCursor.pos() - self._drag_pos)

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        self._drag_pos = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._elapsed_timer.stop()
        self._engine.stop()
        super().closeEvent(event)


def main() -> None:
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    win = FloatingTutorWindow()

    hotkey_filter: WinHotkeyFilter | None = None
    if sys.platform == "win32":
        hotkey_filter = WinHotkeyFilter(win.toggle_visibility)
        app.installNativeEventFilter(hotkey_filter)
        ctypes.windll.user32.RegisterHotKey(None, HOTKEY_ID, MOD_ALT, VK_SPACE)

    win.show()
    try:
        exit_code = app.exec()
    finally:
        if sys.platform == "win32":
            ctypes.windll.user32.UnregisterHotKey(None, HOTKEY_ID)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
