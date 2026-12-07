"""LLM layer: one interface (base.LLMBackend), several backends.

Pick the backend with LLM_BACKEND (default "claude_code"; or "claude_api"), in backend/.env or
the environment; a role can use its own with LLM_BACKEND_CHAT / LLM_BACKEND_SUMMARY. Model names per role come from each
backend's defaults, overridable with LLM_MODEL_CHAT / LLM_MODEL_SUMMARY.

To add a provider: subclass LLMBackend, emit the events described in base.py, and register it
in BACKENDS below.
"""

from .base import CHAT, SUMMARY, Conversation, Event, LLMBackend, ToolHost  # noqa: F401
from .claude_api import ClaudeAPIBackend
from .claude_code import ClaudeCodeBackend
from .settings import settings

BACKENDS: dict[str, type[LLMBackend]] = {
    ClaudeCodeBackend.name: ClaudeCodeBackend,
    ClaudeAPIBackend.name: ClaudeAPIBackend,
}
_instances: dict[str, LLMBackend] = {}


def get_backend(role: str = CHAT) -> LLMBackend:
    s = settings()
    name = s.get(f"LLM_BACKEND_{role.upper()}") or s.get("LLM_BACKEND", "claude_code")
    if name not in BACKENDS:
        raise ValueError(f"Unknown LLM backend {name!r}; choose one of {', '.join(BACKENDS)}.")
    if name not in _instances:
        _instances[name] = BACKENDS[name]()
    return _instances[name]
