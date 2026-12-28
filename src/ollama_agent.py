"""Unlimited local Ollama agent loop with streaming and native tool calling."""
from __future__ import annotations

import json
from typing import Any

import httpx
import ollama

from .agent import AgentCancelledError, EXIT_COMMANDS
from .config import (
    DEFAULT_OLLAMA_HOST,
    DEFAULT_OLLAMA_MODEL,
    OLLAMA_NUM_CTX,
    SYSTEM_PROMPT,
)
from .io_hooks import IOHooks
from .tools import build_tools


class _OllamaConversation:
    """Minimal chat history container compatible with `Agent.conversation`."""

    def __init__(self, system_prompt: str) -> None:
        self._system_msg: dict[str, Any] = {"role": "system", "content": system_prompt}
        self._messages: list[dict[str, Any]] = [self._system_msg]

    @property
    def messages(self) -> list[dict[str, Any]]:
        return self._messages

    def add_user(self, text: str) -> None:
        self._messages.append({"role": "user", "content": text})

    def add_assistant(self, content: str, tool_calls: list[dict[str, Any]] | None = None) -> None:
        msg: dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        self._messages.append(msg)

    def add_tool_result(self, name: str, content: str) -> None:
        self._messages.append({"role": "tool", "tool_name": name, "content": content})

    def mark(self) -> int:
        return len(self._messages)

    def truncate(self, mark: int) -> None:
        # Never drop the leading system prompt
        safe_mark = max(1, mark)
        del self._messages[safe_mark:]

    def clear(self) -> None:
        self._messages = [self._system_msg]


def probe_ollama(host: str = DEFAULT_OLLAMA_HOST) -> tuple[bool, list[str]]:
    """Return `(is_running, installed_model_names)` without raising."""
    try:
        client = ollama.Client(host=host, timeout=3.0)
        resp = client.list()
        models = [str(m.model) for m in (resp.models or []) if getattr(m, "model", None)]
        return True, models
    except Exception:
        return False, []


class OllamaAgent:
    """Local offline agent backed by Ollama (no daily limits or API fees)."""

    def __init__(
        self,
        io: IOHooks,
        model: str = DEFAULT_OLLAMA_MODEL,
        host: str = DEFAULT_OLLAMA_HOST,
        think: bool = False,
        num_ctx: int = OLLAMA_NUM_CTX,
    ) -> None:
        self.io = io
        self.model = model
        self.host = host
        self.think = think
        self.num_ctx = num_ctx
        self.client = ollama.Client(host=host)
        self.tools = build_tools(io)
        self.tool_by_name = {fn.__name__: fn for fn in self.tools}
        self.conversation = _OllamaConversation(SYSTEM_PROMPT)
        self._cancelled = False

    def request_cancel(self) -> None:
        self._cancelled = True

    def clear_cancel(self) -> None:
        self._cancelled = False

    def run(self) -> None:
        while True:
            try:
                user = self.io.read_input("\nYou: ")
            except (EOFError, KeyboardInterrupt):
                print("\nJarvis: Goodbye!")
                return
            if not user:
                continue
            lowered = user.lower()
            if lowered in EXIT_COMMANDS:
                print("Jarvis: Goodbye!")
                return
            if lowered == "/clear":
                self.conversation.clear()
                self.io.info("Conversation cleared.")
                continue
            self.handle_user_turn(user)

    def handle_user_turn(self, user: str) -> None:
        self.clear_cancel()
        mark = self.conversation.mark()
        self.conversation.add_user(user)
        try:
            self._respond()
        except AgentCancelledError:
            self.io.assistant_done()
            self.conversation.truncate(mark)
            self.io.info("Stopped by user.")
        except ollama.ResponseError as exc:
            self.io.assistant_done()
            self.conversation.truncate(mark)
            if exc.status_code == 404:
                self.io.info(
                    f"Ollama model '{self.model}' is not downloaded yet.\n"
                    f"  Run in PowerShell: ollama pull {self.model}"
                )
            else:
                self.io.info(f"Ollama error ({exc.status_code}): {exc.error}")
        except (httpx.ConnectError, ConnectionError):
            self.io.assistant_done()
            self.conversation.truncate(mark)
            self.io.info(
                f"Cannot reach Ollama at {self.host}.\n"
                "  Start Ollama (run `ollama serve` or open the Ollama app), "
                "or click the provider toggle to switch to Gemini."
            )
        except (httpx.HTTPError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            self.io.assistant_done()
            self.conversation.truncate(mark)
            self.io.info(f"Error: {exc}")

    def _respond(self) -> None:
        while True:
            if self._cancelled:
                raise AgentCancelledError()

            content_chunks: list[str] = []
            tool_calls_raw: list[dict[str, Any]] = []

            stream = self.client.chat(
                model=self.model,
                messages=self.conversation.messages,
                tools=self.tools,
                stream=True,
                think=self.think,
                options={"num_ctx": self.num_ctx},
            )
            for chunk in stream:
                if self._cancelled:
                    raise AgentCancelledError()
                msg = getattr(chunk, "message", None)
                if msg is None:
                    continue
                thought = getattr(msg, "thinking", None)
                if thought:
                    self.io.thinking(thought)
                text = getattr(msg, "content", None)
                if text:
                    content_chunks.append(text)
                    self.io.assistant_text(text)
                tcs = getattr(msg, "tool_calls", None)
                if tcs:
                    for tc in tcs:
                        fn = getattr(tc, "function", None)
                        if fn is None:
                            continue
                        raw_args = getattr(fn, "arguments", None) or {}
                        if isinstance(raw_args, str):
                            try:
                                raw_args = json.loads(raw_args)
                            except ValueError:
                                raw_args = {}
                        tool_calls_raw.append(
                            {
                                "function": {
                                    "name": str(getattr(fn, "name", "") or ""),
                                    "arguments": dict(raw_args),
                                }
                            }
                        )

            full_text = "".join(content_chunks)
            if not tool_calls_raw:
                self.io.assistant_done()
                if full_text:
                    self.conversation.add_assistant(full_text)
                return

            self.io.assistant_done()
            self.conversation.add_assistant(full_text, tool_calls=tool_calls_raw)
            for tc in tool_calls_raw:
                if self._cancelled:
                    raise AgentCancelledError()
                fn_info = tc["function"]
                result = self._execute(fn_info["name"], fn_info["arguments"])
                self.conversation.add_tool_result(fn_info["name"], result)

    def _execute(self, name: str, args: dict[str, Any]) -> str:
        tool = self.tool_by_name.get(name)
        if tool is None:
            return f"Error: Unknown tool '{name}'"

        hook_start = getattr(self.io, "on_tool_start", None)
        hook_end = getattr(self.io, "on_tool_end", None)
        if callable(hook_start):
            hook_start(name)
        else:
            self.io.info(f"tool: {name}")
        try:
            return str(tool(**args))
        except (TypeError, ValueError) as exc:
            return f"Invalid tool arguments: {exc}"
        except Exception as exc:
            return f"Tool error: {exc}"
        finally:
            if callable(hook_end):
                hook_end(name)
