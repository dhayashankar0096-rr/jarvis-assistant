"""Entry point: run `python -m src.main` (CLI mode, Ollama or Gemini)."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google import genai

from .agent import Agent
from .config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_OLLAMA_HOST,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_PROVIDER,
)
from .io_hooks import TerminalIO, VoiceIO
from .ollama_agent import OllamaAgent

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Jarvis personal AI assistant")
    parser.add_argument(
        "--voice",
        "-v",
        action="store_true",
        help="Enable hybrid voice mode (press Enter to speak, offline Windows TTS).",
    )
    parser.add_argument(
        "--provider",
        "-p",
        choices=("ollama", "gemini"),
        default=None,
        help="Choose AI provider: ollama (unlimited local) or gemini (cloud API).",
    )
    parser.add_argument(
        "--model",
        "-m",
        default=None,
        help="Override model name (e.g. qwen3.5:4b or gemini-3.5-flash-lite).",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    load_dotenv(PROJECT_ROOT / ".env")

    provider = (
        args.provider
        or os.environ.get("LLM_PROVIDER", "").strip().lower()
        or DEFAULT_PROVIDER
    )

    if args.voice:
        try:
            io = VoiceIO()
        except RuntimeError as exc:
            sys.exit(str(exc))
    else:
        io = TerminalIO()

    if provider == "ollama":
        model = args.model or os.environ.get("OLLAMA_MODEL", "").strip() or DEFAULT_OLLAMA_MODEL
        host = os.environ.get("OLLAMA_HOST", "").strip() or DEFAULT_OLLAMA_HOST
        think = os.environ.get("OLLAMA_THINK", "").strip().lower() in ("1", "true", "yes")
        agent: Agent | OllamaAgent = OllamaAgent(io, model=model, host=host, think=think)
        provider_desc = f"Ollama local · {model}"
    else:
        api_key = (
            os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("GOOGLE_API_KEY", "").strip()
        )
        if not api_key:
            sys.exit(
                "GEMINI_API_KEY is not set.\n"
                "Put your key in jarvis\\.env (GEMINI_API_KEY=...), "
                "or run offline with: python -m src.main --provider ollama"
            )
        model = args.model or os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        client = genai.Client(api_key=api_key)
        agent = Agent(client, io, model=model)
        provider_desc = f"Gemini cloud · {model}"

    mode_label = "voice mode" if args.voice else "text mode"
    print(f"Jarvis online ({provider_desc}, {mode_label}). Type 'exit' to quit, '/clear' to reset.")
    if args.voice:
        print("Voice controls: press Enter on an empty line to speak, or type normally.")
    print(
        "Tools enabled: system info, open website/app, search/read/write files, "
        "type text, press keys, wait, shell."
    )
    try:
        agent.run()
    except KeyboardInterrupt:
        print("\nJarvis: Goodbye!")


if __name__ == "__main__":
    main()
