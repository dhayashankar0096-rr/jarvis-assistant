"""Desktop holographic HUD for Jarvis powered by pywebview (no terminal window).

Supports live switching between:
- Ollama (local offline, unlimited, zero API quota)
- Google Gemini API (cloud, optional free tier)
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import datetime
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import psutil
import webview
from dotenv import load_dotenv
from google import genai

from .agent import Agent
from .config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OLLAMA_HOST,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_PROVIDER,
)
from .io_hooks import IOHooks
from .ollama_agent import OllamaAgent, probe_ollama
from .speech import SpeechStreamer, listen_human_once, stop_active_speech
from .tools import warm_app_cache

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UI_HTML = Path(__file__).resolve().parent / "ui" / "index.html"
WINDOW_TITLE = "J.A.R.V.I.S. — Neural Interface"
MUTEX_NAME = "Local\\JarvisHudWindow"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9


def _focus_existing_window() -> bool:
    user32 = ctypes.windll.user32
    found: list[int] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if "j.a.r.v.i.s." in buf.value.lower():
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(proc_type(_cb), 0)
    if not found:
        return False
    hwnd = found[0]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    return True


def _acquire_single_instance() -> int | None:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def _format_uptime() -> str:
    secs = max(0, int(time.time() - psutil.boot_time()))
    hours, rem = divmod(secs, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def _get_active_window_title() -> str:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "DESKTOP"
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return "DESKTOP"
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return "DESKTOP"
        return title if len(title) <= 32 else title[:29] + "..."
    except Exception:
        return "UNKNOWN"


def _read_telemetry(net_prev: tuple[float, int, int] | None) -> tuple[dict[str, Any], tuple[float, int, int]]:
    cpu = psutil.cpu_percent(interval=None)
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(os.path.abspath(os.sep))
    bat_pct: float | None = None
    plugged = True
    bat_time = ""
    try:
        bat = psutil.sensors_battery()
        if bat is not None:
            bat_pct = float(bat.percent)
            plugged = bool(bat.power_plugged)
            if not plugged and bat.secsleft not in (psutil.POWER_TIME_UNKNOWN, psutil.POWER_TIME_UNLIMITED, -1, -2):
                h, rem = divmod(int(bat.secsleft), 3600)
                m = rem // 60
                bat_time = f"{h}h {m:02d}m left"
    except NotImplementedError:
        pass

    now_t = time.monotonic()
    net = psutil.net_io_counters()
    rx_bytes = int(net.bytes_recv) if net else 0
    tx_bytes = int(net.bytes_sent) if net else 0
    down_kbps = 0.0
    up_kbps = 0.0
    if net_prev is not None:
        dt = max(0.25, now_t - net_prev[0])
        down_kbps = max(0.0, (rx_bytes - net_prev[1]) / 1024.0 / dt)
        up_kbps = max(0.0, (tx_bytes - net_prev[2]) / 1024.0 / dt)

    payload = {
        "cpu": round(float(cpu), 1),
        "ram": round(float(vm.percent), 1),
        "ramDetail": f"{vm.used / (1024 ** 3):.1f} / {vm.total / (1024 ** 3):.1f} GB",
        "disk": round(float(disk.percent), 1),
        "diskDetail": f"{disk.free / (1024 ** 3):.1f} GB free",
        "battery": round(bat_pct, 1) if bat_pct is not None else None,
        "plugged": plugged,
        "batTime": bat_time,
        "netDown": round(down_kbps, 1),
        "netUp": round(up_kbps, 1),
        "activeWindow": _get_active_window_title(),
        "uptime": _format_uptime(),
        "cores": os.cpu_count() or 0,
    }
    return payload, (now_t, rx_bytes, tx_bytes)


class GuiIO(IOHooks):
    """Bridges Agent / OllamaAgent events to the pywebview HUD + offline TTS."""

    def __init__(self, speech_rate: int = 195) -> None:
        self._window: webview.Window | None = None
        self._pending_confirm_detail: str = ""
        self._confirm_lock = threading.Lock()
        self._confirm_events: dict[str, tuple[threading.Event, list[bool]]] = {}
        self._confirm_seq = 0
        self._speech_rate = speech_rate
        self._streamer = SpeechStreamer(
            on_speaking=lambda active: self.js("setState", "speaking" if active else "responding"),
            fallback_rate=speech_rate,
        )
        self._streaming_started = False
        self.voice_enabled = True
        self.auto_mode = True
        self._had_error = False
        self._was_cancelled = False

    def attach_window(self, window: webview.Window) -> None:
        self._window = window

    def js(self, method: str, *args: Any) -> None:
        win = self._window
        if win is None:
            return
        payload = ", ".join(json.dumps(arg) for arg in args)
        try:
            win.evaluate_js(f"window.JarvisUI && window.JarvisUI.{method}({payload});")
        except Exception:
            pass

    def read_input(self, prompt: str) -> str:
        return ""

    def assistant_text(self, delta: str) -> None:
        self.js("setState", "responding")
        self.js("appendAssistant", delta)
        if self.voice_enabled:
            if not self._streaming_started:
                self._streaming_started = True
                self._streamer.start()
            self._streamer.feed(delta)

    def thinking(self, delta: str) -> None:
        self.js("setState", "thinking")
        self.js("appendThinking", delta)

    def assistant_done(self) -> None:
        self.js("finishAssistant")
        if self._streaming_started:
            self._streaming_started = False
            self._streamer.finish(wait=True)

    def info(self, message: str) -> None:
        stripped = message.strip()
        if stripped.startswith("Jarvis wants to "):
            self._pending_confirm_detail = stripped
            return
        if stripped.startswith("Click where you want the text"):
            self.js("setToast", stripped)
            return
        if stripped == "Stopped by user.":
            self._was_cancelled = True
            self.js("addInfoCard", stripped, "info")
            self.js("setToast", "Task halted by user.")
            return
        lower = stripped.lower()
        is_err = any(
            k in lower
            for k in ("error", "rate limit", "failed", "alert", "cannot reach", "not downloaded")
        )
        if is_err:
            self._had_error = True
        self.js("addInfoCard", stripped, "error" if is_err else "info")
        self.js("setToast", stripped.splitlines()[0][:90])

    def on_tool_start(self, name: str) -> None:
        self.js("setState", "thinking", f"EXECUTING {name}")
        self.js("setToolActive", name, True)

    def on_tool_end(self, name: str) -> None:
        self.js("setToolActive", name, False)

    def confirm(self, question: str) -> bool:
        detail = self._pending_confirm_detail or question
        self._pending_confirm_detail = ""
        title = "AUTHORIZATION REQUIRED"
        q_low = question.lower()
        d_low = detail.lower()
        if "command" in q_low or "run:" in d_low:
            title = "AUTHORIZATION // SHELL COMMAND"
        elif "type" in q_low or "type (" in d_low:
            title = "AUTHORIZATION // KEYSTROKE INPUT"
        elif "press" in q_low or "press keys" in d_low:
            title = "AUTHORIZATION // SYSTEM HOTKEY"
        elif "file write" in q_low or "overwrite" in d_low or ".env" in d_low:
            title = "AUTHORIZATION // FILE WRITE"

        with self._confirm_lock:
            self._confirm_seq += 1
            cid = f"c-{self._confirm_seq}"
            evt = threading.Event()
            result_box = [False]
            self._confirm_events[cid] = (evt, result_box)

        self.js("showConfirm", {"id": cid, "title": title, "question": question, "detail": detail})
        evt.wait(timeout=120)

        with self._confirm_lock:
            self._confirm_events.pop(cid, None)

        self.js("setState", "thinking", "RESUMING DIRECTIVE")
        return result_box[0]

    def resolve_confirm(self, cid: str, allowed: bool) -> None:
        with self._confirm_lock:
            entry = self._confirm_events.get(cid)
        if entry is None:
            return
        evt, box = entry
        box[0] = bool(allowed)
        evt.set()

    def stop_speech(self) -> None:
        self._streaming_started = False
        self._streamer.cancel()
        stop_active_speech()


class JarvisApi:
    """JavaScript-callable API exposed on `window.pywebview.api`."""

    def __init__(
        self,
        io: GuiIO,
        agents: dict[str, Agent | OllamaAgent],
        active_provider: str,
        errors: dict[str, str],
    ) -> None:
        self._io = io
        self._agents = agents
        self._provider = active_provider
        self._errors = errors
        self._window: webview.Window | None = None
        self._turn_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._telemetry_started = False

    def _active_agent(self) -> Agent | OllamaAgent | None:
        return self._agents.get(self._provider)

    def _provider_label(self) -> str:
        agent = self._active_agent()
        if agent is None:
            return f"{self._provider.upper()} (UNAVAILABLE)"
        tag = "LOCAL" if self._provider == "ollama" else "CLOUD"
        return f"{tag} · {agent.model}"

    def _attach_window(self, window: webview.Window) -> None:
        self._window = window
        self._io.attach_window(window)

    def _stop(self) -> None:
        self._stop_event.set()

    def ui_ready(self) -> None:
        self._io.js(
            "setInitInfo",
            {
                "provider": self._provider,
                "model": self._provider_label(),
                "voiceEnabled": self._io.voice_enabled,
                "autoMode": self._io.auto_mode,
            },
        )
        err = self._errors.get(self._provider)
        if err:
            self._io.js("setState", "error", "PROVIDER OFFLINE")
            self._io.js("addInfoCard", err, "error")
        else:
            mode_note = "Unlimited Local Offline" if self._provider == "ollama" else "Cloud API"
            self._io.js("setState", "standby")
            self._io.js("setToast", f"Connected · {self._provider_label()} ({mode_note})")
        if not self._telemetry_started:
            self._telemetry_started = True
            warm_app_cache()
            threading.Thread(target=self._telemetry_loop, daemon=True).start()

    def _telemetry_loop(self) -> None:
        net_prev: tuple[float, int, int] | None = None
        try:
            psutil.cpu_percent(interval=None)
            _, net_prev = _read_telemetry(None)
        except Exception:
            pass
        while not self._stop_event.is_set():
            try:
                data, net_prev = _read_telemetry(net_prev)
                self._io.js("updateTelemetry", data)
            except Exception:
                pass
            self._stop_event.wait(1.5)

    def send_message(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        if cleaned.lower() == "/clear":
            self.clear_conversation()
            return
        if cleaned.lower() in {"exit", "quit", "/exit", "/quit"}:
            self.close_window()
            return
        if self._active_agent() is None:
            self._io.js(
                "addInfoCard",
                self._errors.get(self._provider) or f"{self._provider} is not configured.",
                "error",
            )
            return
        threading.Thread(target=self._run_turn, args=(cleaned, False), daemon=True).start()

    def trigger_voice(self) -> None:
        if self._active_agent() is None:
            self._io.js(
                "addInfoCard",
                self._errors.get(self._provider) or f"{self._provider} is not configured.",
                "error",
            )
            return
        threading.Thread(target=self._voice_turn, daemon=True).start()

    def _voice_turn(self) -> None:
        self._io.stop_speech()
        if not self._turn_lock.acquire(blocking=False):
            return
        try:
            self._io.js("setBusy", True)

            def _on_phase(state: str, msg: str) -> None:
                self._io.js("setState", state)
                self._io.js("setToast", msg)

            transcript, err = listen_human_once(on_phase=_on_phase)
            if not transcript:
                if err:
                    is_hard = "error:" in err.lower() or "requires" in err.lower()
                    if is_hard:
                        self._io.js("addInfoCard", err, "error")
                    else:
                        self._io.js("setToast", err)
                self._io.js("setState", "standby")
                return

            self._execute_turn_locked(transcript, via_voice=True)
        finally:
            self._io.js("setBusy", False)
            self._turn_lock.release()

    def _run_turn(self, text: str, via_voice: bool) -> None:
        if not self._turn_lock.acquire(blocking=False):
            return
        try:
            self._io.js("setBusy", True)
            self._execute_turn_locked(text, via_voice=via_voice)
        finally:
            self._io.js("setBusy", False)
            self._turn_lock.release()

    def _execute_turn_locked(self, text: str, via_voice: bool) -> None:
        self._io._had_error = False
        self._io._was_cancelled = False
        self._io.js("addUserMessage", text, via_voice)
        self._io.js("setState", "thinking")
        self._io.js("setToast", f"Processing via {self._provider.upper()}...")
        agent = self._active_agent()
        if agent is None:
            return
        agent.handle_user_turn(text)
        if self._io._had_error:
            self._io.js("setState", "error")
        elif self._io._was_cancelled:
            self._io.js("setState", "standby", "TASK STOPPED")
            self._io.js("setToast", f"Stopped · {datetime.datetime.now().strftime('%H:%M:%S')}")
        else:
            self._io.js("setState", "standby")
            self._io.js("setToast", f"Ready · {datetime.datetime.now().strftime('%H:%M:%S')}")

    def stop_turn(self) -> None:
        self._io.stop_speech()
        agent = self._active_agent()
        if agent is not None:
            agent.request_cancel()
            self._io.js("setToast", "Stopping current task...")

    def switch_provider(self) -> dict[str, Any]:
        """Toggle between Ollama (unlimited local) and Gemini (cloud)."""
        if self._turn_lock.locked():
            return {"provider": self._provider, "model": self._provider_label()}
        target = "gemini" if self._provider == "ollama" else "ollama"
        if target not in self._agents:
            err = self._errors.get(target) or f"{target.upper()} is unavailable."
            self._io.js("addInfoCard", err, "error")
            return {"provider": self._provider, "model": self._provider_label()}
        self._provider = target
        self._agents[target].conversation.clear()
        self._io.js("clearChat")
        mode_note = "Unlimited Local Offline" if target == "ollama" else "Cloud API"
        self._io.js("setState", "standby")
        self._io.js("setToast", f"Switched to {self._provider_label()} ({mode_note})")
        return {"provider": self._provider, "model": self._provider_label()}

    def toggle_voice_output(self) -> bool:
        self._io.voice_enabled = not self._io.voice_enabled
        state = "enabled" if self._io.voice_enabled else "muted"
        self._io.js("setToast", f"Voice output {state}.")
        return self._io.voice_enabled

    def toggle_auto_mode(self) -> bool:
        self._io.auto_mode = not self._io.auto_mode
        label = "enabled (autonomous execution)" if self._io.auto_mode else "disabled (manual y/n prompts)"
        self._io.js("setToast", f"Auto Mode {label}.")
        return self._io.auto_mode

    def clear_conversation(self) -> None:
        agent = self._active_agent()
        if agent is not None:
            agent.conversation.clear()
        self._io.js("clearChat")

    def respond_confirm(self, cid: str, allowed: bool) -> None:
        self._io.resolve_confirm(cid, allowed)

    def minimize_window(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def close_window(self) -> None:
        if self._window is not None:
            self._window.destroy()


def main() -> None:
    mutex = _acquire_single_instance()
    if mutex is None:
        _focus_existing_window()
        return

    try:
        load_dotenv(PROJECT_ROOT / ".env")
        preferred = os.environ.get("LLM_PROVIDER", "").strip().lower() or DEFAULT_PROVIDER
        gemini_key = (
            os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("GOOGLE_API_KEY", "").strip()
        )
        gemini_model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        ollama_host = os.environ.get("OLLAMA_HOST", "").strip() or DEFAULT_OLLAMA_HOST
        ollama_model = os.environ.get("OLLAMA_MODEL", "").strip() or DEFAULT_OLLAMA_MODEL
        ollama_think = os.environ.get("OLLAMA_THINK", "").strip().lower() in ("1", "true", "yes")

        io = GuiIO()
        agents: dict[str, Agent | OllamaAgent] = {}
        errors: dict[str, str] = {}

        # Always register OllamaAgent (works offline with zero API key!)
        agents["ollama"] = OllamaAgent(
            io,
            model=ollama_model,
            host=ollama_host,
            think=ollama_think,
        )

        # Register Gemini Agent if a key is configured
        if gemini_key:
            client = genai.Client(api_key=gemini_key)
            agents["gemini"] = Agent(client, io, model=gemini_model)
        else:
            errors["gemini"] = (
                "GEMINI_API_KEY is not set in jarvis\\.env.\n"
                "You can keep using Ollama offline, or add a key from https://aistudio.google.com/apikey"
            )

        # Pick active provider cleanly (if Ollama isn't running yet and Gemini is ready, warn or fallback)
        if preferred == "gemini" and "gemini" in agents:
            active_provider = "gemini"
        else:
            running, models = probe_ollama(ollama_host)
            active_provider = "ollama"
            if not running and "gemini" in agents and preferred != "ollama":
                active_provider = "gemini"
            elif not running:
                errors["ollama"] = (
                    f"Ollama server is not reachable at {ollama_host}.\n"
                    "Start Ollama (open the Ollama app or run `ollama serve`), "
                    "or click OLLAMA in the top bar to switch to Gemini."
                )
            elif ollama_model not in models and f"{ollama_model}:latest" not in models:
                # If another model is installed, stay helpful
                hint = f" (installed: {', '.join(models)})" if models else ""
                errors["ollama"] = (
                    f"Model '{ollama_model}' is not downloaded yet{hint}.\n"
                    f"Run: ollama pull {ollama_model}"
                )

        api = JarvisApi(io, agents, active_provider=active_provider, errors=errors)
        window = webview.create_window(
            title=WINDOW_TITLE,
            url=UI_HTML.as_uri(),
            js_api=api,
            width=1280,
            height=800,
            min_size=(1020, 660),
            frameless=True,
            easy_drag=False,
            background_color="#02060b",
        )
        api._attach_window(window)
        window.events.closed += api._stop
        webview.start(debug=False)
    finally:
        ctypes.windll.kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    main()
