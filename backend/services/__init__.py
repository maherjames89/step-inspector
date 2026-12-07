"""What the app does, with no HTTP in it: open a file, describe a selection, run a chat turn,
run a saved workflow. The api/ routers call these and only translate to and from HTTP / SSE;
services stream plain event dicts (the shapes llm/base.py defines, plus workflow events)."""
