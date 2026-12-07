"""Files: the frontend, export downloads and thickness heat maps written by the tools."""

import re

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

import config

router = APIRouter()


def _file_in(folder, name: str, pattern: str, what: str):
    """A file the tools wrote, by a name that must match `pattern` (no paths, no guessing)."""
    path = folder / name
    if not re.fullmatch(pattern, name) or not path.exists():
        raise HTTPException(404, f"No such {what}")
    return path


@router.get("/api/exports/{name}")
def download_export(name: str):
    """Files written by the export tool, served as downloads."""
    path = _file_in(config.EXPORTS_DIR, name, r"[A-Za-z0-9_-]+-\d{8}-\d{6}\.(csv|json)", "export")
    return FileResponse(path, filename=name,
                        media_type="text/csv" if name.endswith(".csv") else "application/json")


@router.get("/api/thickness/{name}")
def thickness_map(name: str):
    """Per-vertex thickness maps written by the wall_thickness tool, for the viewer's heat map."""
    path = _file_in(config.THICKNESS_DIR, name, r"thickness-solid\d+-\d{8}-\d{6}\.json", "map")
    return FileResponse(path, media_type="application/json")


@router.get("/")
def index():
    return FileResponse(config.FRONTEND_DIR / "index.html")
