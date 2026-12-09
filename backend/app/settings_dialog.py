"""Clean 4-section sidebar Settings dialog for the Dual-Mode AI Voice Tutor."""

from __future__ import annotations

import threading
from collections.abc import Callable

import httpx
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import (
    LLM_PROVIDER_PRESETS,
    STT_PROVIDER_PRESETS,
    LLMProvider,
    STTProvider,
    TTSPriority,
    TutorMode,
    UITheme,
    reload_settings,
)
from app.history_store import HistoryStore
from app.key_store import (
    ManagedKeyName,
    delete_managed_key,
    get_keys_status,
    set_managed_key,
    update_env_settings,
)
from app.mcp_client import list_mcp_servers
from app.plugin_manager import get_plugin_manager
from app.prompt_loader import get_prompt_profile, list_prompt_profiles
from app.ui_widgets import EDGE_VOICES, PROVIDER_SHORT_LABELS, THEME_OPTIONS


def _fetch_ollama_models(base_url: str) -> list[str]:
    """Query local Ollama for installed models (fast timeout so UI never blocks)."""
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    try:
        resp = httpx.get(f"{root}/api/tags", timeout=1.5)
        if resp.status_code == 200:
            data = resp.json()
            return [m["name"] for m in data.get("models", []) if m.get("name")]
    except Exception:
        pass
    return []


def _make_section_card(title: str) -> tuple[QFrame, QVBoxLayout]:
    """Create a sleek dark card container with a subtle header."""
    card = QFrame()
    card.setObjectName("SectionCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(10)
    if title:
        lbl = QLabel(title)
        lbl.setObjectName("CardTitle")
        lay.addWidget(lbl)
    return card, lay


def _wrap_scroll(inner: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setStyleSheet(
        """
        QScrollArea { border: none; background: transparent; }
        QScrollBar:vertical { background: transparent; width: 6px; margin: 2px 0; }
        QScrollBar::handle:vertical { background: rgba(148, 163, 184, 0.30); border-radius: 3px; min-height: 24px; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
        """
    )
    scroll.setWidget(inner)
    return scroll


class SettingsDialog(QDialog):
    """Streamlined non-blocking Settings dialog with left sidebar navigation."""

    settings_saved = Signal(bool, str)  # (engine_settings_changed, selected_mode)
    _ollama_models_loaded = Signal(list)

    def __init__(
        self,
        parent: QWidget | None = None,
        active_mode: TutorMode = "modular",
        on_preview_appearance: Callable[[int, UITheme], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tutor Settings · 設定")
        self.setModal(False)
        self.resize(650, 510)
        self.engine_settings_changed = False
        self.selected_mode: TutorMode = active_mode
        self._on_preview_appearance = on_preview_appearance
        self._key_containers: dict[ManagedKeyName, QVBoxLayout] = {}
        self._key_err_labels: dict[ManagedKeyName, QLabel] = {}
        self._ollama_installed: list[str] = []
        self._nav_buttons: list[QPushButton] = []
        self._ollama_models_loaded.connect(self._on_ollama_models_loaded)

        self.setStyleSheet(
            """
            QDialog { background: #090e1a; color: #f8fafc; font-family: 'Segoe UI', 'Microsoft JhengHei UI'; }
            QFrame#Sidebar {
                background: #0d1424;
                border: 1px solid rgba(148, 163, 184, 0.14);
                border-radius: 12px;
            }
            QFrame#SectionCard {
                background: #0f172a;
                border: 1px solid rgba(148, 163, 184, 0.14);
                border-radius: 12px;
            }
            QLabel#CardTitle {
                color: #f8fafc;
                font-size: 13px;
                font-weight: 700;
            }
            QLabel, QCheckBox { color: #cbd5e1; font-size: 12px; }
            QCheckBox { spacing: 8px; }
            QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox {
                background: #020617;
                color: #f8fafc;
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 8px;
                padding: 5px 10px;
                font-size: 12px;
            }
            QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus {
                border: 1px solid rgba(99, 102, 241, 0.75);
            }
            QPushButton {
                background: #1e293b;
                color: #e2e8f0;
                border: 1px solid rgba(148, 163, 184, 0.20);
                border-radius: 8px;
                padding: 6px 12px;
                font-weight: 600;
                font-size: 12px;
            }
            QPushButton:hover { background: #273549; }
            QPushButton#NavBtn {
                background: transparent;
                border: none;
                border-radius: 8px;
                text-align: left;
                padding: 9px 12px;
                color: #94a3b8;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton#NavBtn:hover { background: rgba(148, 163, 184, 0.10); color: #e2e8f0; }
            QPushButton#NavBtn[active="true"] {
                background: rgba(99, 102, 241, 0.20);
                color: #e0e7ff;
                border: 1px solid rgba(99, 102, 241, 0.38);
            }
            """
        )

        self._settings = reload_settings()
        self._ollama_installed = [self._settings.ollama_model] if self._settings.ollama_model else []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(12)

        body_row = QHBoxLayout()
        body_row.setSpacing(12)

        # Left Sidebar Navigation
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(144)
        side_lay = QVBoxLayout(sidebar)
        side_lay.setContentsMargins(8, 10, 8, 10)
        side_lay.setSpacing(4)

        nav_items = [
            "角色與外掛",
            "模型與語音",
            "收音與外觀",
            "對話紀錄",
        ]
        for idx, label in enumerate(nav_items):
            btn = QPushButton(label)
            btn.setObjectName("NavBtn")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._select_page(i))
            side_lay.addWidget(btn)
            self._nav_buttons.append(btn)
        side_lay.addStretch()

        self._pages = QStackedWidget()
        self._build_role_plugins_page()
        self._build_engine_page()
        self._build_audio_appearance_page()
        self._build_history_page()

        body_row.addWidget(sidebar)
        body_row.addWidget(self._pages, 1)
        root.addLayout(body_row, 1)

        # Footer
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self._saved_note = QLabel("")
        self._saved_note.setStyleSheet("color: #34d399; font-weight: 600; font-size: 12px;")

        save_btn = QPushButton("儲存並套用")
        save_btn.setCursor(Qt.PointingHandCursor)
        save_btn.setStyleSheet(
            "background: #10b981; color: #052e16; border: none; padding: 7px 18px; border-radius: 8px; font-weight: 700;"
        )
        save_btn.clicked.connect(self._save_all)

        close_btn = QPushButton("關閉")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.accept)

        footer.addWidget(self._saved_note, 1)
        footer.addWidget(save_btn)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        self._select_page(0)
        self._sync_summary()
        self._sync_role_plugin_hints()

        threading.Thread(
            target=lambda: self._ollama_models_loaded.emit(
                _fetch_ollama_models(self._settings.ollama_base_url)
            ),
            daemon=True,
        ).start()

    def _select_page(self, index: int) -> None:
        self._pages.setCurrentIndex(index)
        for i, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", "true" if i == index else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    # --- Page 1: Role, Mode & Plugins ---
    def _build_role_plugins_page(self) -> None:
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        # Card 1: Mode & Role
        card1, c1_lay = _make_section_card("通話模式與角色")
        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self._mode_combo = QComboBox()
        self._mode_combo.addItem("組合式管線 (STT + LLM + TTS)", "modular")
        self._mode_combo.addItem("Gemini Live (端到端原生語音)", "gemini_live")
        m_idx = self._mode_combo.findData(self.selected_mode)
        if m_idx >= 0:
            self._mode_combo.setCurrentIndex(m_idx)
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)

        self._persona_combo = QComboBox()
        for prof in list_prompt_profiles():
            self._persona_combo.addItem(f"{prof.icon} {prof.name}", prof.id)
        pr_idx = self._persona_combo.findData(self._settings.active_persona_plugin)
        if pr_idx >= 0:
            self._persona_combo.setCurrentIndex(pr_idx)
        self._persona_combo.currentIndexChanged.connect(self._sync_role_plugin_hints)

        form.addRow("通話模式:", self._mode_combo)
        form.addRow("AI 角色:", self._persona_combo)
        c1_lay.addLayout(form)

        # Compact 1-line live pipeline summary pill
        self._pipeline_pill = QLabel("")
        self._pipeline_pill.setWordWrap(True)
        self._pipeline_pill.setStyleSheet(
            "background: rgba(16, 185, 129, 0.10); color: #6ee7b7; "
            "border: 1px solid rgba(52, 211, 153, 0.28); border-radius: 8px; "
            "padding: 7px 10px; font-size: 11px; font-weight: 600;"
        )
        c1_lay.addWidget(self._pipeline_pill)
        lay.addWidget(card1)

        # Card 2: Plugins & MCP
        card2, c2_lay = _make_section_card("外掛與外部工具 (Plugins · MCP)")
        pm = get_plugin_manager()
        pm.reload()
        self._tool_plugin_checks: dict[str, QCheckBox] = {}
        self._tool_plugin_titles: dict[str, str] = {}
        enabled_set = set(self._settings.enabled_tool_plugin_list)
        for tp in pm.list_tool_plugins():
            base_title = f"{tp.icon} {tp.name}"
            chk = QCheckBox(base_title)
            chk.setToolTip(tp.description)
            chk.setChecked(tp.id in enabled_set)
            self._tool_plugin_checks[tp.id] = chk
            self._tool_plugin_titles[tp.id] = base_title
            c2_lay.addWidget(chk)

        self._mcp_checks: dict[str, QCheckBox] = {}
        enabled_mcp_set = set(self._settings.enabled_mcp_server_list)
        mcp_servers = list_mcp_servers()
        if mcp_servers:
            for srv in mcp_servers:
                chk = QCheckBox(f"MCP: {srv.id}" + (f" ({srv.description})" if srv.description else ""))
                chk.setChecked(srv.id in enabled_mcp_set)
                self._mcp_checks[srv.id] = chk
                c2_lay.addWidget(chk)
        else:
            mcp_hint = QLabel("外部 MCP：可於 backend/mcp/mcp_servers.json 加入第三方 stdio MCP Server")
            mcp_hint.setWordWrap(True)
            mcp_hint.setStyleSheet("color: #64748b; font-size: 11px; padding-top: 2px;")
            c2_lay.addWidget(mcp_hint)

        lay.addWidget(card2)
        lay.addStretch()
        self._pages.addWidget(_wrap_scroll(inner))

    def _sync_role_plugin_hints(self) -> None:
        role_id = str(self._persona_combo.currentData() or "")
        profile = get_prompt_profile(role_id)
        excluded = set(profile.exclude_plugins) if profile else set()
        for pid, chk in self._tool_plugin_checks.items():
            base = self._tool_plugin_titles[pid]
            if pid in excluded:
                chk.setText(f"{base}  (此角色自動停用)")
                chk.setStyleSheet("color: #64748b;")
            else:
                chk.setText(base)
                chk.setStyleSheet("color: #cbd5e1;")

    # --- Page 2: Engine (Modular STT/LLM/TTS + Gemini Live) ---
    def _build_engine_page(self) -> None:
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        # Modular LLM Card
        self._modular_llm_card, llm_lay = _make_section_card("思考模型 (LLM)")
        llm_form = QFormLayout()
        llm_form.setSpacing(8)
        llm_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self._llm_provider_combo = QComboBox()
        for p_id, meta in LLM_PROVIDER_PRESETS.items():
            self._llm_provider_combo.addItem(meta["label"], p_id)
        p_idx = self._llm_provider_combo.findData(self._settings.llm_provider)
        if p_idx >= 0:
            self._llm_provider_combo.setCurrentIndex(p_idx)
        self._llm_provider_combo.currentIndexChanged.connect(self._on_llm_provider_changed)

        self._llm_model_combo = QComboBox()
        self._llm_model_combo.setEditable(True)
        self._llm_model_combo.currentTextChanged.connect(self._sync_summary)

        self._llm_url_edit = QLineEdit()

        self._turns_spin = QSpinBox()
        self._turns_spin.setRange(6, 40)
        self._turns_spin.setValue(self._settings.max_history_turns)

        llm_form.addRow("供應商:", self._llm_provider_combo)
        llm_form.addRow("模型:", self._llm_model_combo)
        llm_form.addRow("Base URL:", self._llm_url_edit)
        llm_form.addRow("記憶輪數:", self._turns_spin)
        llm_lay.addLayout(llm_form)

        self._cloud_key_widget = self._build_single_key_widget(
            "HYBRID_LLM_API_KEY",
            "雲端 LLM API Key (僅可新增或刪除)",
        )
        llm_lay.addWidget(self._cloud_key_widget)
        self._populate_llm_fields(initial=True)
        lay.addWidget(self._modular_llm_card)

        # Modular STT + TTS Card
        self._modular_audio_card, aud_lay = _make_section_card("語音辨識 (STT) 與合成 (TTS)")
        aud_form = QFormLayout()
        aud_form.setSpacing(8)
        aud_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self._stt_provider_combo = QComboBox()
        for sp_id, sp_meta in STT_PROVIDER_PRESETS.items():
            self._stt_provider_combo.addItem(sp_meta["label"], sp_id)
        sp_idx = self._stt_provider_combo.findData(self._settings.stt_provider)
        if sp_idx >= 0:
            self._stt_provider_combo.setCurrentIndex(sp_idx)
        self._stt_provider_combo.currentIndexChanged.connect(self._on_stt_provider_changed)

        self._stt_model_combo = QComboBox()
        for m in ("tiny", "base", "small", "medium", "large-v3-turbo"):
            self._stt_model_combo.addItem(m)
        self._stt_model_combo.setCurrentText(self._settings.stt_model)
        self._stt_model_combo.currentTextChanged.connect(self._sync_summary)

        self._stt_device_combo = QComboBox()
        for d in ("cuda", "cpu"):
            self._stt_device_combo.addItem(d)
        self._stt_device_combo.setCurrentText(self._settings.stt_device)
        self._stt_device_combo.currentTextChanged.connect(self._sync_summary)

        self._stt_compute_combo = QComboBox()
        self._stt_compute_combo.addItem("int8 (省顯存)", "int8")
        self._stt_compute_combo.addItem("float16 (高精度)", "float16")
        c_idx = self._stt_compute_combo.findData(self._settings.stt_compute_type)
        if c_idx >= 0:
            self._stt_compute_combo.setCurrentIndex(c_idx)
        self._stt_compute_combo.currentIndexChanged.connect(self._sync_summary)

        self._stt_local_wrap = QWidget()
        stt_row = QHBoxLayout(self._stt_local_wrap)
        stt_row.setContentsMargins(0, 0, 0, 0)
        stt_row.setSpacing(6)
        stt_row.addWidget(self._stt_model_combo, 2)
        stt_row.addWidget(self._stt_device_combo, 1)
        stt_row.addWidget(self._stt_compute_combo, 1)

        self._stt_cloud_model_combo = QComboBox()
        self._stt_cloud_model_combo.setEditable(True)
        for cm in ("whisper-large-v3-turbo", "whisper-large-v3", "gpt-4o-transcribe", "whisper-1"):
            self._stt_cloud_model_combo.addItem(cm)
        self._stt_cloud_model_combo.setCurrentText(self._settings.stt_cloud_model)
        self._stt_cloud_model_combo.currentTextChanged.connect(self._sync_summary)

        self._stt_cloud_url_edit = QLineEdit(self._settings.stt_cloud_base_url)

        self._stt_cloud_wrap = QWidget()
        stt_cloud_lay = QVBoxLayout(self._stt_cloud_wrap)
        stt_cloud_lay.setContentsMargins(0, 0, 0, 0)
        stt_cloud_lay.setSpacing(6)
        stt_cloud_top = QHBoxLayout()
        stt_cloud_top.setSpacing(6)
        stt_cloud_top.addWidget(self._stt_cloud_model_combo, 1)
        stt_cloud_top.addWidget(self._stt_cloud_url_edit, 1)
        stt_cloud_lay.addLayout(stt_cloud_top)
        stt_cloud_lay.addWidget(
            self._build_single_key_widget(
                "STT_CLOUD_API_KEY",
                "雲端 STT API Key (Groq / OpenAI；若已設 OpenAI LLM Key 可留空共用)",
            )
        )

        self._tts_cloud_chk = QCheckBox("雲端 Edge-TTS (廣東話 / 中英混讀)")
        self._tts_cloud_chk.setChecked(self._settings.tts_cloud_enabled)
        self._tts_cloud_chk.toggled.connect(self._on_tts_controls_changed)

        self._edge_voice_combo = QComboBox()
        for voice_id, label in EDGE_VOICES:
            self._edge_voice_combo.addItem(label, voice_id)
        v_idx = self._edge_voice_combo.findData(self._settings.edge_tts_voice)
        if v_idx >= 0:
            self._edge_voice_combo.setCurrentIndex(v_idx)

        self._tts_local_chk = QCheckBox("本地 Kokoro-82M (離線備援)")
        self._tts_local_chk.setChecked(self._settings.tts_local_enabled)
        self._tts_local_chk.toggled.connect(self._on_tts_controls_changed)

        self._tts_priority_combo = QComboBox()
        self._tts_priority_combo.addItem("優先雲端 (Edge → Kokoro)", "cloud_first")
        self._tts_priority_combo.addItem("優先本地 (Kokoro → Edge)", "local_first")
        pr_idx = self._tts_priority_combo.findData(self._settings.tts_priority)
        if pr_idx >= 0:
            self._tts_priority_combo.setCurrentIndex(pr_idx)
        self._tts_priority_combo.currentIndexChanged.connect(self._sync_summary)

        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(0.75, 1.35)
        self._speed_spin.setSingleStep(0.05)
        self._speed_spin.setSuffix(" x")
        self._speed_spin.setValue(self._settings.kokoro_speed)

        aud_form.addRow("STT 來源:", self._stt_provider_combo)
        aud_form.addRow("本地 Whisper:", self._stt_local_wrap)
        aud_form.addRow("雲端 STT:", self._stt_cloud_wrap)
        aud_form.addRow(self._tts_cloud_chk)
        aud_form.addRow("Edge 聲線:", self._edge_voice_combo)
        aud_form.addRow(self._tts_local_chk)
        aud_form.addRow("TTS 優先:", self._tts_priority_combo)
        aud_form.addRow("預設語速:", self._speed_spin)
        aud_lay.addLayout(aud_form)
        lay.addWidget(self._modular_audio_card)

        # Gemini Live Card
        self._gemini_card, gem_lay = _make_section_card("Gemini Live (端到端原生語音)")
        gem_form = QFormLayout()
        gem_form.setSpacing(8)
        gem_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self._gemini_model_edit = QLineEdit(self._settings.gemini_live_model)
        self._gemini_model_edit.textChanged.connect(self._sync_summary)

        self._gemini_voice_combo = QComboBox()
        for v in ("Aoede", "Puck", "Charon", "Kore", "Fenrir"):
            self._gemini_voice_combo.addItem(v)
        self._gemini_voice_combo.setCurrentText(self._settings.gemini_live_voice)
        self._gemini_voice_combo.currentTextChanged.connect(self._sync_summary)

        self._gemini_thinking_spin = QSpinBox()
        self._gemini_thinking_spin.setRange(0, 4096)
        self._gemini_thinking_spin.setSingleStep(128)
        self._gemini_thinking_spin.setValue(self._settings.gemini_thinking_budget)

        gem_form.addRow("Live 模型:", self._gemini_model_edit)
        gem_form.addRow("原生聲線:", self._gemini_voice_combo)
        gem_form.addRow("Thinking Budget:", self._gemini_thinking_spin)
        gem_lay.addLayout(gem_form)
        gem_lay.addWidget(
            self._build_single_key_widget("GOOGLE_API_KEY", "Google Gemini API Key")
        )
        lay.addWidget(self._gemini_card)

        self._on_stt_provider_changed(initial=True)
        self._on_tts_controls_changed()
        self._sync_engine_visibility()
        lay.addStretch()
        self._pages.addWidget(_wrap_scroll(inner))

    def _sync_engine_visibility(self) -> None:
        is_modular = self.selected_mode == "modular"
        if hasattr(self, "_modular_llm_card"):
            self._modular_llm_card.setVisible(is_modular)
            self._modular_audio_card.setVisible(is_modular)
            self._gemini_card.setVisible(not is_modular)

    # --- Page 3: Audio VAD & Appearance ---
    def _build_audio_appearance_page(self) -> None:
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)

        vad_card, vad_lay = _make_section_card("收音與打斷靈敏度")
        vad_form = QFormLayout()
        vad_form.setSpacing(9)
        vad_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self._silence_spin = QDoubleSpinBox()
        self._silence_spin.setRange(0.4, 3.5)
        self._silence_spin.setSingleStep(0.05)
        self._silence_spin.setSuffix(" s")
        self._silence_spin.setValue(self._settings.silence_timeout_sec)

        self._vad_spin = QDoubleSpinBox()
        self._vad_spin.setRange(0.15, 0.85)
        self._vad_spin.setSingleStep(0.02)
        self._vad_spin.setValue(self._settings.vad_threshold)

        self._barge_spin = QDoubleSpinBox()
        self._barge_spin.setRange(0.30, 0.95)
        self._barge_spin.setSingleStep(0.02)
        self._barge_spin.setValue(self._settings.barge_in_threshold)

        vad_form.addRow("停頓送出秒數:", self._silence_spin)
        vad_form.addRow("VAD 收音臨界值:", self._vad_spin)
        vad_form.addRow("插話打斷臨界值:", self._barge_spin)
        vad_lay.addLayout(vad_form)
        lay.addWidget(vad_card)

        wake_card, wake_lay = _make_section_card("喚醒詞模式 (叫名才回應)")
        wake_form = QFormLayout()
        wake_form.setSpacing(8)
        wake_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self._wake_enabled_chk = QCheckBox("僅在呼叫 AI 名稱時才送出給模型回應")
        self._wake_enabled_chk.setChecked(self._settings.wake_word_enabled)
        self._wake_enabled_chk.toggled.connect(self._on_wake_controls_changed)

        self._wake_custom_edit = QLineEdit(self._settings.wake_word_custom)
        self._wake_custom_edit.setPlaceholderText("留空自動用角色名 (如 Nova, 諾娃 / Alex)")

        self._wake_followup_spin = QDoubleSpinBox()
        self._wake_followup_spin.setRange(0.0, 60.0)
        self._wake_followup_spin.setSingleStep(5.0)
        self._wake_followup_spin.setSuffix(" s")
        self._wake_followup_spin.setToolTip("喚醒後多少秒內追問免再叫名（設為 0 代表每句必叫名）")
        self._wake_followup_spin.setValue(self._settings.wake_followup_sec)

        wake_form.addRow(self._wake_enabled_chk)
        wake_form.addRow("自訂名稱:", self._wake_custom_edit)
        wake_form.addRow("連續追問窗口:", self._wake_followup_spin)
        wake_lay.addLayout(wake_form)
        self._on_wake_controls_changed()
        lay.addWidget(wake_card)

        ui_card, ui_lay = _make_section_card("懸浮視窗外觀與語言")
        ui_form = QFormLayout()
        ui_form.setSpacing(9)
        ui_form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        opacity_row = QHBoxLayout()
        self._opacity_slider = QSlider(Qt.Horizontal)
        self._opacity_slider.setRange(35, 100)
        self._opacity_slider.setValue(self._settings.ui_opacity)
        self._opacity_lbl = QLabel(f"{self._settings.ui_opacity}%")
        self._opacity_lbl.setFixedWidth(38)
        self._opacity_slider.valueChanged.connect(self._on_appearance_control_changed)
        opacity_row.addWidget(self._opacity_slider, 1)
        opacity_row.addWidget(self._opacity_lbl)

        self._theme_combo = QComboBox()
        for theme_id, label in THEME_OPTIONS:
            self._theme_combo.addItem(label, theme_id)
        t_idx = self._theme_combo.findData(self._settings.ui_theme)
        if t_idx >= 0:
            self._theme_combo.setCurrentIndex(t_idx)
        self._theme_combo.currentIndexChanged.connect(self._on_appearance_control_changed)

        self._lang_combo = QComboBox()
        self._lang_combo.addItem("繁體中文 (香港)", "zh-HK")
        self._lang_combo.addItem("English", "en")
        l_idx = self._lang_combo.findData(self._settings.ui_language)
        if l_idx >= 0:
            self._lang_combo.setCurrentIndex(l_idx)

        ui_form.addRow("背景透明度:", opacity_row)
        ui_form.addRow("動態主題:", self._theme_combo)
        ui_form.addRow("介面語言:", self._lang_combo)
        ui_lay.addLayout(ui_form)
        lay.addWidget(ui_card)

        lay.addStretch()
        self._pages.addWidget(_wrap_scroll(inner))

    # --- Page 4: Conversation History (Filtered by Role + Per-Session) ---
    def _build_history_page(self) -> None:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)

        self._history_role_combo = QComboBox()
        self._history_role_combo.addItem("全部角色", "")
        for prof in list_prompt_profiles():
            short_name = prof.name.split("(")[0].strip()
            self._history_role_combo.addItem(f"{prof.icon} {short_name}", prof.id)
        self._history_role_combo.currentIndexChanged.connect(self._populate_history)

        clear_all_btn = QPushButton("清空")
        clear_all_btn.setCursor(Qt.PointingHandCursor)
        clear_all_btn.setToolTip("清空目前篩選角色的對話紀錄")
        clear_all_btn.setStyleSheet(
            "background: rgba(239,68,68,0.18); color: #fecaca; border: 1px solid rgba(248,113,113,0.35); padding: 4px 12px;"
        )
        clear_all_btn.clicked.connect(self._clear_all_history)

        header.addWidget(self._history_role_combo, 1)
        header.addWidget(clear_all_btn)
        lay.addLayout(header)

        self._expanded_sessions: set[str] = set()
        self._history_box = QWidget()
        self._history_box.setStyleSheet("background: transparent;")
        self._history_lay = QVBoxLayout(self._history_box)
        self._history_lay.setContentsMargins(0, 0, 4, 0)
        self._history_lay.setSpacing(8)
        lay.addWidget(_wrap_scroll(self._history_box), 1)

        self._populate_history()
        self._pages.addWidget(page)

    @staticmethod
    def _format_role_badge(persona: str) -> str:
        norm = HistoryStore._normalize_persona(persona)
        for prof in list_prompt_profiles():
            if prof.id == norm:
                return f"{prof.icon} {prof.name.split('(')[0].strip()}"
        return f"💬 {norm}"

    def _populate_history(self) -> None:
        self._clear_layout(self._history_lay)
        role_filter = str(self._history_role_combo.currentData() or "")
        store = HistoryStore(reload_settings().resolved_mistakes_dir)
        sessions = store.list_sessions(persona=role_filter or None)
        if not sessions:
            empty = QLabel("此角色尚無歷史對話紀錄。" if role_filter else "尚無歷史對話紀錄。")
            empty.setStyleSheet("color: #64748b; padding: 16px;")
            self._history_lay.addWidget(empty)
        else:
            for sess in sessions:
                card = QFrame()
                card.setObjectName("SectionCard")
                c_lay = QVBoxLayout(card)
                c_lay.setContentsMargins(10, 8, 10, 8)
                c_lay.setSpacing(4)

                top = QHBoxLayout()
                role_tag = self._format_role_badge(sess.persona)
                meta = QLabel(f"{sess.started_at} · {role_tag} · #{sess.id[:6]} ({len(sess.messages)} 句)")
                meta.setStyleSheet("color: #94a3b8; font-size: 11px;")
                top.addWidget(meta, 1)

                is_expanded = sess.id in self._expanded_sessions
                if len(sess.messages) > 4:
                    exp_btn = QPushButton("收起" if is_expanded else "全部")
                    exp_btn.setFixedHeight(22)
                    exp_btn.setStyleSheet(
                        "background: rgba(99,102,241,0.18); color: #c7d2fe; border: 1px solid rgba(129,140,248,0.35); padding: 1px 8px; font-size: 11px;"
                    )
                    exp_btn.clicked.connect(lambda _=False, sid=sess.id: self._toggle_session_expand(sid))
                    top.addWidget(exp_btn)

                del_btn = QPushButton("刪除")
                del_btn.setFixedHeight(22)
                del_btn.setStyleSheet(
                    "background: rgba(239,68,68,0.16); color: #fecaca; border: 1px solid rgba(248,113,113,0.3); padding: 1px 8px; font-size: 11px;"
                )
                del_btn.clicked.connect(lambda _=False, sid=sess.id: self._delete_history_session(sid))
                top.addWidget(del_btn)
                c_lay.addLayout(top)

                visible_msgs = sess.messages if is_expanded else sess.messages[-4:]
                for msg in visible_msgs:
                    prefix = "You" if msg.role == "user" else "AI"
                    text_body = msg.text if is_expanded else msg.text[:140]
                    line = QLabel(f"{prefix}: {text_body}")
                    line.setWordWrap(True)
                    line.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    color = "#6ee7b7" if msg.role == "user" else "#e2e8f0"
                    line.setStyleSheet(f"color: {color}; font-size: 11px;")
                    c_lay.addWidget(line)
                self._history_lay.addWidget(card)
        self._history_lay.addStretch()

    def _toggle_session_expand(self, session_id: str) -> None:
        if session_id in self._expanded_sessions:
            self._expanded_sessions.remove(session_id)
        else:
            self._expanded_sessions.add(session_id)
        self._populate_history()

    def _delete_history_session(self, session_id: str) -> None:
        self._expanded_sessions.discard(session_id)
        HistoryStore(reload_settings().resolved_mistakes_dir).delete_session(session_id)
        self._populate_history()

    def _clear_all_history(self) -> None:
        role_filter = str(self._history_role_combo.currentData() or "")
        HistoryStore(reload_settings().resolved_mistakes_dir).clear_all(persona=role_filter or None)
        self._expanded_sessions.clear()
        self._populate_history()

    # --- Helpers & Signals ---
    def _on_ollama_models_loaded(self, models: list[str]) -> None:
        if not models:
            return
        self._ollama_installed = models
        if self._llm_provider_combo.currentData() == "ollama":
            cur = self._llm_model_combo.currentText().strip()
            self._llm_model_combo.blockSignals(True)
            self._llm_model_combo.clear()
            items = list(models)
            if cur and cur not in items:
                items.insert(0, cur)
            for m in items:
                self._llm_model_combo.addItem(m)
            if cur:
                self._llm_model_combo.setCurrentText(cur)
            self._llm_model_combo.blockSignals(False)

    def _on_mode_changed(self) -> None:
        self.selected_mode = self._mode_combo.currentData()
        self._sync_engine_visibility()
        self._sync_summary()

    def _populate_llm_fields(self, *, initial: bool) -> None:
        provider: LLMProvider = self._llm_provider_combo.currentData()
        preset = LLM_PROVIDER_PRESETS[provider]

        self._llm_model_combo.blockSignals(True)
        self._llm_model_combo.clear()
        if provider == "ollama":
            models = list(self._ollama_installed)
            cur_model = self._settings.ollama_model if initial else (models[0] if models else preset["default_model"])
            if cur_model and cur_model not in models:
                models.insert(0, cur_model)
            for m in models:
                self._llm_model_combo.addItem(m)
            self._llm_model_combo.setCurrentText(cur_model)
            self._llm_url_edit.setText(self._settings.ollama_base_url if initial else preset["base_url"])
            self._cloud_key_widget.setVisible(False)
        else:
            cur_model = (
                self._settings.hybrid_llm_model
                if initial and self._settings.llm_provider == provider
                else preset["default_model"]
            )
            cur_url = (
                self._settings.hybrid_llm_base_url
                if initial and self._settings.llm_provider == provider
                else preset["base_url"]
            )
            self._llm_model_combo.addItem(cur_model)
            self._llm_model_combo.setCurrentText(cur_model)
            self._llm_url_edit.setText(cur_url)
            self._cloud_key_widget.setVisible(True)
        self._llm_model_combo.blockSignals(False)

    def _on_llm_provider_changed(self) -> None:
        self._populate_llm_fields(initial=False)
        self._sync_summary()

    def _on_stt_provider_changed(self, _idx: int = 0, *, initial: bool = False) -> None:
        sp: STTProvider = self._stt_provider_combo.currentData()
        is_local = sp == "local"
        self._stt_local_wrap.setVisible(is_local)
        self._stt_cloud_wrap.setVisible(not is_local)
        if not initial and not is_local:
            preset = STT_PROVIDER_PRESETS[sp]
            self._stt_cloud_model_combo.setCurrentText(preset["default_model"])
            self._stt_cloud_url_edit.setText(preset["base_url"])
        self._sync_summary()

    def _on_tts_controls_changed(self) -> None:
        cloud_on = self._tts_cloud_chk.isChecked()
        local_on = self._tts_local_chk.isChecked()
        self._edge_voice_combo.setEnabled(cloud_on)
        self._tts_priority_combo.setEnabled(cloud_on and local_on)
        self._sync_summary()

    def _on_wake_controls_changed(self) -> None:
        enabled = self._wake_enabled_chk.isChecked()
        self._wake_custom_edit.setEnabled(enabled)
        self._wake_followup_spin.setEnabled(enabled)

    def _on_appearance_control_changed(self) -> None:
        op = self._opacity_slider.value()
        self._opacity_lbl.setText(f"{op}%")
        theme: UITheme = self._theme_combo.currentData()
        if self._on_preview_appearance:
            self._on_preview_appearance(op, theme)

    def _sync_summary(self) -> None:
        if not hasattr(self, "_pipeline_pill") or not hasattr(self, "_llm_provider_combo"):
            return
        if self.selected_mode == "gemini_live":
            model = self._gemini_model_edit.text().strip() or "gemini-live"
            voice = self._gemini_voice_combo.currentText()
            self._pipeline_pill.setText(f"● 端到端管線：Mic → {model} ({voice}) → Speaker")
            return

        provider: LLMProvider = self._llm_provider_combo.currentData()
        llm_title = PROVIDER_SHORT_LABELS.get(provider, "LLM")
        llm_model = self._llm_model_combo.currentText().strip() or "model"
        stt_prov: STTProvider = self._stt_provider_combo.currentData()
        if stt_prov == "local":
            stt_label = f"Whisper {self._stt_model_combo.currentText()} ({self._stt_compute_combo.currentData()})"
        else:
            stt_label = f"{stt_prov.upper()} {self._stt_cloud_model_combo.currentText().strip()}"
        cloud_on = self._tts_cloud_chk.isChecked()
        local_on = self._tts_local_chk.isChecked()
        priority: TTSPriority = self._tts_priority_combo.currentData()
        if cloud_on and local_on:
            tts = "Edge ▸ Kokoro" if priority == "cloud_first" else "Kokoro ▸ Edge"
        elif cloud_on:
            tts = "Edge-TTS"
        elif local_on:
            tts = "Kokoro"
        else:
            tts = "僅字幕"
        self._pipeline_pill.setText(f"● 組合管線：{stt_label} → {llm_title} ({llm_model}) → {tts}")

    def _build_single_key_widget(self, key_name: ManagedKeyName, title: str) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)

        lbl = QLabel(title)
        lbl.setStyleSheet("font-weight: 600; color: #e2e8f0; font-size: 11px;")
        lay.addWidget(lbl)

        err_lbl = QLabel("")
        err_lbl.setWordWrap(True)
        err_lbl.setStyleSheet("color: #fca5a5; font-size: 11px;")
        err_lbl.hide()
        lay.addWidget(err_lbl)
        self._key_err_labels[key_name] = err_lbl

        container = QVBoxLayout()
        lay.addLayout(container)
        self._key_containers[key_name] = container
        self._render_single_key_row(key_name)
        return box

    def _clear_layout(self, layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear_layout(item.layout())  # type: ignore[arg-type]

    def _render_single_key_row(self, key_name: ManagedKeyName) -> None:
        container = self._key_containers[key_name]
        self._clear_layout(container)
        status = get_keys_status()

        row = QHBoxLayout()
        if status[key_name]["configured"]:
            badge = QLabel("已設定 (已隱藏)")
            badge.setStyleSheet("color: #34d399; font-weight: 600;")
            del_btn = QPushButton("刪除")
            del_btn.setStyleSheet(
                "background: rgba(239,68,68,0.18); color: #fecaca; border: 1px solid rgba(248,113,113,0.38);"
            )
            del_btn.clicked.connect(lambda _=False, k=key_name: self._delete_key(k))
            row.addWidget(badge, 1)
            row.addWidget(del_btn)
        else:
            inp = QLineEdit()
            inp.setEchoMode(QLineEdit.Password)
            inp.setPlaceholderText(f"貼上 {key_name}...")
            add_btn = QPushButton("儲存")
            add_btn.setStyleSheet("background: #38bdf8; color: #082f49; border: none;")
            add_btn.clicked.connect(lambda _=False, k=key_name, i=inp: self._add_key(k, i.text()))
            row.addWidget(inp, 1)
            row.addWidget(add_btn)
        container.addLayout(row)

    def _add_key(self, key_name: ManagedKeyName, val: str) -> None:
        if not val.strip():
            return
        try:
            set_managed_key(key_name, val)
            self._key_err_labels[key_name].hide()
            self._render_single_key_row(key_name)
        except Exception as exc:
            self._key_err_labels[key_name].setText(str(exc))
            self._key_err_labels[key_name].show()

    def _delete_key(self, key_name: ManagedKeyName) -> None:
        delete_managed_key(key_name)
        self._key_err_labels[key_name].hide()
        self._render_single_key_row(key_name)

    def _save_all(self) -> None:
        old = self._settings
        provider: LLMProvider = self._llm_provider_combo.currentData()
        model_val = self._llm_model_combo.currentText().strip()
        url_val = self._llm_url_edit.text().strip()

        enabled_tools_csv = ",".join(
            pid for pid, chk in self._tool_plugin_checks.items() if chk.isChecked()
        )
        enabled_mcp_csv = ",".join(
            sid for sid, chk in self._mcp_checks.items() if chk.isChecked()
        )
        updates: dict[str, str] = {
            "DEFAULT_TUTOR_MODE": self.selected_mode,
            "ACTIVE_PERSONA_PLUGIN": str(self._persona_combo.currentData()),
            "ENABLED_TOOL_PLUGINS": enabled_tools_csv,
            "ENABLED_MCP_SERVERS": enabled_mcp_csv,
            "LLM_PROVIDER": provider,
            "STT_PROVIDER": str(self._stt_provider_combo.currentData()),
            "STT_MODEL": self._stt_model_combo.currentText().strip(),
            "STT_DEVICE": self._stt_device_combo.currentText().strip(),
            "STT_COMPUTE_TYPE": str(self._stt_compute_combo.currentData()),
            "STT_CLOUD_MODEL": self._stt_cloud_model_combo.currentText().strip(),
            "STT_CLOUD_BASE_URL": self._stt_cloud_url_edit.text().strip(),
            "TTS_CLOUD_ENABLED": "true" if self._tts_cloud_chk.isChecked() else "false",
            "TTS_LOCAL_ENABLED": "true" if self._tts_local_chk.isChecked() else "false",
            "TTS_PRIORITY": str(self._tts_priority_combo.currentData()),
            "EDGE_TTS_VOICE": str(self._edge_voice_combo.currentData()),
            "KOKORO_SPEED": f"{self._speed_spin.value():.2f}",
            "MAX_HISTORY_TURNS": str(self._turns_spin.value()),
            "GEMINI_LIVE_MODEL": self._gemini_model_edit.text().strip(),
            "GEMINI_LIVE_VOICE": self._gemini_voice_combo.currentText().strip(),
            "GEMINI_THINKING_BUDGET": str(self._gemini_thinking_spin.value()),
            "SILENCE_TIMEOUT_SEC": f"{self._silence_spin.value():.2f}",
            "VAD_THRESHOLD": f"{self._vad_spin.value():.2f}",
            "BARGE_IN_THRESHOLD": f"{self._barge_spin.value():.2f}",
            "WAKE_WORD_ENABLED": "true" if self._wake_enabled_chk.isChecked() else "false",
            "WAKE_WORD_CUSTOM": self._wake_custom_edit.text().strip(),
            "WAKE_FOLLOWUP_SEC": f"{self._wake_followup_spin.value():.1f}",
            "UI_OPACITY": str(self._opacity_slider.value()),
            "UI_THEME": str(self._theme_combo.currentData()),
            "UI_LANGUAGE": str(self._lang_combo.currentData()),
        }
        if provider == "ollama":
            updates["OLLAMA_MODEL"] = model_val
            updates["OLLAMA_BASE_URL"] = url_val
        else:
            updates["HYBRID_LLM_MODEL"] = model_val
            updates["HYBRID_LLM_BASE_URL"] = url_val

        update_env_settings(updates)
        updated = reload_settings()
        self.engine_settings_changed = any(
            getattr(old, attr) != getattr(updated, attr)
            for attr in (
                "default_tutor_mode",
                "active_persona_plugin",
                "enabled_tool_plugins",
                "enabled_mcp_servers",
                "llm_provider",
                "ollama_model",
                "ollama_base_url",
                "hybrid_llm_model",
                "hybrid_llm_base_url",
                "stt_provider",
                "stt_model",
                "stt_device",
                "stt_compute_type",
                "stt_cloud_model",
                "stt_cloud_base_url",
                "tts_cloud_enabled",
                "tts_local_enabled",
                "tts_priority",
                "edge_tts_voice",
                "kokoro_speed",
                "max_history_turns",
                "gemini_live_model",
                "gemini_live_voice",
                "gemini_thinking_budget",
                "silence_timeout_sec",
                "vad_threshold",
                "barge_in_threshold",
                "wake_word_enabled",
                "wake_word_custom",
                "wake_followup_sec",
            )
        )
        self._settings = updated
        self._saved_note.setText(
            "✓ 已儲存（通話中將於本輪結束後自動套用）"
            if self.engine_settings_changed
            else "✓ 已即時套用外觀設定"
        )
        self.settings_saved.emit(self.engine_settings_changed, self.selected_mode)
