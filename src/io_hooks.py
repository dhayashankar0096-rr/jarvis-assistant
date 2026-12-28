"""Input/output abstraction for Jarvis (Tanglish-only voice + terminal)."""
from __future__ import annotations

from .speech import listen_human_once, speak_text


class IOHooks:
    """Base class for input/output operations."""

    def read_input(self, prompt: str) -> str:
        raise NotImplementedError

    def assistant_text(self, delta: str) -> None:
        raise NotImplementedError

    def thinking(self, delta: str) -> None:
        raise NotImplementedError

    def assistant_done(self) -> None:
        raise NotImplementedError

    def info(self, message: str) -> None:
        raise NotImplementedError

    def confirm(self, question: str) -> bool:
        raise NotImplementedError


class TerminalIO(IOHooks):
    """Concrete I/O using the terminal (print + input)."""

    def __init__(self) -> None:
        self._in_thinking = False
        self._had_output = False

    def read_input(self, prompt: str) -> str:
        return input(prompt).strip()

    def assistant_text(self, delta: str) -> None:
        if self._in_thinking:
            print()
            self._in_thinking = False
        print(delta, end="", flush=True)
        self._had_output = True

    def thinking(self, delta: str) -> None:
        if not self._in_thinking:
            print("* ", end="", flush=True)
            self._in_thinking = True
        print(delta, end="", flush=True)
        self._had_output = True

    def assistant_done(self) -> None:
        if self._had_output or self._in_thinking:
            print()
        self._had_output = False
        self._in_thinking = False

    def info(self, message: str) -> None:
        print(f"-> {message}")

    def confirm(self, question: str) -> bool:
        answer = input(f"\n{question} [y/N]: ").strip().lower()
        return answer in ("y", "yes")


class VoiceIO(TerminalIO):
    """Hybrid voice + terminal I/O in Tanglish with human-like pause tolerance."""

    def __init__(self, speech_rate: int = 185) -> None:
        super().__init__()
        self._speech_rate = speech_rate
        self._reply_buffer: list[str] = []

    def read_input(self, prompt: str) -> str:
        display_prompt = (
            "\nYou [type or press Enter to speak]: " if prompt == "\nYou: " else prompt
        )
        typed = input(display_prompt).strip()
        if typed:
            return typed

        def _on_phase(_state: str, msg: str) -> None:
            self.info(msg)

        text, err = listen_human_once(on_phase=_on_phase)
        if not text:
            if err:
                self.info(err)
            return ""
        print(f"You (voice): {text}")
        return text

    def assistant_text(self, delta: str) -> None:
        super().assistant_text(delta)
        self._reply_buffer.append(delta)

    def assistant_done(self) -> None:
        super().assistant_done()
        text = "".join(self._reply_buffer).strip()
        self._reply_buffer.clear()
        if text:
            ok, err = speak_text(text, fallback_rate=self._speech_rate)
            if not ok and err:
                self.info(f"Speech playback error: {err}")
