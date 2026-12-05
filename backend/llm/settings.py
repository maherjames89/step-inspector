"""LLM settings from backend/.env, overridden by the real environment.

Values are read, never exported to os.environ, so keys meant for one backend (an API key, an
OpenRouter key) never leak into the `claude` CLI that the Claude Code backend starts.
"""

import os
from pathlib import Path

from dotenv import dotenv_values

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
PREFIXES = ("ANTHROPIC_", "OPENROUTER_", "LLM_")


def settings() -> dict:
    vals = {k: v for k, v in dotenv_values(ENV_FILE).items() if v}
    vals.update({k: v for k, v in os.environ.items() if k.startswith(PREFIXES) and v})
    return vals
