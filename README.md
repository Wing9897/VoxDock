# VoxDock

A local-first, modular floating voice AI assistant and language coach for Windows (PySide6). Runs natively in a single Python process with **CUDA faster-whisper STT**, **Ollama / Cloud LLMs**, **Edge-TTS + Kokoro-82M**, **Gemini Multimodal Live**, **Plugins**, and **MCP**.

<p align="center">
  <img src="docs/images/overlay.png" alt="VoxDock Floating Overlay" width="420" />
</p>
<p align="center">
  <img src="docs/images/settings.png" alt="VoxDock Settings" width="640" />
</p>

---

## Key Features

- **Dual-Mode Architecture**:
  - **Modular Pipeline**: `Silero VAD` → `faster-whisper (CUDA)` → **Any LLM** (`Ollama`, `Gemini`, `OpenAI`, `DeepSeek`, `Custom`) → **Composable TTS** (`Edge-TTS` / `Kokoro-82M`) with multi-step Agent tool loop (`max_agent_steps = 4`).
  - **Gemini Live**: Native end-to-end Audio-to-Audio via Google Gemini Multimodal Live API.
- **6 Built-in Roles (`backend/prompts/*.md`)**:
  - 🎓 **English Coach (Alex)** · 🌸 **Japanese Coach (Yuki)** · ✨ **Korean Coach (Jisoo)**
  - ⚡ **Live Interpreter (中 ⇄ 英/日/韓)** · 🩺 **Health Advisor (Dr. Lin)** · 🤖 **Desktop Assistant (Nova)**
  - Each role has isolated per-launch session memory, custom `tts_voice` / `tts_speed` / `temperature`, role-aware `stt_prompt`, and `default_plugins` / `exclude_plugins`.
- **Extensible Plugin & MCP Ecosystem (`backend/plugins/*.py`, `backend/mcp/`)**:
  - `bilingual_subtitle`: Non-blocking streaming Traditional Chinese subtitles (+ romaji reading hints for Japanese/Korean, never spoken by TTS).
  - `web_search`: Zero-key live DuckDuckGo web search with expandable `UICard` summary.
  - `desktop_tools`: Safe Windows desktop actions (time, browser/search, apps, clipboard, quick notes).
  - External stdio MCP servers via `backend/mcp/mcp_servers.json`.
- **Minimal Floating Overlay**:
  - Top bar: `[Role · Model]` `[Status Badge]` `[⋯]` `[—]`
  - Bottom bar: Full-width **Start / End Call** CTA + collapsible manual text input (`Ctrl+K`) when STT mishears.
  - Non-modal 4-section sidebar **Settings** (Roles & Plugins, Models & Audio, VAD & Appearance, Role-Filtered History).

---

## Project Structure

```text
.
├── .env.example                     # Configuration template (copy to `.env`)
├── .github/workflows/ci.yml         # Lightweight compile + offscreen UI CI
├── scripts/
│   └── start_windows.ps1            # One-click Windows launcher
└── backend/
    ├── requirements.txt
    ├── scripts/download_models.py   # Downloads Kokoro-82M, Silero VAD & caches Whisper
    ├── prompts/                     # Layer 1: Role prompts & overrides (`*.md`)
    ├── plugins/                     # Layer 2: Local Python plugins & UI cards (`*.py`)
    ├── mcp/mcp_servers.json         # Layer 3: External stdio MCP servers
    └── app/                         # Core runtime (VAD, STT, TTS, Agent loop, Qt UI)
```

---

## Quick Start (Windows)

```powershell
.\scripts\start_windows.ps1
```

- **`Alt + Space`** (global hotkey) or **System Tray Icon**: Show or hide the floating overlay.
- **`Ctrl + K`** (or `⋯ → 手動文字輸入`): Type exact words or sentences anytime.
- **`⋯`** menu: Mute, Manual Input, Collapse/Expand Captions, Full Session Transcript, Clear Chat, Settings, Quit.
