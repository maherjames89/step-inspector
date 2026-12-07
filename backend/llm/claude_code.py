"""Backend: Claude Code, headless (`claude -p --output-format stream-json`).

Claude Code runs the agent loop and keeps the conversation (we resume its session id). It
reaches the tools only through our MCP server (mcp_server.py), a separate process that forwards
every call to the ToolHost's `remote` endpoint, so the tools run in the app's process on the
workspace's model. Auth is whatever the `claude` CLI is signed in with.
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from .base import CHAT, SUMMARY, Conversation, LLMBackend, ToolHost, limit_text
from .settings import settings

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _mcp_config_file(tools: ToolHost) -> Path:
    """Our MCP server, told where to forward tool calls, as a config file only this user can
    read (passing it inline would put the token on `claude`'s command line). Delete it after."""
    if tools.remote is None:
        raise RuntimeError("The Claude Code backend needs a ToolHost with a remote endpoint.")
    env = {"TOOLS_URL": tools.remote.url, "TOOLS_TOKEN": tools.remote.token}
    config = {"mcpServers": {"step": {
        "command": sys.executable, "args": [str(BACKEND_DIR / "mcp_server.py")], "env": env}}}
    fd, path = tempfile.mkstemp(prefix="mcp-", suffix=".json")      # created with mode 0600
    with os.fdopen(fd, "w") as f:
        json.dump(config, f)
    return Path(path)


NO_MCP = json.dumps({"mcpServers": {}})
# Claude runs from a folder outside the repo, so it does not load the developers' CLAUDE.md
# (project notes, test answer keys) into the app's conversations.
CLAUDE_CWD = Path(tempfile.gettempdir()) / "step-inspector-agent"

# Model per role; None = Claude Code's own default. Override with LLM_MODEL_CHAT / LLM_MODEL_SUMMARY.
MODELS = {CHAT: None, SUMMARY: "claude-haiku-5-5"}


def _usage(ev: dict) -> dict:
    """Token usage of a finished turn, including prompt-cache reads and writes."""
    u = ev.get("usage") or {}
    cc = u.get("cache_creation") or {}
    return {"input": u.get("input_tokens", 0), "cacheRead": u.get("cache_read_input_tokens", 0),
            "cacheWrite": u.get("cache_creation_input_tokens", 0),
            "cacheWrite1h": cc.get("ephemeral_1h_input_tokens", 0),
            "output": u.get("output_tokens", 0),
            "model": ",".join((ev.get("modelUsage") or {}).keys())}


def _result_text(content) -> str:
    if isinstance(content, list):
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return limit_text(str(content))


def _translate(ev: dict, conversation: Conversation | None, label: str):
    """One Claude Code stream-json event -> zero or more app events. conversation=None for
    side calls, which must not replace the chat's session."""
    t = ev.get("type")
    if t == "system" and ev.get("subtype") == "init":
        if conversation is not None:
            conversation.data["session_id"] = ev.get("session_id")
    elif t == "assistant":
        for block in ev["message"].get("content", []):
            if block.get("type") == "text" and block["text"].strip():
                yield {"type": "text", "text": block["text"]}
            elif block.get("type") == "tool_use":
                yield {"type": "tool", "id": block["id"],
                       "name": block["name"].removeprefix("mcp__step__"), "input": block.get("input", {})}
    elif t == "user":
        content = ev.get("message", {}).get("content", [])
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_result":
                yield {"type": "tool_result", "id": block["tool_use_id"],
                       "isError": bool(block.get("is_error")), "text": _result_text(block.get("content"))}
    elif t == "result":
        if conversation is not None:
            conversation.data["session_id"] = ev.get("session_id", conversation.data.get("session_id"))
        usage = _usage(ev)
        print(f"[claude-code] {label} turn {usage['model']}: "
              f"${ev.get('total_cost_usd', 0):.4f} in={usage['input']} cache_read={usage['cacheRead']} "
              f"cache_write={usage['cacheWrite']} (1h {usage['cacheWrite1h']}) out={usage['output']}",
              flush=True)
        yield {"type": "done", "isError": bool(ev.get("is_error")),
               "durationMs": ev.get("duration_ms"), "costUsd": ev.get("total_cost_usd"), "usage": usage}


class ClaudeCodeBackend(LLMBackend):
    name = "claude_code"

    def model_for(self, role: str) -> str | None:
        return settings().get(f"LLM_MODEL_{role.upper()}") or MODELS.get(role)

    def run_turn(self, message, conversation, *, tools, system_prompt, role=CHAT, max_tool_calls=10):
        return self._run(message, system_prompt, self.model_for(role), conversation, tools=tools,
                         max_tool_calls=max_tool_calls)

    def complete(self, prompt, *, system_prompt, role=SUMMARY):
        return self._run(prompt, system_prompt, self.model_for(role), None, tools=None)

    async def _run(self, message, system_prompt, model, conversation, *, tools, max_tool_calls=10):
        CLAUDE_CWD.mkdir(exist_ok=True)
        config = _mcp_config_file(tools) if tools else None
        cmd = [
            "claude", "-p", message,
            "--output-format", "stream-json", "--verbose",
            "--tools", "",
            "--strict-mcp-config",
            "--mcp-config", str(config) if config else NO_MCP,
            "--system-prompt", system_prompt,
        ]
        if tools:
            cmd += ["--allowedTools", "mcp__step"]
        if model:
            cmd += ["--model", model]
        if conversation is not None and conversation.data.get("session_id"):
            cmd += ["--resume", conversation.data["session_id"]]

        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=CLAUDE_CWD, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024,
        )
        label = "main" if conversation is not None else "side"
        got_done = False
        tool_calls = 0
        try:
            async for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for out in _translate(ev, conversation, label):
                    got_done |= out["type"] == "done"
                    yield out
                    if out["type"] == "tool":
                        tool_calls += 1
                # Safety net: a turn that keeps calling tools is stopped before it runs up the bill.
                if tool_calls > max_tool_calls and not got_done:
                    proc.kill()
                    print(f"[claude-code] stopped a turn after {tool_calls} tool calls", flush=True)
                    yield {"type": "error", "text": f"Stopped this answer after {max_tool_calls} tool "
                           f"calls to keep cost in check. Ask again more narrowly, or say \"continue\"."}
                    yield {"type": "done", "isError": True}
                    return
            await proc.wait()
            if not got_done:
                err = (await proc.stderr.read()).decode(errors="replace").strip()
                yield {"type": "error", "text": err or f"claude exited with code {proc.returncode}"}
                yield {"type": "done", "isError": True}
        finally:
            if proc.returncode is None:
                proc.kill()
            if config:
                config.unlink(missing_ok=True)
