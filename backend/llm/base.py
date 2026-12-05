"""The interface every LLM backend implements.

The app needs two things from a model:

  run_turn(message, conversation, ...)  one chat turn of the agent: the model may call the
                                       geometry tools (ops.OPS) any number of times, up to
                                       max_tool_calls, and keeps the conversation going.
  complete(prompt, ...)                one standalone call with no tools and no conversation
                                       (the workflow summary).

Both stream EVENTS: plain dicts the server forwards to the browser unchanged.

  {"type": "text", "text": str}
  {"type": "tool", "id": str, "name": str, "input": dict}           name without any prefix
  {"type": "tool_result", "id": str, "isError": bool, "text": str}  the tool's JSON result
  {"type": "error", "text": str}
  {"type": "done", "isError": bool, "durationMs": int | None, "costUsd": float | None,
   "usage": {"input", "cacheRead", "cacheWrite", "cacheWrite1h", "output": int, "model": str}}

Every stream ends with exactly one "done". The browser applies viewer actions (highlight,
focus, heat map...) from tool_result events, so a backend must emit one per tool call.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

Event = dict

# Roles the app asks for. A backend maps each to one of its own model names.
CHAT = "chat"          # the main conversation, with tools
SUMMARY = "summary"    # short, cheap, tool-less side calls


@dataclass
class Conversation:
    """One chat's memory between turns. Only the backend that created it reads `data`
    (a Claude Code session id, or a list of API messages); the server just keeps it."""
    backend: str = ""
    data: dict = field(default_factory=dict)


class LLMBackend(ABC):
    name: str = ""

    def conversation(self) -> Conversation:
        return Conversation(backend=self.name)

    @abstractmethod
    def run_turn(self, message: str, conversation: Conversation, *, system_prompt: str,
                 role: str = CHAT, max_tool_calls: int = 10) -> AsyncIterator[Event]:
        """Stream one agent turn with the geometry tools, continuing `conversation`."""

    @abstractmethod
    def complete(self, prompt: str, *, system_prompt: str, role: str = SUMMARY) -> AsyncIterator[Event]:
        """Stream one standalone, tool-less answer. Never touches any conversation."""


def empty_usage(model: str = "") -> dict:
    return {"input": 0, "cacheRead": 0, "cacheWrite": 0, "cacheWrite1h": 0, "output": 0, "model": model}


def limit_text(text: str, limit: int = 200_000) -> str:
    """Tool results go to the browser whole (viewer tools need the full JSON), within reason."""
    return text if len(text) < limit else text[:limit] + "\n…(truncated)"
