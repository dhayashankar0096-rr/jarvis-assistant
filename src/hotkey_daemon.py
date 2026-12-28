"""Silent background hotkey listener and startup greeter for Jarvis.

Runs via `pythonw.exe -m src.hotkey_daemon` (no visible console window).
- Registers a global hotkey (Ctrl+Alt+J by default; falls back to Win+Alt+J
  or Win+Shift+J if taken, since Windows 11 reserves Win+C).
- Pressing the hotkey focuses the running Jarvis window or launches it in voice mode.
- Passing `--welcome` (used by the Windows Startup shortcut) speaks a
  time-of-day greeting once after login.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import datetime
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PYTHONW_EXE = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
LOG_FILE = PROJECT_ROOT / "daemon.log"

WINDOW_TITLE_MARKER = "J.A.R.V.I.S."
MUTEX_NAME = "Local\\JarvisHotkeyDaemon"

# Windows API constants
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
SW_RESTORE = 9
HOTKEY_ID = 1
ERROR_ALREADY_EXISTS = 183
VK_J = 0x4A

HOTKEY_CANDIDATES: list[tuple[str, str, int, int]] = [
    ("Ctrl+Alt+J", "Control Alt J", MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_J),
    ("Win+Alt+J", "Windows Alt J", MOD_WIN | MOD_ALT | MOD_NOREPEAT, VK_J),
    ("Win+Shift+J", "Windows Shift J", MOD_WIN | MOD_SHIFT | MOD_NOREPEAT, VK_J),
]


def _log(message: str) -> None:
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _speak_welcome(spoken_hotkey: str) -> None:
    """Speak a warm, fluent time-aware welcome greeting (neural voice + offline fallback)."""
    hour = datetime.datetime.now().hour
    if 5 <= hour < 12:
        greeting = "Good morning!"
    elif 12 <= hour < 17:
        greeting = "Good afternoon!"
    else:
        greeting = "Good evening!"

    text = (
        f"Vanakkam bro! {greeting} Jarvis background-la ready-aa irukken. "
        f"Eppo venumnaalum {spoken_hotkey} press pannunga."
    )
    try:
        from .speech import speak_text

        ok, err = speak_text(text)
        if ok:
            _log("Spoke startup welcome greeting.")
        else:
            _log(f"Welcome TTS failed: {err}")
    except Exception as exc:
        _log(f"Welcome TTS failed: {exc}")


def _find_jarvis_window() -> int:
    """Return hwnd of an existing Jarvis terminal window, or 0 if none found."""
    user32 = ctypes.windll.user32
    found: list[int] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if WINDOW_TITLE_MARKER.lower() in buf.value.lower():
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return found[0] if found else 0


def _activate_or_launch() -> None:
    user32 = ctypes.windll.user32
    hwnd = _find_jarvis_window()
    if hwnd:
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            _log("Focused existing Jarvis window.")
            return
        except Exception as exc:
            _log(f"Could not focus window ({hwnd}): {exc}")

    try:
        subprocess.Popen(
            [str(PYTHONW_EXE), "-m", "src.gui"],
            cwd=str(PROJECT_ROOT),
        )
        _log("Launched J.A.R.V.I.S. HUD (no terminal).")
    except Exception as exc:
        _log(f"Failed to launch J.A.R.V.I.S. HUD: {exc}")


def _acquire_single_instance() -> int | None:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def main() -> None:
    parser = argparse.ArgumentParser(description="Jarvis background hotkey daemon")
    parser.add_argument(
        "--welcome",
        action="store_true",
        help="Speak a time-of-day welcome greeting on startup.",
    )
    args = parser.parse_args()

    mutex = _acquire_single_instance()
    if mutex is None:
        return  # already running

    try:
        LOG_FILE.write_text("", encoding="utf-8")
    except OSError:
        pass

    user32 = ctypes.windll.user32
    chosen_label = ""
    chosen_spoken = ""
    for label, spoken, modifiers, vk in HOTKEY_CANDIDATES:
        if user32.RegisterHotKey(None, HOTKEY_ID, modifiers, vk):
            chosen_label = label
            chosen_spoken = spoken
            break
        _log(f"Hotkey {label} unavailable (err={ctypes.GetLastError()}).")

    if not chosen_label:
        _log("No global hotkey could be registered. Exiting.")
        ctypes.windll.kernel32.CloseHandle(mutex)
        sys.exit(1)

    _log(f"Listening in background. Hotkey: {chosen_label}")

    if args.welcome:
        time.sleep(4)  # let Windows audio finish settling after sign-in
        _speak_welcome(chosen_spoken)

    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                _log(f"Hotkey {chosen_label} pressed.")
                _activate_or_launch()
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        user32.UnregisterHotKey(None, HOTKEY_ID)
        ctypes.windll.kernel32.CloseHandle(mutex)
        _log("Daemon stopped.")


if __name__ == "__main__":
    main()
