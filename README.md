# J.A.R.V.I.S. — Holographic Personal AI Assistant

## Quick Launch (No Terminal Window)

- **Desktop shortcut:** double-click **`Jarvis`** on your Desktop (`OneDrive\Desktop\Jarvis.lnk`).
- **Global hotkey (background):** press **`Ctrl+Alt+J`** anytime to open the J.A.R.V.I.S. holographic HUD (or bring it to the front if it's already open). *(Windows 11 reserves `Win+C`, so `Ctrl+Alt+J` is used by default; falls back to `Win+Alt+J` or `Win+Shift+J` if needed.)*
- **On Windows startup:** Jarvis runs silently in the background (`pythonw.exe -m src.hotkey_daemon --welcome`), speaks a time-of-day welcome greeting automatically, and waits for `Ctrl+Alt+J`.
- **Stop background listener:** run `stop_jarvis_bg.bat` (or remove `Jarvis.lnk` from `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup` to disable auto-start).
- **Optional CLI mode:**
  ```powershell
  cd C:\Users\DHAYASHANKAR\jarvis
  .\.venv\Scripts\Activate.ps1
  python -m src.main --voice
  ```

## HUD Controls

- **MIC button** (or **`Ctrl+Space`**) — speak into your microphone
- **Input box + `Enter`** (or **`EXECUTE`**) — send text command
- **`STOP`** (or **`Esc`** while busy) — halt an unlimited multi-step tool loop anytime
- **Quick chips** — one-click System Status, Chrome, Notepad, Settings, Calculator
- **`OLLAMA` / `GEMINI`** — switch live between **unlimited offline Ollama** (`qwen3.5:4b` on your RTX 3050 6GB GPU, zero rate limits) and **cloud Gemini** (`gemini-3.5-flash-lite`)
- **`AUTO: ON` / `SAFE: Y/N`** — toggle autonomous execution (defaults ON so routine tasks run without `y/n` prompts; destructive commands, `.env` edits, and risky hotkeys like `Alt+F4` / `Win+L` still ask)
- **`VOICE ON/OFF`** — mute or unmute **Gemini Studio Voice** (`gemini-2.5-flash-preview-tts`, voice `Puck`, pipelined sentence streaming!) with automatic fallback to `edge-tts` (`en-IN-PrabhatNeural`) and offline `pyttsx3`.
- **Tanglish Mic STT** — uses Gemini multimodal audio (`gemini-3.5-flash-lite`) for accurate Tanglish/Tamil-name recognition with `2.0s` pause tolerance and `en-IN` Google Speech fallback.
- **`CLEAR`** — reset conversation memory
- **Authorization modal** — approve (`Y`) or deny (`N` / `Esc`) shell commands, typing, and file overwrites directly in the HUD

## Available Tools (built-in)

| Tool | What it does |
|------|-------------|
| `get_system_info` | Returns current date/time + CPU, memory, disk, battery |
| `open_website_or_app <target>` | Opens URLs, built-in Windows apps, Start Menu apps (Chrome, VS Code, Spotify, etc.), and Microsoft Store apps |
| `search_files <folder> <pattern>` | Search files in a folder (case-insensitive name match) |
| `read_file <path> <max_chars>` | Read a text file (truncated at max_chars) |
| `write_file <path> <content>` | Create or append text files (confirms before overwriting existing files or `.env`) |
| `type_text <text>` | Types/pastes text (Unicode & emojis supported) into the active window; runs directly in Auto Mode |
| `press_keys <keys>` | Presses keys or shortcuts (`ctrl+f`, `enter`, `ctrl+s`, etc.); runs directly in Auto Mode (risky combos still confirm) |
| `wait_seconds <seconds>` | Waits briefly (0.1–15s) so newly launched apps finish loading |
| `run_shell_command <command>` | Runs a Windows command directly in Auto Mode (destructive commands and `.env` edits still confirm) |

## Model & Providers

- **Default (local offline, unlimited):** Ollama `qwen3.5:4b` (context capped to `8192` to fit cleanly inside 6GB VRAM on your RTX 3050). Override with `OLLAMA_MODEL`, `OLLAMA_HOST`, or `OLLAMA_THINK=true` in `.env`.
- **Cloud fallback:** Google Gemini `gemini-3.5-flash-lite` (override with `GEMINI_MODEL` in `.env`).
- Set `LLM_PROVIDER=ollama` or `LLM_PROVIDER=gemini` in `.env` to pick the default startup brain.
- CLI flags: `python -m src.main --provider ollama --voice` (or `--provider gemini`).

## Safety

- `run_shell_command`, `type_text`, and file overwrites (plus any `.env` edit) always require explicit confirmation inside the HUD.
- Moving the mouse to the top-left corner aborts `type_text` immediately (`pyautogui.FAILSAFE`).
- Automatic function calling is disabled so every tool call goes through explicit local dispatch.
