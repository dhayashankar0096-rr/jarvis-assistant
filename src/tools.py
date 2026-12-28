"""Tool definitions for Jarvis.

Includes:
- Cached Start Menu + UWP app index (instant app launching)
- Fast 1-shot composite tools (`play_spotify`, `open_app_and_search`, `open_chat_and_send`)
- Free live web & trend search (`web_search` via `ddgs` — works with Gemini AND Ollama!)
- Core system, file, keyboard, and shell tools with Auto Mode + safety guardrails
"""
from __future__ import annotations

import datetime
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional

import psutil

# Friendly aliases for built-in Windows apps and Settings pages
_APP_ALIASES: dict[str, str] = {
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "task manager": "taskmgr.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "notepad": "notepad.exe",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "clock": "ms-clock:",
    "alarm": "ms-clock:",
    "store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    "camera": "microsoft.windows.camera:",
    "control panel": "control.exe",
    "snipping tool": "snippingtool.exe",
}

_KNOWN_URI_SCHEMES = (
    "http://",
    "https://",
    "www.",
    "ms-settings:",
    "ms-clock:",
    "ms-windows-store:",
    "microsoft.windows.camera:",
    "spotify:",
    "whatsapp:",
    "mailto:",
)

_DANGEROUS_SHELL_PATTERNS = (
    r"\bformat(\.com)?\s+[a-z]:",
    r"\bdiskpart\b",
    r"\bbcdedit\b",
    r"\bcipher\s+/w",
    r"\breg\s+delete\b",
    r"\b(rd|rmdir)\b.*(\s/s\b|\s-r\b)",
    r"\bdel\b.*\s/s\b",
    r"\bremove-item\b.*-recurse\b",
    r"\b(shutdown|restart-computer|stop-computer)\b",
    r"(^|[\s\\\"'/])\.env([\s\\\"'/]|$)",
)

_RISKY_HOTKEYS = {
    frozenset({"alt", "f4"}),
    frozenset({"win", "l"}),
    frozenset({"ctrl", "alt", "delete"}),
    frozenset({"ctrl", "alt", "del"}),
}

_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "ctl": "ctrl",
    "return": "enter",
    "escape": "esc",
    "windows": "win",
    "super": "win",
    "cmd": "win",
    "del": "delete",
    "spacebar": "space",
    "pgup": "pageup",
    "pgdn": "pagedown",
}

# In-memory app cache so app launching takes <1ms instead of running PowerShell every time
_CACHE_LOCK = threading.Lock()
_START_MENU_CACHE: list[Path] | None = None
_UWP_CACHE: list[tuple[str, str]] | None = None


def _is_dangerous_shell(command: str) -> bool:
    lowered = command.strip().lower()
    return any(re.search(pat, lowered) for pat in _DANGEROUS_SHELL_PATTERNS)


def _load_start_menu_shortcuts() -> list[Path]:
    global _START_MENU_CACHE
    with _CACHE_LOCK:
        if _START_MENU_CACHE is not None:
            return _START_MENU_CACHE
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs",
    ]
    found: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, _, filenames in os.walk(root):
            for fname in filenames:
                if fname.lower().endswith((".lnk", ".appref-ms")):
                    found.append(Path(dirpath) / fname)
    with _CACHE_LOCK:
        _START_MENU_CACHE = found
    return found


def _load_uwp_apps() -> list[tuple[str, str]]:
    global _UWP_CACHE
    with _CACHE_LOCK:
        if _UWP_CACHE is not None:
            return _UWP_CACHE
    apps_list: list[tuple[str, str]] = []
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            items = data if isinstance(data, list) else [data]
            for item in items:
                name = str(item.get("Name", "")).strip()
                app_id = str(item.get("AppID", "")).strip()
                if name and app_id:
                    apps_list.append((name, app_id))
    except Exception:
        pass
    with _CACHE_LOCK:
        _UWP_CACHE = apps_list
    return apps_list


def warm_app_cache() -> None:
    """Populate Start Menu and UWP caches in a background daemon thread."""
    def _warm() -> None:
        _load_start_menu_shortcuts()
        _load_uwp_apps()

    threading.Thread(target=_warm, daemon=True).start()


def _find_start_menu_shortcut(query: str) -> Optional[Path]:
    needle = query.strip().lower()
    if not needle:
        return None
    exact: list[Path] = []
    partial: list[Path] = []
    for path in _load_start_menu_shortcuts():
        stem = path.stem.lower()
        if stem == needle:
            exact.append(path)
        elif needle in stem and "uninstall" not in stem:
            partial.append(path)
    if exact:
        return exact[0]
    if partial:
        partial.sort(key=lambda p: len(p.stem))
        return partial[0]
    return None


def _find_uwp_app_id(query: str) -> Optional[tuple[str, str]]:
    needle = query.strip().lower()
    if not needle:
        return None
    exact: list[tuple[str, str]] = []
    partial: list[tuple[str, str]] = []
    for name, app_id in _load_uwp_apps():
        lowered = name.lower()
        if lowered == needle:
            exact.append((name, app_id))
        elif needle in lowered and "uninstall" not in lowered:
            partial.append((name, app_id))
    if exact:
        return exact[0]
    if partial:
        partial.sort(key=lambda pair: len(pair[0]))
        return partial[0]
    return None


def _paste_or_type(text: str, press_enter: bool = False) -> None:
    """Fast clipboard-based paste for Unicode/emojis/long text (restores previous clipboard)."""
    import pyautogui

    pyautogui.FAILSAFE = True
    use_paste = ("\n" in text) or (not text.isascii()) or len(text) > 12
    pasted = False
    if use_paste:
        try:
            import pyperclip

            prev_clip = None
            try:
                prev_clip = pyperclip.paste()
            except Exception:
                prev_clip = None
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            pasted = True
            time.sleep(0.09)
            if prev_clip is not None:
                try:
                    pyperclip.copy(prev_clip)
                except Exception:
                    pass
        except Exception:
            pasted = False

    if not pasted:
        lines = text.split("\n")
        for idx, line in enumerate(lines):
            if line:
                pyautogui.write(line, interval=0.008)
            if idx < len(lines) - 1:
                pyautogui.press("enter")

    if press_enter:
        time.sleep(0.06)
        pyautogui.press("enter")


def _launch_target(target: str) -> str:
    """Fast cached app/URL launcher shared across tools."""
    candidate = target.strip()
    lowered = candidate.lower()
    if lowered.startswith(_KNOWN_URI_SCHEMES):
        if lowered.startswith("www."):
            url = "https://" + candidate
            webbrowser.open(url)
            return f"Opened {url} in the default browser."
        if lowered.startswith(("http://", "https://")):
            webbrowser.open(candidate)
            return f"Opened {candidate} in the default browser."
        os.startfile(candidate)
        return f"Opened {candidate}."

    expanded = Path(os.path.expandvars(candidate)).expanduser()
    if expanded.exists():
        os.startfile(str(expanded))
        return f"Opened {expanded}."

    if lowered in _APP_ALIASES:
        mapped = _APP_ALIASES[lowered]
        if ":" in mapped:
            os.startfile(mapped)
        else:
            exe = shutil.which(mapped)
            if exe:
                subprocess.Popen([exe], start_new_session=True)
            else:
                os.startfile(mapped)
        return f"Launched {candidate}."

    if (
        "." in candidate
        and " " not in candidate
        and "/" not in candidate
        and "\\" not in candidate
        and not lowered.endswith(".exe")
    ):
        webbrowser.open("https://" + candidate)
        return f"Opened https://{candidate} in the default browser."

    exe = shutil.which(candidate)
    if exe:
        subprocess.Popen([exe], start_new_session=True)
        return f"Launched {candidate}."

    shortcut = _find_start_menu_shortcut(candidate)
    if shortcut is not None:
        os.startfile(str(shortcut))
        return f"Launched {shortcut.stem}."

    uwp = _find_uwp_app_id(candidate)
    if uwp is not None:
        app_name, app_id = uwp
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], start_new_session=True)
        return f"Launched {app_name}."

    return f"NOT_FOUND:{target}"


def build_tools(io: Any) -> list[Callable[..., Any]]:
    """Create the Jarvis tool list, wired to the given IOHooks instance."""
    confirm_fn: Callable[[str], bool] = io.confirm
    info_fn: Callable[[str], None] = io.info

    def _auto_mode() -> bool:
        return bool(getattr(io, "auto_mode", False))

    # ------------------------------------------------------------------
    # Tool 1 — live web & trend search (FREE via ddgs, zero API key!)
    # ------------------------------------------------------------------
    def web_search(query: str, mode: str = "auto", max_results: int = 6) -> str:
        """Search the live internet for trending topics, Instagram Reels trends, latest news, movies, cricket, or facts.

        Use this whenever the user asks about anything current or trending (like
        "ippo trend la irukka Instagram feed pathi pesu", latest Tamil movie news,
        viral songs, live scores, or current updates).

        Args:
            query: Search query string.
            mode: "auto", "news", or "text".
            max_results: Number of results to return (default 6, max 10).
        """
        try:
            from ddgs import DDGS
        except ImportError:
            return "Web search requires ddgs. Run: pip install ddgs"

        q = query.strip()
        if not q:
            return "Empty search query."
        limit = max(1, min(int(max_results), 10))
        m = mode.strip().lower()
        ql = q.lower()
        want_news = m == "news" or (
            m == "auto"
            and any(w in ql for w in ("news", "today", "latest", "score", "trending", "trend", "viral", "2026"))
        )

        lines: list[str] = []
        try:
            with DDGS() as ddgs:
                if want_news:
                    try:
                        for item in ddgs.news(q, max_results=limit):
                            title = str(item.get("title", "")).strip()
                            body = str(item.get("body", "")).strip()
                            src = str(item.get("source", "")).strip()
                            date = str(item.get("date", "")).strip()
                            if title:
                                lines.append(f"- {title} ({src} {date}) — {body[:200]}")
                    except Exception:
                        pass
                if len(lines) < 3:
                    for item in ddgs.text(q, max_results=limit):
                        title = str(item.get("title", "")).strip()
                        body = str(item.get("body", "")).strip()
                        if title:
                            lines.append(f"- {title} — {body[:220]}")
        except Exception as exc:
            return f"Web search error: {exc}"

        if not lines:
            return f"No live results found for '{q}'."
        return f"Live web results for '{q}':\n" + "\n".join(lines[:limit])

    # ------------------------------------------------------------------
    # Tool 2 — instant Spotify music search & open (1-shot!)
    # ------------------------------------------------------------------
    def play_spotify(query: str) -> str:
        """Open Spotify straight to the search results for a song, movie album, or artist in ONE fast step.

        Args:
            query: Song, movie, or artist name (e.g. "Pattas movie songs 2020" or "Anirudh hits").
        """
        q = query.strip()
        if not q:
            return "Empty Spotify query."
        encoded = urllib.parse.quote(q)
        uri = f"spotify:search:{encoded}"
        try:
            os.startfile(uri)
            return f"Opened Spotify search for '{q}'."
        except Exception:
            url = f"https://open.spotify.com/search/{encoded}"
            webbrowser.open(url)
            return f"Opened Spotify web search for '{q}'."

    # ------------------------------------------------------------------
    # Tool 3 — instant 1-shot open app + search
    # ------------------------------------------------------------------
    def open_app_and_search(app: str, query: str, press_enter: bool = True) -> str:
        """Open an app or website AND search inside it in ONE fast step (much faster than calling 4 separate tools).

        Fast native URL shortcuts for YouTube, Spotify, Google, Chrome, Edge, and Instagram.
        For desktop apps, launches from cache, focuses search, pastes `query`, and submits.

        Args:
            app: App or site name (e.g. "youtube", "spotify", "google", "chrome", "instagram", "whatsapp").
            query: Text to search for.
            press_enter: Whether to press Enter after typing (default True).
        """
        a = app.strip().lower()
        q = query.strip()
        encoded = urllib.parse.quote_plus(q)
        try:
            if a in ("spotify",):
                return play_spotify(q)
            if a in ("youtube", "yt"):
                webbrowser.open(f"https://www.youtube.com/results?search_query={encoded}")
                return f"Opened YouTube search for '{q}'."
            if a in ("google", "chrome", "google chrome", "edge", "microsoft edge", "browser"):
                webbrowser.open(f"https://www.google.com/search?q={encoded}")
                return f"Opened Google search for '{q}'."
            if a in ("instagram", "insta"):
                tag = re.sub(r"[^a-zA-Z0-9_]", "", q.lower())
                url = (
                    f"https://www.instagram.com/explore/tags/{tag}/"
                    if tag and " " not in q
                    else "https://www.instagram.com/explore/"
                )
                webbrowser.open(url)
                return f"Opened Instagram for '{q}'."

            launch_res = _launch_target(app)
            if launch_res.startswith("NOT_FOUND:"):
                return f"Could not find app '{app}'."
            time.sleep(1.6)

            import pyautogui

            pyautogui.FAILSAFE = True
            pyautogui.hotkey("ctrl", "f")
            time.sleep(0.22)
            _paste_or_type(q, press_enter=press_enter)
            return f"{launch_res} Searched '{q}'."
        except Exception as exc:
            return f"Error in open_app_and_search: {exc}"

    # ------------------------------------------------------------------
    # Tool 4 — instant 1-shot open chat app + find contact + send message
    # ------------------------------------------------------------------
    def open_chat_and_send(app: str, contact: str, message: str, wait_after_open: float = 2.0) -> str:
        """Open a messaging app (WhatsApp, Telegram, Discord, Slack), search a contact, and send a message in ONE fast step.

        Args:
            app: Chat app name (e.g. "WhatsApp", "Telegram", "Discord").
            contact: Contact or group name to search for.
            message: The message text to type and send.
            wait_after_open: Seconds to wait for app launch (default 2.0, max 6.0).
        """
        if not _auto_mode():
            info_fn(f"Jarvis wants to send via {app} to {contact}:\n  {message}")
            if not confirm_fn("Send this message?"):
                return "User declined to send the message."

        launch_res = _launch_target(app)
        if launch_res.startswith("NOT_FOUND:"):
            return f"Could not find chat app '{app}'."

        try:
            import pyautogui

            pyautogui.FAILSAFE = True
            wait_s = max(0.5, min(float(wait_after_open), 6.0))
            time.sleep(wait_s)

            # Open search inside WhatsApp / Telegram / Discord
            lowered = app.strip().lower()
            if "discord" in lowered:
                pyautogui.hotkey("ctrl", "k")
            else:
                pyautogui.hotkey("ctrl", "f")
            time.sleep(0.28)
            pyautogui.hotkey("ctrl", "a")
            _paste_or_type(contact.strip(), press_enter=False)
            time.sleep(0.65)

            if "discord" in lowered:
                pyautogui.press("enter")
            else:
                pyautogui.press("down")
                time.sleep(0.12)
                pyautogui.press("enter")
            time.sleep(0.45)

            _paste_or_type(message, press_enter=True)
            return f"Opened {app}, selected '{contact}', and sent: {message}"
        except Exception as exc:
            return f"Error sending message in {app}: {exc}"

    # ------------------------------------------------------------------
    # Tool 5 — system info
    # ------------------------------------------------------------------
    def get_system_info() -> str:
        """Get the current date/time and basic system information: CPU load, memory, disk, and battery."""
        try:
            now = datetime.datetime.now().astimezone()
            tz = now.tzname()
            cpu = psutil.cpu_percent(interval=0.25)
            vm = psutil.virtual_memory()
            disk = psutil.disk_usage(os.path.abspath(os.sep))
            battery: Optional[Any] = None
            try:
                battery = psutil.sensors_battery()
            except NotImplementedError:
                battery = None

            lines = [
                f"Current date/time: {now.strftime('%Y-%m-%d %I:%M:%S %p')} ({tz})",
                f"OS: {platform.platform()}",
                f"CPU: {cpu:.0f}% used across {os.cpu_count()} logical cores",
                f"Memory: {vm.percent:.0f}% used ({vm.used / (1024 ** 3):.1f} GB of {vm.total / (1024 ** 3):.1f} GB)",
                f"Disk (C:\\ drive): {disk.percent:.0f}% used ({disk.free / (1024 ** 3):.1f} GB free of {disk.total / (1024 ** 3):.1f} GB)",
            ]
            if battery is not None:
                plugged = "plugged in" if battery.power_plugged else "on battery"
                lines.append(f"Battery: {battery.percent:.0f}% ({plugged})")
            else:
                lines.append("Battery: not reported (desktop or unavailable)")
            return "\n".join(lines)
        except Exception as exc:
            return f"Error gathering system info: {exc}"

    # ------------------------------------------------------------------
    # Tool 6 — open any website or installed Windows app (cached!)
    # ------------------------------------------------------------------
    def open_website_or_app(target: str) -> str:
        """Open a website in the default browser, or launch any installed Windows application.

        Args:
            target: A URL, app name (Chrome, Spotify, WhatsApp, VS Code, Settings, etc.), or file/shortcut path.
        """
        try:
            res = _launch_target(target)
            if res.startswith("NOT_FOUND:"):
                return (
                    f"Could not find '{target}'. Try a slightly different app name, "
                    "a full URL (https://...), or the full path to the app/file."
                )
            return res
        except Exception as exc:
            return f"Could not open '{target}': {exc}"

    # ------------------------------------------------------------------
    # Tool 7 — search files
    # ------------------------------------------------------------------
    def search_files(folder: str, pattern: str = "", max_results: int = 50) -> str:
        """Search for files in a folder, matching by file name (case-insensitive).

        Args:
            folder: The folder to search in.
            pattern: Substring to match in file names; empty matches everything.
            max_results: Maximum number of matches to return (default 50).
        """
        root = Path(os.path.expandvars(folder)).expanduser()
        if not root.is_dir():
            return f"Folder not found: {root}"
        needle = pattern.strip().lower()
        matches: list[str] = []
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames.sort()
                for name in sorted(filenames):
                    if needle in name.lower():
                        matches.append(os.path.join(dirpath, name))
                        if len(matches) >= max_results:
                            break
                if len(matches) >= max_results:
                    break
        except OSError as exc:
            return f"Error walking {root}: {exc}"
        if not matches:
            return f"No files matching '{pattern or '*'}' in {root}."
        listing = "\n".join(matches[:max_results])
        extra = f"\n... and {len(matches) - max_results} more" if len(matches) > max_results else ""
        return f"Found {len(matches)} file(s) in {root}:\n{listing}{extra}"

    # ------------------------------------------------------------------
    # Tool 8 — read file
    # ------------------------------------------------------------------
    def read_file(path: str, max_chars: int = 8000) -> str:
        """Read a text file and return its contents (truncated to max_chars).

        Args:
            path: Path to the file to read.
            max_chars: Maximum characters to return (default 8000).
        """
        target = Path(os.path.expandvars(path)).expanduser()
        if not target.is_file():
            return f"File not found: {target}"
        try:
            data = target.read_bytes()
        except OSError as exc:
            return f"Error reading {target}: {exc}"
        if b"\x00" in data[:4096]:
            return f"{target.name} appears to be a binary file ({len(data)} bytes); not returning contents."
        text = data.decode("utf-8", errors="replace")
        if len(text) > max_chars:
            return f"{text[:max_chars]}\n... [truncated, {len(text) - max_chars} more characters]"
        return text

    # ------------------------------------------------------------------
    # Tool 9 — write file
    # ------------------------------------------------------------------
    def write_file(path: str, content: str, append: bool = False) -> str:
        """Create or update a text file on disk. Always protects `.env`.

        Args:
            path: Destination file path (supports ~ and environment variables).
            content: The text content to write.
            append: If True, append instead of replacing.
        """
        target = Path(os.path.expandvars(path)).expanduser()
        if not target.is_absolute():
            target = Path.cwd() / target

        is_env = target.name.lower() == ".env"
        needs_confirm = is_env or (target.exists() and not append and not _auto_mode())
        if needs_confirm:
            action = "modify .env file" if is_env else "overwrite existing file"
            info_fn(f"Jarvis wants to {action}:\n  {target} ({len(content)} chars)")
            if not confirm_fn("Allow this file write?"):
                return f"User declined to write to {target}."

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if append else "w"
            with target.open(mode, encoding="utf-8", newline="\n") as fh:
                fh.write(content)
            verb = "Appended to" if append else "Wrote"
            return f"{verb} {target} ({len(content)} characters)."
        except OSError as exc:
            return f"Error writing {target}: {exc}"

    # ------------------------------------------------------------------
    # Tool 10 — type text (faster default delay in Auto Mode)
    # ------------------------------------------------------------------
    def type_text(text: str, press_enter: bool = False, delay_seconds: float = 0.35) -> str:
        """Type/paste text directly into whichever window is focused (Unicode & emoji supported).

        Args:
            text: Text to type.
            press_enter: Press Enter after typing (default False).
            delay_seconds: Brief wait before typing (default 0.35s, max 10s).
        """
        if not _auto_mode():
            preview = text if len(text) <= 200 else text[:200] + "..."
            info_fn(f"Jarvis wants to type ({len(text)} chars):\n  {preview!r}")
            if not confirm_fn("Type this into the active window?"):
                return "User declined to type this text."

        wait = max(0.0, min(float(delay_seconds), 10.0))
        if wait > 0:
            if not _auto_mode():
                info_fn(f"Click where you want the text — typing in {wait:.1f}s...")
            time.sleep(wait)

        try:
            _paste_or_type(text, press_enter=press_enter)
            return f"Typed {len(text)} characters into the active window."
        except Exception as exc:
            return f"Error while typing: {exc}"

    # ------------------------------------------------------------------
    # Tool 11 — press keys / shortcut
    # ------------------------------------------------------------------
    def press_keys(keys: str, wait_seconds: float = 0.25) -> str:
        """Press a single key or hotkey combination inside the active window (e.g. "ctrl+f", "enter").

        Args:
            keys: Key or '+'-separated combo.
            wait_seconds: Brief pause after pressing (default 0.25s, max 5s).
        """
        try:
            import pyautogui
        except ImportError:
            return "Keyboard automation requires pyautogui."

        raw_parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
        if not raw_parts:
            return "No keys provided."
        parts = [_KEY_ALIASES.get(p, p) for p in raw_parts]
        valid = set(pyautogui.KEYBOARD_KEYS)
        unknown = [p for p in parts if p not in valid]
        if unknown:
            return f"Unknown key(s): {', '.join(unknown)}"

        if (not _auto_mode()) or (frozenset(parts) in _RISKY_HOTKEYS):
            info_fn(f"Jarvis wants to press keys:\n  {' + '.join(p.upper() for p in parts)}")
            if not confirm_fn("Press these keys?"):
                return "User declined to press those keys."

        pyautogui.FAILSAFE = True
        try:
            if len(parts) == 1:
                pyautogui.press(parts[0])
            else:
                pyautogui.hotkey(*parts)
            pause = max(0.0, min(float(wait_seconds), 5.0))
            if pause > 0:
                time.sleep(pause)
            return f"Pressed {'+'.join(parts)}."
        except Exception as exc:
            return f"Error pressing keys: {exc}"

    # ------------------------------------------------------------------
    # Tool 12 — pause briefly
    # ------------------------------------------------------------------
    def wait_seconds(seconds: float = 1.5) -> str:
        """Pause briefly so a newly launched application window can load.

        Args:
            seconds: Duration in seconds (0.1 to 15.0).
        """
        duration = max(0.1, min(float(seconds), 15.0))
        time.sleep(duration)
        return f"Waited {duration:.1f}s."

    # ------------------------------------------------------------------
    # Tool 13 — shell command
    # ------------------------------------------------------------------
    def run_shell_command(command: str, timeout_seconds: int = 60) -> str:
        """Run a Windows shell command (destructive commands and .env edits always confirm).

        Args:
            command: Command line to execute.
            timeout_seconds: Timeout in seconds (default 60).
        """
        needs_confirm = (not _auto_mode()) or _is_dangerous_shell(command)
        if needs_confirm:
            info_fn(f"Jarvis wants to run:\n  $ {command}")
            if not confirm_fn("Run this command?"):
                return "User declined to run this command."
        try:
            proc = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return f"Command timed out after {timeout_seconds}s (killed)."
        except OSError as exc:
            return f"Failed to start command: {exc}"
        parts = [f"return code: {proc.returncode}"]
        if proc.stdout:
            parts.append("stdout:\n" + proc.stdout)
        if proc.stderr:
            parts.append("stderr:\n" + proc.stderr)
        if not proc.stdout and not proc.stderr:
            parts.append("(no output)")
        return "\n".join(parts)

    return [
        web_search,
        play_spotify,
        open_app_and_search,
        open_chat_and_send,
        get_system_info,
        open_website_or_app,
        search_files,
        read_file,
        write_file,
        type_text,
        press_keys,
        wait_seconds,
        run_shell_command,
    ]
