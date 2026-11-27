"""P3D Studio — web UI for our own Pocket3D pipeline (SLAM GO POST replacement).

Run:  python app/server.py      ->  http://127.0.0.1:5180
Backend: FastAPI job runner over the same CLI scripts. Frontend: three.js viewers.
"""
from __future__ import annotations
import asyncio, json, os, subprocess, sys, time, threading, glob
from pathlib import Path
import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipeline import STEPS, ROOT, OUT, serialize, cfg, outdir, workroot  # noqa: E402
import paths  # noqa: E402

app = FastAPI(title="P3D Studio")


@app.middleware("http")
async def _no_store(request, call_next):
    # every /api answer depends on the selected project; a cached copy shows the previous one
    resp = await call_next(request)
    if not request.url.path.startswith("/files/"):    # page + api; big result files may still cache
        resp.headers["Cache-Control"] = "no-store"
    return resp
JOBS: dict[str, dict] = {}
LOCK = threading.Lock()


class RunReq(BaseModel):
    params: dict = {}


def _run(job_id: str, argv: list):
    job = JOBS[job_id]
    try:
        p = subprocess.Popen(argv, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", bufsize=1)
        job["pid"] = p.pid
        for line in p.stdout:
            line = line.rstrip("\n")
            if "\r" in line:
                line = line.split("\r")[-1]
            if not line.strip():
                continue
            job["log"].append(line)
            del job["log"][:-4000]
        p.wait()
        job["code"] = p.returncode
    except Exception as e:                       # noqa: BLE001
        job["log"].append(f"[error] {e}")
        job["code"] = -1
    job["end"] = time.time()
    job["state"] = "done" if job["code"] == 0 else "failed"


@app.get("/api/steps")
def api_steps():
    return {"steps": serialize(), "root": str(ROOT)}


@app.get("/api/project")
def api_project():
    OUT = outdir()
    runs = sorted(glob.glob(str(ROOT / "runs" / "*" / "*" / "*")), key=os.path.getmtime, reverse=True)
    arts = {
        "colored_las": (OUT / "colored_mean.las").exists(),
        "mesh": (OUT / "mesh_poisson.ply").exists(),
        "dataset": (ROOT / "ns_data2" / "transforms.json").exists(),
        "splat_ply": sorted(glob.glob(str(OUT / "splat*.ply"))),
        "runs": [str(Path(r).relative_to(ROOT)) for r in runs[:10]],
    }
    m = json.load(open(OUT / "compare_metrics.json")) if (OUT / "compare_metrics.json").exists() else {}
    return {"artifacts": arts, "metrics": m}


@app.post("/api/run/{key}")
def api_run(key: str, req: RunReq):
    step = next((s for s in STEPS if s.key == key), None)
    if step is None:
        raise HTTPException(404, "unknown step")
    with LOCK:
        if any(j["state"] == "running" and j["gpu"] for j in JOBS.values()) and step.gpu:
            raise HTTPException(409, "GPU 작업이 이미 실행 중입니다")
        job_id = f"{key}-{int(time.time())}"
        argv = step.resolved(req.params)
        # started by the hub: GPU steps wait their turn in the hub's GPU queue (ccd gpu run) like every other GPU job
        hub = os.environ.get("HUB_DIR", "")
        if step.gpu and hub and os.path.isfile(os.path.join(hub, "ccd.js")):
            argv = [os.environ.get("HUB_NODE") or "node", os.path.join(hub, "ccd.js"), "gpu", "run",
                    "--mem", os.environ.get("P3D_GPU_MEM", "12G"), "--est", os.environ.get("P3D_GPU_EST", "2h"),
                    "--label", f"p3d-{key}", "--"] + argv
        JOBS[job_id] = dict(id=job_id, step=key, argv=argv, log=[], state="running",
                            start=time.time(), end=None, code=None, gpu=step.gpu, pid=None)
    threading.Thread(target=_run, args=(job_id, argv), daemon=True).start()
    return {"job": job_id, "argv": argv}


@app.get("/api/jobs")
def api_jobs():
    return [{k: v for k, v in j.items() if k != "log"} | {"lines": len(j["log"])}
            for j in sorted(JOBS.values(), key=lambda x: -x["start"])]


@app.get("/api/log/{job_id}")
async def api_log(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(404, "unknown job")

    async def gen():
        sent = 0
        while True:
            job = JOBS[job_id]
            while sent < len(job["log"]):
                yield f"data: {json.dumps(job['log'][sent])}\n\n"
                sent += 1
            if job["state"] != "running":
                yield f"event: end\ndata: {json.dumps(job['state'])}\n\n"
                return
            await asyncio.sleep(0.4)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/api/stop/{job_id}")
def api_stop(job_id: str):
    job = JOBS.get(job_id)
    if not job or job["state"] != "running" or not job["pid"]:
        raise HTTPException(400, "not running")
    subprocess.run(["taskkill", "/PID", str(job["pid"]), "/T", "/F"], capture_output=True)
    job["state"] = "stopped"
    return {"ok": True}


# ---------- data endpoints for the viewers ----------
_cache: dict[str, bytes] = {}


@app.get("/api/points")
def api_points(max_points: int = 2000000, source: str = "colored"):   # 0 = every point
    OUT = outdir()
    """xyz float32 + rgb uint8 packed binary."""
    key = f"{source}-{max_points}"
    if key not in _cache:
        import laspy
        from p3d_common import LAS
        las = laspy.read(str(OUT / "colored_mean.las") if source == "colored" else LAS)
        xyz = np.stack([las.x, las.y, las.z], 1).astype(np.float32)
        if source == "colored":
            rgb = np.stack([las.red, las.green, las.blue], 1) // 257
        else:
            i = np.asarray(las.intensity); rgb = np.repeat(np.clip(i, 0, 255)[:, None], 3, 1)
        if max_points and len(xyz) > max_points:
            sel = np.random.default_rng(0).choice(len(xyz), max_points, replace=False)
            xyz, rgb = xyz[sel], rgb[sel]
        _cache[key] = xyz.tobytes() + rgb.astype(np.uint8).tobytes()
    return Response(_cache[key], media_type="application/octet-stream")


def _splat_project(stem):
    """splat_sn12_13_dn[_person] -> SN_00012_SLAM_PRJ_013 (sn7_* -> SN_00007_SLAM_PRJ_001); '' if unknown.
    Splats from Delta land in the shared out/ dir, so their project comes from the run name."""
    import re
    m = re.match(r"splat_sn(\d+)_(\d+)_", stem + "_")
    if m:
        return f"SN_{int(m.group(1)):05d}_SLAM_PRJ_{int(m.group(2)):03d}"
    if stem.startswith("splat_sn7_"):
        return "SN_00007_SLAM_PRJ_001"
    return ""


def _project_splats():
    """all exported splat .ply files, newest first, the selected project's own ones first"""
    import glob as _g
    W = workroot()
    cands = sorted(set(_g.glob(str(W / "out" / "splat_*.ply")) +
                       _g.glob(str(W / "projects" / "*" / "out" / "splat_*.ply"))),
                   key=os.path.getmtime, reverse=True)
    cur = cfg().get("id", "")
    def mine(c):
        pid = _splat_project(Path(c).stem) or (Path(c).parent.parent.name if "projects" in Path(c).parts else "")
        return pid == cur
    return [c for c in cands if mine(c)], cands


@app.get("/api/splat")
def api_splat(path: str = "", max_points: int = 900000, min_opacity: float = 0.05):
    OUT = outdir()
    """3DGS .ply -> xyz float32 + rgb uint8. Splat colours live in f_dc_* (SH), not in red/green/blue,
    so a plain PLY loader in the browser would show black points."""
    import glob as _g
    from plyfile import PlyData
    W = workroot()
    f = (W / path) if path else None
    if not f or not f.exists():
        cands = _project_splats()[0]
        if not cands:
            raise HTTPException(404, "이 프로젝트의 3DGS 없음 — 학습·내보내기 후 표시됩니다")
        f = Path(cands[0])
    key = f"splat-{f}-{max_points}-{min_opacity}"
    if key not in _cache:
        v = PlyData.read(str(f))["vertex"]
        names = set(v.data.dtype.names)
        xyz = np.stack([v["x"], v["y"], v["z"]], 1).astype(np.float32)
        if {"f_dc_0", "f_dc_1", "f_dc_2"} <= names:
            C0 = 0.28209479177387814
            rgb = np.clip(0.5 + C0 * np.stack([v["f_dc_0"], v["f_dc_1"], v["f_dc_2"]], 1), 0, 1) * 255
        elif {"red", "green", "blue"} <= names:
            rgb = np.stack([v["red"], v["green"], v["blue"]], 1).astype(np.float32)
        else:
            rgb = np.full((len(xyz), 3), 200.0)
        if "opacity" in names:
            keep = 1 / (1 + np.exp(-np.asarray(v["opacity"]))) > min_opacity
            xyz, rgb = xyz[keep], rgb[keep]
        if max_points and len(xyz) > max_points:
            sel = np.random.default_rng(0).choice(len(xyz), max_points, replace=False)
            xyz, rgb = xyz[sel], rgb[sel]
        _cache[key] = xyz.tobytes() + rgb.astype(np.uint8).tobytes()
    return Response(_cache[key], media_type="application/octet-stream")


LEGACY_ID = paths.LEGACY_ID   # optional: a project whose results live in the shared out/ dir
# where raw captures (SN_*/SLAM_PRJ_*) live (P3D_RAW_ROOTS, in order: a capture found in two roots is listed once,
# from the first one).
SCAN_ROOTS = paths.RAW_ROOTS
PROC_ROOTS = paths.PROC_ROOTS                # where processed projects live (raw drive stays raw-only)


def _project_id(raw: str) -> str:
    p = Path(raw)
    return f"{p.parent.name}_{p.name}"


def _bad_sessions():
    """captures the user marked as cut short; hidden from the project list"""
    try:
        return set(json.loads((paths.STATE / "session_names.json").read_text(encoding="utf-8")).get("bad", []))
    except Exception:
        return set()


def _session_names():
    """user-given capture names (session_names.json next to the code), re-read on every listing"""
    try:
        return json.loads((paths.STATE / "session_names.json").read_text(encoding="utf-8")).get("names", {})
    except Exception:
        return {}


@app.get("/api/projects")
def api_projects():
    """Captures on disk: a raw SLAM_PRJ_* folder plus, when it exists, the processed SlamProject
    that carries the SLAM poses and point cloud we need."""
    import xml.etree.ElementTree as ET
    found, seen = [], set()
    for root in SCAN_ROOTS:
        if not Path(root).exists():
            continue
        for raw in sorted(glob.glob(root + "SN_*/SLAM_PRJ_*")):
            raw = raw.replace("\\", "/")
            if _project_id(raw) in seen or _project_id(raw) in _bad_sessions():
                continue
            seen.add(_project_id(raw))
            sn = str(Path(raw).parent).replace("\\", "/")
            # processed projects live on the work drive; keep the raw drive raw-only
            prj = ""
            snname = Path(sn).name
            cands = []
            for pr in PROC_ROOTS:
                cands.append(f"{pr}/{snname}/SlamProject_{Path(raw).name}")
                generic = f"{pr}/{snname}/SlamProject"
                # a generic SlamProject belongs to whichever raw folder its .sprj names
                for spr in glob.glob(generic + "/*.sprj"):
                    try:
                        droot = (ET.parse(spr).getroot().findtext("Data/DataRootPath") or "")
                        if droot.replace("\\", "/").rstrip("/").lower() == raw.lower():
                            cands.append(generic)
                    except Exception:
                        pass
            cands.append(f"{sn}/SlamProject_{Path(raw).name}")       # legacy: next to the raw folder
            def completeness(p):
                try:
                    if not Path(p).exists():
                        return -1
                except OSError:
                    return -1
                try:
                    n = len(glob.glob(p + "/3DGS/3DGS/images/0/*.jpg"))
                    has_pose = (Path(p + "/odometer/HF_odometry.txt").exists()
                                or Path(p + "/temp/IMUPOS.bin").exists())
                    has_las = bool(glob.glob(p + "/temp/optimised_*.las"))
                except OSError:
                    return -1
                return n + (100000 if has_pose and has_las else 0)
            best = max(cands, key=completeness)
            if completeness(best) > 0:
                prj = best
            for cand in ([] if prj else sorted(glob.glob(sn + "/*/*.sprj"))):
                try:
                    t = ET.parse(cand).getroot()
                    droot = (t.findtext("Data/DataRootPath") or "").replace("\\", "/").rstrip("/")
                    if droot.lower() == raw.lower():
                        prj = str(Path(cand).parent).replace("\\", "/")
                        break
                except Exception:
                    pass
            has_video = bool(glob.glob(raw + "/PANO_CAM/*.insv") or glob.glob(raw + "/PANO_CAM/*.mp4"))
            las = sorted(glob.glob(prj + "/temp/optimised_*.las")) if prj else []
            odo = bool(prj and (Path(prj + "/odometer/HF_odometry.txt").exists()
                                or Path(prj + "/temp/temp/HF_odometry.txt").exists()
                                or Path(prj + "/temp/IMUPOS.bin").exists()))   # our loader reads IMUPOS too
            imgs = bool(prj and (glob.glob(prj + "/3DGS/3DGS/images/0/*.jpg")
                                 or glob.glob(prj + "/3DGS/images/0/*.jpg")))
            # an exported dataset is enough to view a project: the coloured cloud, camera path and splats all
            # live under the work drive, so frames moved to another disk (or mid-move) must not hide it
            exported = (workroot() / f"projects/{_project_id(raw)}/ns_data/transforms.json").exists()
            ready = bool((las and odo and imgs) or exported)
            found.append({
                "id": _project_id(raw), "raw": raw, "prj": prj,
                "name": _session_names().get(_project_id(raw), {}).get("name", ""),
                "video": has_video, "poses": odo, "cloud": bool(las), "frames": imgs,
                "ready": ready,
                "status": ("사용 가능" if ready else
                           ("프레임 추출 필요(0단계 frames)" if (odo and las and has_video) else
                            ("SLAM 처리 필요(0단계)" if has_video else "영상 없음"))),
                "out": f"projects/{_project_id(raw)}/out",
            })
    cur = cfg()
    return {"projects": found, "current": cur}


class SelectReq(BaseModel):
    raw: str
    prj: str = ""


@app.post("/api/select_project")
def api_select_project(req: SelectReq):
    pid = _project_id(req.raw)
    out = "out" if LEGACY_ID and pid == LEGACY_ID else f"projects/{pid}/out"   # 기존 결과 유지
    dataset = "ns_data2" if LEGACY_ID and pid == LEGACY_ID else f"projects/{pid}/ns_data"
    conf = {"raw": req.raw, "prj": req.prj, "out": out, "dataset": dataset,
            "work": str(workroot()).replace("\\", "/"), "id": pid}
    (workroot() / out).mkdir(parents=True, exist_ok=True)
    (paths.STATE / "config.json").write_text(json.dumps(conf, indent=1), encoding="utf-8")
    _cache.clear()
    return conf


@app.get("/api/cameras")
def api_cameras(max_n: int = 400):
    """Camera poses for the viewer: from the exported dataset when present, else straight from
    the SLAM trajectory + refined hand-eye calibration.

    One frame is several dataset entries (two lenses x three virtual views) and the two fisheye
    lenses face opposite ways, so sampling entries uniformly draws frusta that flip back and forth
    along the walk. Only one representative view per frame gets a frustum; the full walk comes back
    separately as `path` so the viewer can draw it as a line."""
    c = cfg()
    tj = workroot() / c.get("dataset", "ns_data2") / "transforms.json"
    poses, path, src = [], [], ""
    CV2GL = np.diag([1, -1, -1, 1.0])
    if tj.exists():
        meta = json.loads(tj.read_text(encoding="utf-8"))
        fr = sorted(meta["frames"], key=lambda f: (f.get("frame_idx", 0), f["file_path"]))
        mats = [np.array(f["transform_matrix"]) @ CV2GL for f in fr]

        # the walk itself: one position per frame, in capture order
        seen, pos = set(), []
        for f, m in zip(fr, mats):
            key = f.get("frame_idx", f["file_path"])
            if key in seen:
                continue
            seen.add(key)
            pos.append(m[:3, 3].tolist())
        pstep = max(1, len(pos) // 2000)
        path = pos[::pstep]

        # frusta: the canonical view only (lens 0, centre), so they all face the same way
        canon = [(f, m) for f, m in zip(fr, mats) if "_l0_c" in f["file_path"]] or list(zip(fr, mats))
        step = max(1, len(canon) // max_n)
        poses = [m.tolist() for _, m in canon[::step]]
        src = f"dataset ({len(seen)} frames, {len(fr)} views)"
        # export_ns2 writes w/fl_x per frame (mixed train/eval resolutions); older datasets have them global
        cam0 = meta if "w" in meta else meta["frames"][0]
        fov = 2 * np.degrees(np.arctan(cam0["w"] / (2 * cam0["fl_x"])))
    else:
        sys.path.insert(0, str(ROOT))
        from p3d_common import frame_times, Trajectory, refined, T_wc_img
        ft = frame_times(); tr = Trajectory(); cal = refined()
        lens0 = sorted(cal)[0]
        idx = [i for i in range(len(ft)) if all(tr.valid(ft[i] + cc["dt"]) for cc in cal.values())]
        path = [T_wc_img(tr, ft[i], cal[lens0])[:3, 3].tolist() for i in idx]
        step = max(1, len(idx) // max(1, max_n))
        poses = [T_wc_img(tr, ft[i], cal[lens0]).tolist() for i in idx[::step]]
        src = f"trajectory ({len(idx)} frames)"
        fov = 120.0
    # the walk and the device heading straight from the SLAM trajectory of the selected project:
    # the dataset only holds the frames that survived time-sync/step, so its path was a fragment, and
    # its canonical view is lens 0, which looks along body +y, 90 deg off where the device points.
    # Body +x is the heading (mean cosine with the walking direction 0.71-0.96 on SN_00012/14).
    arrows = []
    prj = c.get("prj", "")
    tp = next((q for q in (Path(prj) / "odometer" / "HF_odometry.txt", Path(prj) / "temp" / "IMUPOS.bin")
               if prj and q.exists()), None)
    if tp is not None:
        sys.path.insert(0, str(ROOT))
        from p3d_common import Trajectory
        tr = Trajectory(str(tp))
        P = tr.p
        seg = np.r_[0, np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))]
        keep = np.searchsorted(seg, np.arange(0, seg[-1], 0.03))      # one point per 3 cm walked
        path = P[keep].tolist()
        ai = np.searchsorted(seg, np.arange(0, seg[-1], max(0.25, seg[-1] / 400)))
        fwd = tr.rot[ai].apply(np.array([1.0, 0, 0]))
        arrows = np.hstack([P[ai], fwd]).round(4).tolist()
        src = f"SLAM trajectory ({seg[-1]:.1f} m walked) + {src}"
    return {"poses": poses, "path": path, "arrows": arrows, "source": src, "fov": fov, "project": c.get("id", "")}


@app.get("/api/splats")
def api_splats():
    """every exported splat (one per training run) the viewer can switch between"""
    import glob as _g
    items = []
    W = workroot()
    own, every = _project_splats()
    for ply in own + [c for c in every if c not in own]:
        p = Path(ply)
        sp = p.with_suffix(".splat")
        items.append({"name": p.stem.replace("splat_", ""), "ply": p.name,
                      "dir": str(p.parent.relative_to(workroot())).replace("\\", "/"),
                      "splat": sp.name if sp.exists() else None,
                      "mb": round(p.stat().st_size / 1e6, 1),
                      "when": time.strftime("%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
                      "project": _splat_project(p.stem), "mine": ply in own})
    return {"splats": items}


@app.get("/api/ensure_splat")
def api_ensure_splat(name: str = ""):
    OUT = outdir()
    """Give the viewer a .splat URL, converting from the exported .ply on first use.

    The nerfstudio .ply is ~8x larger because of SH degree-3 coefficients the viewer never reads,
    and that size is what makes the browser load crawl.
    """
    import glob as _g
    W = workroot()
    own, every = _project_splats()
    # an explicit name may pick any run; the default is the selected project's newest splat only,
    # never another project's (its path and cloud would not match)
    cands = [c for c in every if Path(c).stem == f"splat_{name}"] if name else own
    if not cands:
        raise HTTPException(404, "이 프로젝트의 3DGS 없음 — 학습·내보내기 후 표시됩니다")
    ply = Path(cands[0])
    sp = ply.with_suffix(".splat")
    if not sp.exists() or sp.stat().st_mtime < ply.stat().st_mtime:
        sys.path.insert(0, str(ROOT))
        from splat_convert import convert
        convert(str(ply), str(sp))
    rel = str(sp.relative_to(workroot())).replace("\\", "/")
    return {"url": f"/anyfile/{rel}", "name": ply.stem.replace("splat_", ""), "mb": round(sp.stat().st_size / 1e6, 1),
            "splats": sp.stat().st_size // 32, "source_mb": round(ply.stat().st_size / 1e6, 1)}


@app.get("/api/trajectory")
def api_trajectory():
    from p3d_common import Trajectory
    tr = Trajectory()
    p = tr.p[::10].astype(float)
    return {"points": p.tolist(), "t0": float(tr.t[0]), "t1": float(tr.t[-1])}


@app.get("/api/file")
def api_file(path: str):
    f = (ROOT / path).resolve()
    if not str(f).startswith(str(ROOT)) or not f.exists():
        raise HTTPException(404, "not found")
    return FileResponse(str(f))


@app.get("/")
def index():
    # version the script URL by its mtime: a browser that cached app.js before the no-store header
    # kept running the old viewer even after a normal reload
    st = Path(__file__).parent / "static"
    v = int((st / "app.js").stat().st_mtime)
    html = (st / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace('src="/static/app.js"', f'src="/static/app.js?v={v}"'))


# clean URLs for viewer assets: the splat library sniffs the format from the file extension
@app.get("/anyfile/{rel:path}")
def api_anyfile(rel: str):
    """serve any file under the work root (viewer assets live in several out dirs)"""
    f = (workroot() / rel).resolve()
    if not str(f).startswith(str(workroot())) or not f.exists():
        raise HTTPException(404, "not found")
    return FileResponse(str(f))


@app.get("/api/assets")
def api_assets(project: str = "", scope: str = "active"):
    """every viewable artefact on disk, tagged with the project it belongs to.
    scope=active (default) keeps only the active project's assets; scope=all returns everything."""
    import glob as _g
    W = workroot()
    cur = cfg()
    want = project or cur.get("id", "")

    def project_of(path: Path) -> str:
        parts = path.as_posix().split("/")
        if "projects" in parts:                      # projects/<id>/out/<file>
            return parts[parts.index("projects") + 1]
        if path.name.startswith("splat_"):           # exported next to the runs, not the project
            exp = path.stem.replace("splat_", "")
            known = [Path(p).name for p in _g.glob(str(W / "projects" / "*"))]
            for cf in _g.glob(str(W / "runs" / exp / "*" / "*" / "config.yml")):
                # the dataset path is serialised as a multi-line pathlib object, so match on ids
                txt = Path(cf).read_text(encoding="utf-8", errors="replace")
                for pid in known:
                    if pid in txt:
                        return pid
                return LEGACY_ID
        return LEGACY_ID                             # the shared out/ dir predates per-project dirs

    seen, items = set(), []
    roots = [W / "out"] + [Path(p) for p in _g.glob(str(W / "projects" / "*" / "out"))]
    for r in roots:
        for pat, kind in (("mesh*.ply", "mesh"), ("*.glb", "textured"),
                          ("colored_*.las", "cloud"), ("splat_*.ply", "splat")):
            for f in sorted(_g.glob(str(r / pat)), key=os.path.getmtime, reverse=True):
                p = Path(f)
                if p.as_posix() in seen:
                    continue
                seen.add(p.as_posix())
                items.append({"kind": kind, "name": p.stem, "file": p.name,
                              "url": "/anyfile/" + str(p.relative_to(W)).replace("\\", "/"),
                              "mb": round(p.stat().st_size / 1e6, 1),
                              "when": time.strftime("%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
                              "project": project_of(p)})
    if scope != "all" and want:
        items = [a for a in items if a["project"] == want]
    items.sort(key=lambda a: (a["kind"], a["when"]), reverse=True)
    return {"assets": items, "project": want, "scope": scope}


@app.get("/files/{name:path}")
def api_files(name: str):
    """serve the active project's output dir with clean, extension-preserving URLs"""
    W = workroot()
    f = (outdir() / name).resolve()
    if not f.exists():                                  # fall back to the shared out dir
        f = (W / "out" / name).resolve()
    if not str(f).startswith(str(W)) or not f.exists():
        raise HTTPException(404, "not found")
    return FileResponse(str(f))
# 11-05: PCD editor (static/editor.html): merge / align / crop published clouds into a new project
from edit_api import router as _edit_router  # noqa: E402
app.include_router(_edit_router)


@app.get("/editor")
def editor_page():
    return FileResponse(str(Path(__file__).parent / "static" / "editor.html"))


if paths.VIEWER and os.path.isdir(paths.VIEWER):   # an optional published-viewer folder the editor loads
    app.mount("/nas", StaticFiles(directory=paths.VIEWER), name="nas")
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

if __name__ == "__main__":
    import uvicorn
    sys.path.insert(0, str(ROOT))
    # loopback by default; set P3D_HOST (e.g. 0.0.0.0) only behind a firewall rule you control
    host = os.environ.get("P3D_HOST", "127.0.0.1")
    port = int(os.environ.get("P3D_PORT", "5180"))
    uvicorn.run(app, host=host, port=port, log_level="warning")
