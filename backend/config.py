"""Paths the backend writes to, in one place."""

from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
WORK_DIR = BACKEND_DIR / ".work"          # uploads, thickness maps, exports (gitignored)
