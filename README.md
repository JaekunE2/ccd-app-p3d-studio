# P3D Studio

A local web studio for handheld LiDAR + 360 camera captures: a point-cloud / mesh / 3D Gaussian Splatting viewer and
a **point-cloud editor** (`/editor`) that merges several scans into one cloud.

## What you can do

- **View** the coloured point cloud, camera path, meshes (`.ply`, textured `.glb`) and splats (`.ply` → `.splat`) of a project.
- **Edit** (`/editor`): add point files (`.ply` `.las` `.laz` `.pcd`) as layers, move them by hand, by point pairs or with
  ICP / global alignment, cut with a lasso, keep or remove regions with crop boxes, and **save** the merged result
  (`<data>/edits/EDIT_<time>/merged.ply` + `edit.json`). Saved edits can be reopened, renamed and saved again.
- **Process** (optional): run pipeline steps when `P3D_PIPELINE_DIR` points at the processing scripts.

No capture yet? Press **Make sample scene**: it writes a small synthetic room into the data folder (a viewer cloud and two
overlapping scans for the editor).

## Install (Agent CLI Hub)

Apps → **App Store** → P3D Studio → **Install**. Settings:

| setting | meaning |
|---|---|
| Data folder (`P3D_DATA_DIR`) | required. `raw/` captures, `work/` results, `edits/` editor saves, `state/` UI state |
| Port (`P3D_PORT`) | loopback port, default 5180 |
| Extra capture folders (`P3D_RAW_ROOTS`) | optional, `;`-separated |
| Pipeline scripts folder (`P3D_PIPELINE_DIR`) | optional |
| Published viewer folder (`P3D_VIEWER_DIR`) | optional, served at `/nas` |
| Existing Python (`P3D_PYTHON`) | optional; otherwise `setup.ps1` creates `.venv` in the app folder |
| Editor alignment tools (`P3D_EDITOR_DEPS`) | `1` installs Open3D + trimesh (ICP, voxel merge) |

Installing runs `setup.ps1` (Python 3.10–3.12 venv inside the app folder). **Start** launches the server hidden and
waits for it; **Stop** ends only the process this app started. Uninstalling stops the server and removes the app
folder; the data folder is never deleted.

P3D Studio is an add-on for the CCD hub (`requires`: the hub's `web-apps` plugin). The hub starts and stops it, and
serves it **under the hub's own URL and token** (`/app-<id>/<token>/`, the sidebar entry and the Apps view), so it is
reachable wherever the hub is, phone included; the studio itself listens on loopback only. Opening it while it is
stopped makes the main hub start it. GPU steps of the pipeline wait in the hub's GPU queue (`ccd gpu run`,
`P3D_GPU_MEM` / `P3D_GPU_EST` to change the request).

## Without the hub

```powershell
$env:P3D_DATA_DIR = '<your data folder>'
powershell -File setup.ps1
powershell -File start.ps1 -Sample    # http://127.0.0.1:5180/  and  /editor
powershell -File stop.ps1
```

## Layout

```
app.json            hub manifest (settings, actions, store page)
setup.ps1 start.ps1 stop.ps1 uninstall.ps1 lib.ps1
src/                server.py (FastAPI), paths.py (all locations), editor backend, static viewer + editor
tools/make_sample.py
icon.svg  screenshots/
```

Every location comes from the environment (see `src/paths.py`); the server listens on 127.0.0.1 unless `P3D_HOST` is set.

## Compatibility

An add-on for CCD (Agent CLI Hub). Requires CCD `>=1.0.0` with the App Store and Plugin API v1 (`requires` in `app.json`).
Tested on 2026-11-27 against agent-cli-hub `dev_side` 667a68f (CCD 1.0.0) with the App Store / Plugin API v1 changes: install, setup, run, open in the hub, update, uninstall.

## License

MIT (see LICENSE).
