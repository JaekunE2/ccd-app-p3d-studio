"""Where P3D Studio reads and writes. Every location comes from the environment (the hub fills it in from the
app's install settings, start.ps1 sets the defaults); nothing points at a particular machine.

  P3D_DATA_DIR      data root (required): work/, edits/, raw/, state/, cache/ live under it by default
  P3D_WORK          work root: processed projects (projects/<id>/out, ns_data), exported splats, runs
  P3D_EDITS         editor saves (EDIT_<time>/merged.ply + edit.json)
  P3D_RAW_ROOTS     ';'-separated folders that hold raw captures (SN_*/SLAM_PRJ_*)
  P3D_PROC_ROOTS    ';'-separated folders that hold processed SLAM projects
  P3D_STATE         UI state: the selected project (config.json) and capture names (session_names.json)
  P3D_PIPELINE_DIR  folder with the pipeline step scripts (optional; viewer and editor work without it)
  P3D_VIEWER_DIR    a published-viewer folder served at /nas (optional)
"""
from __future__ import annotations
import os
from pathlib import Path

SRC = Path(__file__).resolve().parent


def _dir(env: str, default: Path) -> Path:
    v = os.environ.get(env, "").strip()
    return Path(v) if v else default


def _list(env: str, default: list[str]) -> list[str]:
    v = os.environ.get(env, "").strip()
    items = [x.strip().replace("\\", "/") for x in v.split(";") if x.strip()] if v else default
    return [x if x.endswith("/") else x + "/" for x in items]


DATA = _dir("P3D_DATA_DIR", SRC.parent / "data")
WORK = _dir("P3D_WORK", DATA / "work")
EDITS = _dir("P3D_EDITS", DATA / "edits")
CACHE = _dir("P3D_CACHE", DATA / "cache" / "edit")
STATE = _dir("P3D_STATE", DATA / "state")
PIPELINE = _dir("P3D_PIPELINE_DIR", SRC)
VIEWER = os.environ.get("P3D_VIEWER_DIR", "").strip()
RAW_ROOTS = _list("P3D_RAW_ROOTS", [str(DATA / "raw").replace("\\", "/")])
PROC_ROOTS = [r.rstrip("/") for r in _list("P3D_PROC_ROOTS", [str(DATA).replace("\\", "/")])]
LEGACY_ID = os.environ.get("P3D_LEGACY_ID", "")   # a project whose results live in WORK/out (older layout)

for _d in (WORK, EDITS, STATE):
    _d.mkdir(parents=True, exist_ok=True)


def fwd(p) -> str:
    return str(p).replace("\\", "/")
