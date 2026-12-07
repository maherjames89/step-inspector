"""Export: write a list of records to CSV or JSON under .work/exports/ for download."""

import csv
import io
import json
import re
import time

from config import WORK_DIR

from .registry import ToolError, op


@op
def export(model, items: list, format: str = "csv", filename: str = "results") -> dict:
    """Export a table (a list of records, e.g. holes with positions and diameters) to a CSV or
    JSON file the user can download from the chat. Use it when the user wants data out of the
    app, and as the last step of extraction workflows. List fields (e.g. center) are written as
    their JSON text. Returns the file name, row count and columns, not the contents."""
    fmt = format.lower()
    if fmt not in ("csv", "json"):
        raise ToolError('format must be "csv" or "json"')
    rows = [r if isinstance(r, dict) else {"value": r} for r in items]
    cols = list(dict.fromkeys(k for r in rows for k in r))
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in r.items()})
        text = buf.getvalue()
    else:
        text = json.dumps(rows, indent=2)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", filename).strip("-") or "results"
    name = f"{stem}-{time.strftime('%Y%m%d-%H%M%S')}.{fmt}"
    out_dir = WORK_DIR / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / name).write_text(text)
    return {"filename": name, "url": f"/api/exports/{name}", "format": fmt, "rows": len(rows),
            "columns": cols, "notes": [f"exported {len(rows)} rows to {name}"]}


