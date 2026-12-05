"""Backend: the Claude API (Messages API) through the official Anthropic SDK.

Unlike Claude Code, here the app runs the agent loop itself: call the model, run the tools it
asks for in-process (llm/tools.py), send the results back, repeat until it answers or the
tool-call cap is reached. The conversation is the list of API messages, kept in
Conversation.data["messages"].

Prompt caching: the tool list and system prompt never change, so a cache marker at the end of
the system prompt makes them a shared, cached prefix; a second marker on the newest turn caches
the conversation so far. Each request then pays full price only for what was just added.

Keys (read from backend/.env or the environment, never passed to other processes):
  ANTHROPIC_API_KEY     a Claude API key (direct to Anthropic), or
  OPENROUTER_API_KEY    an OpenRouter key: the same SDK, sent to OpenRouter's
                        Anthropic-compatible endpoint, with model names translated.
  ANTHROPIC_BASE_URL    optional, another Anthropic-compatible endpoint.
"""

import asyncio
import re
import time

import anthropic
from . import tools as geometry_tools
from .base import CHAT, SUMMARY, Conversation, LLMBackend, empty_usage, limit_text
from .settings import settings as _settings

OPENROUTER_URL = "https://openrouter.ai/api"
MAX_TOKENS = 16000

# Model per role; override with LLM_MODEL_CHAT / LLM_MODEL_SUMMARY.
MODELS = {CHAT: "claude-sonnet-5-5", SUMMARY: "claude-haiku-5-5"}
# $ per million tokens: input, output, cache read, cache write (5 min), cache write (1 h).
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0, 8.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5, 4.0),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125, 0.20),
}


def _openrouter_name(model: str) -> str:
    """claude-sonnet-5-5 -> anthropic/claude-sonnet-5.5 (OpenRouter's naming)."""
    if "/" in model:
        return model
    m = re.fullmatch(r"(claude-[a-z]+)-(\d+)-(\d+)", model)
    return f"anthropic/{m[1]}-{m[2]}.{m[3]}" if m else f"anthropic/{model}"


def _price_key(model: str) -> str:
    return model.removeprefix("anthropic/").replace(".", "-")


def _block_to_param(block) -> dict:
    """An assistant content block, as sent back in the next request (unchanged, so thinking
    blocks stay valid and the cached prefix stays byte-identical)."""
    t = block.type
    if t == "text":
        return {"type": "text", "text": block.text}
    if t == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": block.input}
    if t == "thinking":
        return {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
    if t == "redacted_thinking":
        return {"type": "redacted_thinking", "data": block.data}
    return block.model_dump(exclude_none=True)


def _with_turn_marker(messages: list) -> list:
    """A copy of the history with a cache marker on the newest block. The stored history never
    holds markers, so earlier turns render the same bytes every time."""
    last = messages[-1]
    blocks = list(last["content"])
    blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
    return messages[:-1] + [{**last, "content": blocks}]


class ClaudeAPIBackend(LLMBackend):
    name = "claude_api"

    def _client(self) -> tuple[anthropic.AsyncAnthropic, bool]:
        s = _settings()
        if s.get("OPENROUTER_API_KEY"):
            return anthropic.AsyncAnthropic(base_url=s.get("ANTHROPIC_BASE_URL") or OPENROUTER_URL,
                                            auth_token=s["OPENROUTER_API_KEY"], api_key=None), True
        if s.get("ANTHROPIC_API_KEY"):
            return anthropic.AsyncAnthropic(api_key=s["ANTHROPIC_API_KEY"],
                                            base_url=s.get("ANTHROPIC_BASE_URL") or None), False
        raise RuntimeError("No Claude API key. Put ANTHROPIC_API_KEY (or OPENROUTER_API_KEY) in "
                           "backend/.env, or switch back with LLM_BACKEND=claude_code.")

    def _model(self, role: str, via_openrouter: bool) -> str:
        model = _settings().get(f"LLM_MODEL_{role.upper()}") or MODELS[role]
        return _openrouter_name(model) if via_openrouter else model

    @staticmethod
    def _account(usage: dict, u) -> float:
        """Add one response's usage to the turn's totals; return its cost in dollars."""
        cache_read = getattr(u, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(u, "cache_creation_input_tokens", 0) or 0
        detail = getattr(u, "cache_creation", None)
        write_1h = (getattr(detail, "ephemeral_1h_input_tokens", 0) or 0) if detail else 0
        usage["input"] += u.input_tokens or 0
        usage["output"] += u.output_tokens or 0
        usage["cacheRead"] += cache_read
        usage["cacheWrite"] += cache_write
        usage["cacheWrite1h"] += write_1h
        p_in, p_out, p_read, p_w5, p_w1h = PRICES.get(_price_key(usage["model"]), (0, 0, 0, 0, 0))
        return ((u.input_tokens or 0) * p_in + (u.output_tokens or 0) * p_out + cache_read * p_read
                + (cache_write - write_1h) * p_w5 + write_1h * p_w1h) / 1e6

    def _done(self, usage, cost, t0, label, is_error=False) -> dict:
        print(f"[claude-api] {label} turn {usage['model']}: ${cost:.4f} in={usage['input']} "
              f"cache_read={usage['cacheRead']} cache_write={usage['cacheWrite']} out={usage['output']}",
              flush=True)
        return {"type": "done", "isError": is_error, "durationMs": int((time.monotonic() - t0) * 1000),
                "costUsd": round(cost, 6), "usage": usage}

    async def run_turn(self, message, conversation: Conversation, *, system_prompt, role=CHAT,
                       max_tool_calls=10):
        t0 = time.monotonic()
        try:
            client, via_openrouter = self._client()
        except RuntimeError as e:
            yield {"type": "error", "text": str(e)}
            yield {"type": "done", "isError": True}
            return
        model = self._model(role, via_openrouter)
        usage, cost, calls = empty_usage(model), 0.0, 0
        history = conversation.data.setdefault("messages", [])
        if history and history[-1]["role"] == "user":
            # The last turn was cut off after tool results: keep alternation by adding to it.
            history[-1]["content"].append({"type": "text", "text": message})
        else:
            history.append({"role": "user", "content": [{"type": "text", "text": message}]})
        system = [{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}]
        tool_list = list(geometry_tools.tool_specs())

        while True:
            try:
                async with client.messages.stream(model=model, max_tokens=MAX_TOKENS, system=system,
                                                  tools=tool_list,
                                                  messages=_with_turn_marker(history)) as stream:
                    reply = await stream.get_final_message()
            except anthropic.APIError as e:
                yield {"type": "error", "text": f"Claude API error: {e}"}
                yield self._done(usage, cost, t0, "main", is_error=True)
                return
            cost += self._account(usage, reply.usage)
            history.append({"role": "assistant", "content": [_block_to_param(b) for b in reply.content]})

            tool_uses = []
            for block in reply.content:
                if block.type == "text" and block.text.strip():
                    yield {"type": "text", "text": block.text}
                elif block.type == "tool_use":
                    tool_uses.append(block)
                    yield {"type": "tool", "id": block.id, "name": block.name, "input": block.input}
            if not tool_uses or reply.stop_reason == "refusal":
                break

            # Every tool_use needs a tool_result in the next message, even ones we don't run.
            results, stop_reason = [], None
            for block in tool_uses:
                if reply.stop_reason == "max_tokens":
                    text, is_error = "Not run: the request was cut off at the output limit.", True
                    stop_reason = "The answer ran past the output limit. Ask again more narrowly."
                elif calls >= max_tool_calls:
                    text, is_error = "Not run: the tool-call limit for this answer was reached.", True
                    stop_reason = (f"Stopped this answer after {max_tool_calls} tool calls to keep cost "
                                   f"in check. Ask again more narrowly, or say \"continue\".")
                else:
                    calls += 1
                    text = await asyncio.to_thread(geometry_tools.call_tool, block.name, block.input)
                    is_error = False
                yield {"type": "tool_result", "id": block.id, "isError": is_error, "text": limit_text(text)}
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": text,
                                **({"is_error": True} if is_error else {})})
            history.append({"role": "user", "content": results})
            if stop_reason:
                yield {"type": "error", "text": stop_reason}
                yield self._done(usage, cost, t0, "main", is_error=True)
                return

        yield self._done(usage, cost, t0, "main")

    async def complete(self, prompt, *, system_prompt, role=SUMMARY):
        t0 = time.monotonic()
        try:
            client, via_openrouter = self._client()
        except RuntimeError as e:
            yield {"type": "error", "text": str(e)}
            yield {"type": "done", "isError": True}
            return
        model = self._model(role, via_openrouter)
        usage = empty_usage(model)
        try:
            async with client.messages.stream(model=model, max_tokens=2000,
                                              system=[{"type": "text", "text": system_prompt}],
                                              messages=[{"role": "user", "content": prompt}]) as stream:
                reply = await stream.get_final_message()
        except anthropic.APIError as e:
            yield {"type": "error", "text": f"Claude API error: {e}"}
            yield self._done(usage, 0.0, t0, "side", is_error=True)
            return
        cost = self._account(usage, reply.usage)
        for block in reply.content:
            if block.type == "text" and block.text.strip():
                yield {"type": "text", "text": block.text}
        yield self._done(usage, cost, t0, "side")
