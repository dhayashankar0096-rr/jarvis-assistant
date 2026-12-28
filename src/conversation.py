"""In-session conversation memory (the API is stateless; we replay history each turn)."""
from __future__ import annotations

from typing import List

from google.genai import types


class Conversation:
    """Manage multi-turn conversations with the Google Gemini API.

    Raw `types.Part` objects returned by the model are preserved unchanged so
    metadata such as thought signatures round-trips across tool calls.
    """

    def __init__(self) -> None:
        self._contents: List[types.Content] = []

    @property
    def contents(self) -> List[types.Content]:
        return self._contents

    def add_user(self, text: str) -> None:
        """Append a user text message to the conversation history."""
        self._contents.append(
            types.Content(role="user", parts=[types.Part.from_text(text=text)])
        )

    def add_model_parts(self, parts: List[types.Part]) -> None:
        """Append the model's exact returned parts (text, thoughts, function calls)."""
        if parts:
            self._contents.append(types.Content(role="model", parts=parts))

    def add_tool_results(self, parts: List[types.Part]) -> None:
        """Append function response parts as a user Content block."""
        if parts:
            self._contents.append(types.Content(role="user", parts=parts))

    def mark(self) -> int:
        """Return the current number of turns — use to snapshot state."""
        return len(self._contents)

    def truncate(self, mark: int) -> None:
        """Drop turns beyond `mark` (useful for rolling back on error)."""
        del self._contents[mark:]

    def clear(self) -> None:
        """Remove all messages (e.g. user typed /clear)."""
        self._contents.clear()
