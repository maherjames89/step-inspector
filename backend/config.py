"""Paths and limits, in one place. (Model names and API keys belong to the LLM layer:
llm/settings.py and backend/.env.)"""

from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
SAMPLES_DIR = BACKEND_DIR.parent / "samples"
PROMPTS_DIR = BACKEND_DIR / "prompts"
WORKFLOWS_DIR = BACKEND_DIR.parent / "workflows"   # saved workflows (JSON, committed)

WORK_DIR = BACKEND_DIR / ".work"            # everything the app writes (gitignored)
MODELS_DIR = WORK_DIR / "models"            # uploaded STEP files, by content hash
EXPORTS_DIR = WORK_DIR / "exports"          # export tool output, served at /api/exports/<name>
THICKNESS_DIR = WORK_DIR / "thickness"      # heat maps, served at /api/thickness/<name>

MAX_UPLOAD_MB = 200
MAX_WORKSPACES = 20                         # open workspaces kept; least recently used go first
MAX_TOOL_CALLS = 10                         # per chat turn; each LLM backend stops a turn past this


def prompt(name: str) -> str:
    """A system prompt from prompts/<name>.md."""
    return (PROMPTS_DIR / f"{name}.md").read_text().strip()
