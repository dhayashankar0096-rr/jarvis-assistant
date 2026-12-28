"""Streaming agent loop with manual Gemini tool calling and a human approval gate for shell commands."""
from __future__ import annotations

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .config import DEFAULT_MODEL, MAX_OUTPUT_TOKENS, SYSTEM_PROMPT
from .conversation import Conversation
from .io_hooks import IOHooks
from .tools import build_tools

EXIT_COMMANDS = {"exit", "quit", "/exit", "/quit"}


class AgentCancelledError(Exception):
    """Raised when the user stops an in-progress multi-step turn."""


class Agent:
    def __init__(self, client: genai.Client, io: IOHooks, model: str = DEFAULT_MODEL) -> None:
        self.client = client
        self.io = io
        self.model = model
        self.tools = build_tools(io)
        self.tool_by_name = {fn.__name__: fn for fn in self.tools}
        self.conversation = Conversation()
        self._cancelled = False
        self._config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            tools=self.tools,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    def request_cancel(self) -> None:
        """Signal the active turn loop to halt cleanly at the next safe boundary."""
        self._cancelled = True

    def clear_cancel(self) -> None:
        """Reset cancellation flag before starting a new turn."""
        self._cancelled = False

    # ------------------------------------------------------------------
    # REPL
    # ------------------------------------------------------------------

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
        """Process one user message with unbounded tool chaining until complete or stopped."""
        self.clear_cancel()
        mark = self.conversation.mark()  # rollback point if the turn fails or is cancelled
        self.conversation.add_user(user)
        try:
            self._respond()
        except AgentCancelledError:
            self.io.assistant_done()
            self.conversation.truncate(mark)
            self.io.info("Stopped by user.")
        except genai_errors.APIError as exc:
            self.io.assistant_done()
            self.conversation.truncate(mark)
            detail = exc.message or str(exc)
            if exc.code == 429:
                self.io.info(
                    f"Rate limit reached (429): {detail}\n"
                    "  Wait a minute and try again, or switch GEMINI_MODEL in .env."
                )
            else:
                self.io.info(f"API error ({exc.code}): {detail}")
        except (ConnectionError, TimeoutError, OSError, ValueError, RuntimeError) as exc:
            self.io.assistant_done()
            self.conversation.truncate(mark)
            self.io.info(f"Error: {exc}")

    # ------------------------------------------------------------------
    # One full assistant turn: stream, execute tools, repeat until done
    # ------------------------------------------------------------------

    def _respond(self) -> None:
        while True:
            if self._cancelled:
                raise AgentCancelledError()

            model_parts: list[types.Part] = []
            finish_reason = None

            stream = self.client.models.generate_content_stream(
                model=self.model,
                contents=self.conversation.contents,
                config=self._config,
            )
            for chunk in stream:
                if self._cancelled:
                    raise AgentCancelledError()
                candidates = chunk.candidates or []
                if not candidates:
                    continue
                candidate = candidates[0]
                if candidate.finish_reason is not None:
                    finish_reason = candidate.finish_reason
                content = candidate.content
                if not content or not content.parts:
                    continue
                for part in content.parts:
                    model_parts.append(part)
                    if part.text:
                        if getattr(part, "thought", False):
                            self.io.thinking(part.text)
                        else:
                            self.io.assistant_text(part.text)

            function_calls = [
                part.function_call
                for part in model_parts
                if part.function_call is not None
            ]

            if not function_calls:
                self.io.assistant_done()
                reason_name = getattr(finish_reason, "name", str(finish_reason or ""))
                if reason_name in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"):
                    self.io.info(f"Gemini stopped responding ({reason_name}).")
                elif reason_name == "MAX_TOKENS":
                    self.io.info("Response reached max output tokens and may be truncated.")
                self.conversation.add_model_parts(model_parts)
                return

            # Execute requested tools and feed results back to Gemini (no iteration cap)
            self.io.assistant_done()
            self.conversation.add_model_parts(model_parts)
            tool_parts = []
            for fc in function_calls:
                if self._cancelled:
                    raise AgentCancelledError()
                tool_parts.append(self._execute(fc))
            self.conversation.add_tool_results(tool_parts)

    # ------------------------------------------------------------------
    # Execute one FunctionCall -> FunctionResponse Part
    # ------------------------------------------------------------------

    def _execute(self, fc: types.FunctionCall) -> types.Part:
        name = fc.name or ""
        fc_id = getattr(fc, "id", None)
        tool = self.tool_by_name.get(name)
        if tool is None:
            payload = {"error": f"Unknown tool: {name}"}
        else:
            hook_start = getattr(self.io, "on_tool_start", None)
            hook_end = getattr(self.io, "on_tool_end", None)
            if callable(hook_start):
                hook_start(name)
            else:
                self.io.info(f"tool: {name}")
            args = dict(fc.args or {})
            try:
                result = tool(**args)
                payload = {"result": str(result)}
            except (TypeError, ValueError) as exc:
                payload = {"error": f"Invalid tool arguments: {exc}"}
            except Exception as exc:
                payload = {"error": f"Tool error: {exc}"}
            finally:
                if callable(hook_end):
                    hook_end(name)

        if fc_id:
            return types.Part(
                function_response=types.FunctionResponse(
                    id=fc_id,
                    name=name,
                    response=payload,
                )
            )
        return types.Part.from_function_response(name=name, response=payload)
