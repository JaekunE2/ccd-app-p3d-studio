"""P3D Studio PCD editor backend (11-05).

Combines the point clouds of several captures (e.g. a lobby walk and an outside walk of the same floor) into
one new project: each layer gets a rigid transform (set by hand, by point pairs, or refined by ICP here),
crop boxes keep or cut regions, and "save" merges the full-resolution sources into
<edits>/<id>/merged.ply + edit.json (P3D_EDITS, see paths.py).

Layers are LOCAL point files (11-05 user: "로컬 PCD에서 불러오고 저장도 로컬에"): the coloured PCD of each
session (ns_data/lidar_init.ply), its coloured LAS (out/colored_best.las), the vendor SLAM LAS, earlier
edits, or any .ply/.las/.laz/.pcd path. Saving stays local; an edit goes to the NAS viewer only when it is
published explicitly (edit.json "publish": true, see nas_export.py).

Transforms and box matrices travel as 16 numbers in three.js order (column-major).
"""
from __future__ import annotations
import glob, hashlib, json, os, re, subprocess, sys, threading, time, traceback
from pathlib import Path
import numpy as np
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

import paths  # every location comes from the environment (paths.py)
W = paths.fwd(paths.WORK)                 # SN_*_SLAM_PRJ_* captures (catalog)
EDITS = paths.fwd(paths.EDITS)            # saved edits
CACHE = paths.fwd(paths.CACHE)            # preview chunks
P3D = paths.PIPELINE                      # optional pipeline folder (nas_export.py enables publishing)
LOCKDIR = os.environ.get('P3D_LOCK') or paths.fwd(paths.DATA / '.publish.lock')
# publishing to the NAS P3D viewer needs this PC's nas_export.py; off elsewhere (P3D_PUBLISH=0 forces it off)
PUBLISH = (P3D / 'nas_export.py').exists() and os.environ.get('P3D_PUBLISH', '1') != '0'
EXTS = ('.ply', '.las', '.laz', '.pcd')
PREVIEW_N, CHUNK = 3_000_000, 314572
router = APIRouter(prefix='/api/edit')
STATUS: dict[str, dict] = {}
_cache_lock = threading.Lock()


def mat(e):
    return np.asarray(e, float).reshape(4, 4).T  # three.js elements are column-major


def read_json(f):
    with open(f, encoding='utf-8') as fh:
        return json.load(fh)


def write_json(f, o):
    tmp = f + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(o, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, f)


def check_src(src):
    src = os.path.normpath(src or '').replace('\\', '/')
    if not src.lower().endswith(EXTS) or not os.path.isfile(src):
        raise HTTPException(400, f'점군 파일이 아닙니다 (.ply/.las/.laz/.pcd): {src}')
    return src


# ---------------------------------------------------------------- reading point files
def read_points(src):
    """any local point file -> xyz float64 (n,3), rgb uint8 (n,3)"""
    ext = os.path.splitext(src)[1].lower()
    if ext in ('.las', '.laz'):
        import laspy
        las = laspy.read(src)
        xyz = np.stack([np.asarray(las.x), np.asarray(las.y), np.asarray(las.z)], 1)
        dims = set(las.point_format.dimension_names)
        if {'red', 'green', 'blue'} <= dims and np.asarray(las.red).max() > 0:
            rgb = np.stack([np.asarray(las.red), np.asarray(las.green), np.asarray(las.blue)], 1).astype(float)
            if rgb.max() > 255:
                rgb /= 256
            return xyz, np.clip(rgb, 0, 255).astype(np.uint8)
        xyz, rgb = slam_tint(las, xyz)   # uncoloured SLAM cloud: height tint shaded by intensity
        return np.asarray(xyz, np.float64), np.clip(rgb, 0, 255).astype(np.uint8)
    if ext == '.ply':
        from plyfile import PlyData
        v = PlyData.read(src)['vertex']
        names = set(v.data.dtype.names)
        xyz = np.stack([v['x'], v['y'], v['z']], 1).astype(np.float64)
        if {'red', 'green', 'blue'} <= names:
            rgb = np.stack([v['red'], v['green'], v['blue']], 1)
        elif {'f_dc_0', 'f_dc_1', 'f_dc_2'} <= names:   # 3DGS splat: colour from the DC term
            rgb = (0.5 + 0.28209479 * np.stack([v['f_dc_0'], v['f_dc_1'], v['f_dc_2']], 1)) * 255
        else:
            rgb = np.full((len(xyz), 3), 180)
        return xyz, np.clip(rgb, 0, 255).astype(np.uint8)
    import open3d as o3d   # .pcd
    pc = o3d.io.read_point_cloud(src)
    xyz = np.asarray(pc.points, np.float64)
    rgb = np.asarray(pc.colors) * 255 if pc.has_colors() else np.full((len(xyz), 3), 180)
    return xyz, np.clip(rgb, 0, 255).astype(np.uint8)


def slam_tint(las, xyz):
    """same colouring as nas_export.slam_las (kept here so the editor runs without it)"""
    z = xyz[:, 2]; lo, hi = np.percentile(z, [1, 99])
    tt = np.clip((z - lo) / max(hi - lo, 1e-6), 0, 1)
    stops = np.array([[40, 70, 200], [40, 180, 200], [90, 200, 80], [240, 210, 60], [230, 80, 50]], float)
    k = np.minimum((tt * 4).astype(int), 3); fr = (tt * 4 - k)[:, None]
    col = stops[k] * (1 - fr) + stops[k + 1] * fr
    if 'intensity' in set(las.point_format.dimension_names):
        it = np.asarray(las.intensity, float); ilo, ihi = np.percentile(it, [2, 98])
        col = col * (0.45 + 0.55 * np.clip((it - ilo) / max(ihi - ilo, 1e-6), 0, 1))[:, None]
    return xyz, np.clip(col, 0, 255)


def cache_dir(src):
    return f"{CACHE}/{hashlib.sha1(src.lower().encode()).hexdigest()[:16]}"


def local_cloud(src):
    """a p3dc preview (≤3M shuffled points, chunked) of a local point file; returns the cache folder"""
    src = check_src(src)
    d = cache_dir(src)
    with _cache_lock:
        if os.path.exists(f'{d}/cloud.json') and read_json(f'{d}/cloud.json').get('sourceMtime') == os.path.getmtime(src):
            return d
        xyz, rgb = read_points(src)
        n0 = len(xyz)
        idx = np.random.default_rng(0).permutation(n0)[:PREVIEW_N]
        xyz, rgb = xyz[idx].astype(np.float32), rgb[idx]
        os.makedirs(d, exist_ok=True)
        chunks = []
        for k, s0 in enumerate(range(0, len(xyz), CHUNK)):
            f = f'chunk_{k:03d}.bin'
            with open(f'{d}/{f}', 'wb') as fh:
                fh.write(xyz[s0:s0 + CHUNK].tobytes()); fh.write(rgb[s0:s0 + CHUNK].tobytes())
            chunks.append({'file': f, 'count': int(min(CHUNK, len(xyz) - s0))})
        lo, hi = np.percentile(xyz, 0.5, 0), np.percentile(xyz, 99.5, 0)
        write_json(f'{d}/cloud.json', {'format': 'p3dc/1', 'name': os.path.basename(src), 'count': len(xyz),
                                       'sourceCount': n0, 'chunks': chunks, 'bbox': [lo.round(3).tolist(), hi.round(3).tolist()],
                                       'center': ((lo + hi) / 2).round(3).tolist(), 'source': src,
                                       'sourceMtime': os.path.getmtime(src), 'up': 'z'})
        return d


def load_preview(src, max_chunks=None):
    d = local_cloud(src)
    m = read_json(f'{d}/cloud.json')
    xs = []
    for ch in m['chunks'][:max_chunks]:
        with open(f"{d}/{ch['file']}", 'rb') as fh:
            b = fh.read()
        xs.append(np.frombuffer(b, np.float32, ch['count'] * 3).reshape(-1, 3))
    return np.concatenate(xs).astype(np.float64)


@router.get('/cloud/{name}')
def cloud_file(name: str, src: str):
    """cloud.json / chunk_NNN.bin of the preview of a local point file"""
    if not re.fullmatch(r'cloud\.json|chunk_\d{3}\.bin', name):
        raise HTTPException(404, 'not found')
    f = f'{local_cloud(src)}/{name}'
    if not os.path.exists(f):
        raise HTTPException(404, 'not found')
    return FileResponse(f)


def apply_T(xyz, T):
    return xyz @ T[:3, :3].T + T[:3, 3]


def crop_mask(xyz, crops, layer_idx):
    mine = [c for c in crops if c.get('targets', 'all') == 'all' or layer_idx in c['targets']]

    def inside(c):
        Bi = np.linalg.inv(mat(c['M']))
        return np.all(np.abs(xyz @ Bi[:3, :3].T + Bi[:3, 3]) <= 0.5, 1)
    m = np.ones(len(xyz), bool)
    keeps = [c for c in mine if c['mode'] == 'keep']
    if keeps:
        k = np.zeros(len(xyz), bool)
        for c in keeps:
            k |= inside(c)
        m &= k
    for c in mine:
        if c['mode'] != 'keep':
            m &= ~inside(c)
    return m


# ---------------------------------------------------------------- lasso cuts (11-06)
RASTER = 2048   # the editor rasterises the same polygon at the same size (editor.js CUT_R)


def cut_mask(xyz, cuts):
    """keep-mask of RAW source points (before the layer transform) under a layer's lasso cuts.
    A cut is {M: 16 numbers, three.js order: source -> clip at the time of the cut (projection · view · layer T),
    poly: [[x, y], ...] in NDC, mode: 'in' (delete inside) | 'out' (delete outside)}. Like CloudCompare's
    segmentation it goes through the whole depth; points behind the camera count as outside."""
    keep = np.ones(len(xyz), bool)
    if not cuts:
        return keep
    import cv2
    for c in cuts:
        M = mat(c['M'])
        img = np.zeros((RASTER, RASTER), np.uint8)
        p = np.asarray(c['poly'], float)
        px = np.stack([(p[:, 0] + 1) / 2 * (RASTER - 1), (1 - p[:, 1]) / 2 * (RASTER - 1)], 1)
        cv2.fillPoly(img, [np.round(px).astype(np.int32)], 1)
        for s in range(0, len(xyz), 4_000_000):
            q = xyz[s:s + 4_000_000]
            cx = q @ M[0, :3] + M[0, 3]; cy = q @ M[1, :3] + M[1, 3]; w = q @ M[3, :3] + M[3, 3]
            ok = w > 1e-9
            ws = np.where(ok, w, 1.0)
            u = np.round((np.clip(cx / ws, -2, 2) + 1) / 2 * (RASTER - 1)).astype(np.int64)
            v = np.round((1 - np.clip(cy / ws, -2, 2)) / 2 * (RASTER - 1)).astype(np.int64)
            inb = ok & (u >= 0) & (u < RASTER) & (v >= 0) & (v < RASTER)
            ins = np.zeros(len(q), bool)
            ins[inb] = img[v[inb], u[inb]] > 0
            keep[s:s + len(q)] &= ~ins if c.get('mode', 'in') == 'in' else ins
    return keep


def layer_keep(xyz_raw, L, crops, k):
    """lasso cuts of layer L (source frame), then its transform and the crop boxes (world): keep-mask, world xyz"""
    keep = cut_mask(xyz_raw, L.get('cuts') or [])
    w = apply_T(xyz_raw, mat(L['T']))
    keep &= crop_mask(w, crops, k)
    return keep, w


# ---------------------------------------------------------------- catalog of local point files
def _names():
    try:
        return read_json(paths.STATE / 'session_names.json')['names']
    except (OSError, ValueError, KeyError):
        return {}


def _info(f, kind, label):
    st = os.stat(f)
    return {'kind': kind, 'label': label, 'src': f.replace('\\', '/'), 'mb': round(st.st_size / 1e6, 1),
            'when': time.strftime('%m-%d %H:%M', time.localtime(st.st_mtime))}


@router.get('/catalog')
def catalog():
    names, sess = _names(), {}
    for pj in sorted(glob.glob(f'{W}/projects/SN_*_SLAM_PRJ_*')):
        i = os.path.basename(pj)
        for sub, lab in (('ns_data', '컬러 PCD'), ('ns_data_person', '컬러 PCD (사람 포함)')):
            f = f'{pj}/{sub}/lidar_init.ply'
            if os.path.exists(f):
                sess.setdefault(i, []).append(_info(f, 'pcd', lab))
        f = f'{pj}/out/colored_best.las'
        if os.path.exists(f):
            sess.setdefault(i, []).append(_info(f, 'colored', '컬러 LAS (전체 점)'))
    for root in [r for r in os.environ.get('P3D_SLAM_ROOTS', ';'.join(paths.PROC_ROOTS)).split(';') if r]:
        for las in glob.glob(f'{root}/SN_*/SlamProject_SLAM_PRJ_*/temp/optimised_*.las'):
            m = re.search(r'SN_(\d+)[/\\]SlamProject_SLAM_PRJ_(\d+)', las)
            i = f'SN_{int(m[1]):05d}_SLAM_PRJ_{int(m[2]):03d}'
            if not any(x['kind'] == 'slam' for x in sess.get(i, [])) or las > max(x['src'] for x in sess[i] if x['kind'] == 'slam'):
                sess[i] = [x for x in sess.get(i, []) if x['kind'] != 'slam'] + [_info(las, 'slam', 'SLAM 점군 (색 없음)')]
    bad = set()
    try:
        bad = set(read_json(paths.STATE / 'session_names.json').get('bad', []))
    except (OSError, ValueError):
        pass
    projects = [{'id': i, 'name': (names.get(i, {}).get('name') or i), 'bad': i in bad,
                 'clouds': sorted(c, key=lambda x: ['pcd', 'colored', 'slam'].index(x['kind']))}
                for i, c in sorted(sess.items())]
    projects = [p for p in projects if p['clouds']]
    import edit_assets   # which of mesh / textured / gs each capture has (merged along on save)
    for p in projects:
        p['assets'] = sorted(edit_assets.project_assets({'project': p['id'], 'src': p['clouds'][0]['src']}))
    return {'projects': projects, 'edits': list_edits(), 'files': list_files(), 'publish': PUBLISH}


def list_edits():
    out = []
    for f in sorted(glob.glob(f'{EDITS}/EDIT_*/edit.json')):
        e = read_json(f)
        d = os.path.dirname(f).replace('\\', '/')
        out.append({**{k: e.get(k) for k in ('id', 'name', 'created', 'updated', 'count', 'status', 'publish')},
                    'src': f'{d}/merged.ply' if os.path.exists(f'{d}/merged.ply') else None,
                    'assets': [k for k, f in (('mesh', 'mesh.ply'), ('textured', 'textured.glb'), ('gs', 'gs.ply'))
                               if os.path.exists(f'{d}/{f}')]})
    return out


# ---------------------------------------------------------------- named local files, renaming (11-06)
FILES = f'{EDITS}/_files.json'   # {src: {name, added}}: point files added by path, with the user's names
_names_lock = threading.Lock()


def _read_files():
    try:
        return read_json(FILES)
    except (OSError, ValueError):
        return {}


def list_files():
    import edit_assets
    out = []
    for src, v in _read_files().items():
        ok = os.path.isfile(src)
        out.append({'src': src, 'name': v.get('name') or os.path.basename(src), 'exists': ok,
                    'assets': sorted(edit_assets.project_assets({'project': '', 'src': src})) if ok else [],
                    'mb': round(os.path.getsize(src) / 1e6, 1) if ok else 0, 'added': v.get('added')})
    return sorted(out, key=lambda x: x['added'] or '', reverse=True)


def _remember_file(src):
    with _names_lock:
        f = _read_files()
        if src not in f:
            os.makedirs(EDITS, exist_ok=True)
            f[src] = {'name': os.path.splitext(os.path.basename(src))[0], 'added': time.strftime('%Y-%m-%d %H:%M')}
            write_json(FILES, f)
        return f[src]['name']


def _on_viewer(i):
    if not PUBLISH:
        return False
    try:
        x = read_json(f'{paths.VIEWER}/index.json')
        return any(p['id'] == i for p in x.get('projects', []) + x.get('archived', []))
    except (OSError, ValueError):
        return False


def _reindex():
    """rewrite the NAS viewer index with the new titles (lists what is published, rebuilds nothing)"""
    while True:
        try:
            os.mkdir(LOCKDIR); break
        except FileExistsError:
            time.sleep(15)
    try:
        with open(f'{EDITS}/_reindex.log', 'w', encoding='utf-8') as log:
            subprocess.call([sys.executable, str(P3D / 'nas_export.py'), '--only', '__reindex__'], cwd=str(P3D),
                            stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, PYTHONUTF8='1'))
    finally:
        os.rmdir(LOCKDIR)


class RenameReq(BaseModel):
    kind: str   # project (session_names.json) | edit (edit.json) | file (_files.json)
    id: str     # project id / edit id / file path
    name: str


@router.post('/rename')
def rename(r: RenameReq):
    name = r.name.strip()[:80]
    if not name:
        raise HTTPException(400, '이름이 비었습니다')
    viewer = False
    if r.kind == 'project':
        if not re.fullmatch(r'SN_\d{5}_SLAM_PRJ_\d{3}', r.id):
            raise HTTPException(400, 'bad id')
        f = str(paths.STATE / 'session_names.json')
        with _names_lock:
            bak = f + time.strftime('.bak_rename_%Y%m%d')
            if not os.path.exists(bak):
                import shutil
                shutil.copyfile(f, bak)
            d = read_json(f)
            d.setdefault('names', {}).setdefault(r.id, {})['name'] = name
            write_json(f, d)
        viewer = _on_viewer(r.id)
    elif r.kind == 'edit':
        f = f'{EDITS}/{r.id}/edit.json'
        if not re.fullmatch(r'EDIT_[\w-]+', r.id) or not os.path.exists(f):
            raise HTTPException(404, 'no such edit')
        e = read_json(f); e['name'] = name; write_json(f, e)
        viewer = bool(e.get('publish'))
    elif r.kind == 'file':
        with _names_lock:
            fs = _read_files()
            if r.id not in fs:
                raise HTTPException(404, 'no such file')
            fs[r.id]['name'] = name; write_json(FILES, fs)
    else:
        raise HTTPException(400, 'bad kind')
    if viewer:   # the NAS viewer shows the new title after a quick index rewrite
        threading.Thread(target=_reindex, daemon=True).start()
    return {'ok': True, 'viewer': viewer}


class ForgetReq(BaseModel):
    src: str


@router.post('/forget')
def forget(r: ForgetReq):
    """drop a path-added file from the list (the file itself stays)"""
    with _names_lock:
        fs = _read_files(); fs.pop(r.src, None); write_json(FILES, fs)
    return {'ok': True}


@router.get('/get/{eid}')
def get_edit(eid: str):
    f = f'{EDITS}/{eid}/edit.json'
    if not re.fullmatch(r'EDIT_[\w-]+', eid) or not os.path.exists(f):
        raise HTTPException(404, 'no such edit')
    return read_json(f)


@router.get('/probe')
def probe(src: str):
    """check a typed path before it becomes a layer"""
    src = check_src(src)
    import edit_assets
    return {'src': src, 'mb': round(os.path.getsize(src) / 1e6, 1), 'name': _remember_file(src),
            'assets': sorted(edit_assets.project_assets({'project': '', 'src': src}))}


# ---------------------------------------------------------------- alignment
class AlignReq(BaseModel):
    ref: str               # local point file of the fixed layer
    ref_T: list
    mov: str
    mov_T: list
    max_dist: float = 0.6  # m, first ICP scale
    voxel: float = 0.05
    yaw_only: bool = True  # both clouds are gravity-aligned (SLAM with IMU): solve x, y, z, yaw only
    # 11-06: align on what is left after the lasso cuts (source frame) and crop boxes (world, targets 'all')
    ref_cuts: list = []
    mov_cuts: list = []
    ref_crops: list = []
    mov_crops: list = []


def _yaw_project(D):
    yaw = np.arctan2(D[1, 0], D[0, 0]); c, s = np.cos(yaw), np.sin(yaw)
    P = np.eye(4); P[:2, :2] = [[c, -s], [s, c]]; P[:3, 3] = D[:3, 3]
    return P


def _prep(src, T, voxel, o3d, cuts=(), crops=()):
    raw = load_preview(src, 6 if (cuts or crops) else 3)   # a cut-down layer gets more of its preview
    w = apply_T(raw[cut_mask(raw, cuts)], T)
    w = w[crop_mask(w, crops, 0)]
    if len(w) < 500:
        raise HTTPException(400, f'자른 뒤 남은 점이 너무 적습니다 ({len(w)}점): {os.path.basename(src)}')
    pc = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(w))
    pc = pc.voxel_down_sample(voxel)
    pc.estimate_normals(o3d.geometry.KDTreeSearchParamHybrid(radius=voxel * 4, max_nn=30))
    return pc


def _result(D, ev, r, t0):
    newT = D @ mat(r.mov_T)
    return {'T': newT.T.reshape(-1).tolist(), 'fitness': ev.fitness, 'rmse': ev.inlier_rmse,
            'moved_m': float(np.linalg.norm(D[:3, 3])), 'turned_deg': float(np.degrees(np.arctan2(D[1, 0], D[0, 0]))),
            'sec': round(time.time() - t0, 1)}


@router.post('/icp')
def icp(r: AlignReq):
    import open3d as o3d
    t0 = time.time()
    A = _prep(r.ref, mat(r.ref_T), r.voxel, o3d, r.ref_cuts, r.ref_crops)
    B = _prep(r.mov, mat(r.mov_T), r.voxel, o3d, r.mov_cuts, r.mov_crops)
    reg = o3d.pipelines.registration
    D = np.eye(4)
    for d in (r.max_dist, r.max_dist / 3, max(r.voxel * 2, r.max_dist / 10)):
        res = reg.registration_icp(B, A, d, D, reg.TransformationEstimationPointToPlane(), reg.ICPConvergenceCriteria(max_iteration=60))
        D = _yaw_project(res.transformation) if r.yaw_only else res.transformation
    return _result(D, reg.evaluate_registration(B, A, max(r.voxel * 2, r.max_dist / 10), D), r, t0)


@router.post('/global')
def global_align(r: AlignReq):
    """rough automatic alignment (FPFH + RANSAC on a coarse grid) when the layers start far apart"""
    import open3d as o3d
    t0 = time.time()
    v = max(r.voxel, 0.25)
    A = _prep(r.ref, mat(r.ref_T), v, o3d, r.ref_cuts, r.ref_crops)
    B = _prep(r.mov, mat(r.mov_T), v, o3d, r.mov_cuts, r.mov_crops)
    reg = o3d.pipelines.registration
    f = lambda pc: reg.compute_fpfh_feature(pc, o3d.geometry.KDTreeSearchParamHybrid(radius=v * 5, max_nn=100))
    res = reg.registration_ransac_based_on_feature_matching(
        B, A, f(B), f(A), True, v * 1.5, reg.TransformationEstimationPointToPoint(False), 3,
        [reg.CorrespondenceCheckerBasedOnEdgeLength(0.9), reg.CorrespondenceCheckerBasedOnDistance(v * 1.5)],
        reg.RANSACConvergenceCriteria(400000, 0.999))
    D = _yaw_project(res.transformation) if r.yaw_only else res.transformation
    return _result(D, reg.evaluate_registration(B, A, v * 1.5, D), r, t0)


# ---------------------------------------------------------------- save (local) / publish (explicit)
class SaveReq(BaseModel):
    name: str
    layers: list            # [{src, name, project, T, cuts}]
    crops: list = []        # [{M, mode: keep|cut, targets: 'all' | [layer index]}]
    voxel: float = 0.0      # m; 0 = keep every point
    eid: str | None = None  # overwrite this edit instead of making a new one
    publish: bool = True    # 11-06: register on the P3D viewer (NAS) right after the local save
    assets: bool = True     # 11-06: also merge the layers' mesh / textured mesh / 3DGS (edit_assets.py)


def _write_ply(f, xyz, rgb):
    v = np.empty(len(xyz), [('x', 'f4'), ('y', 'f4'), ('z', 'f4'), ('red', 'u1'), ('green', 'u1'), ('blue', 'u1')])
    v['x'], v['y'], v['z'] = xyz.T.astype(np.float32)
    v['red'], v['green'], v['blue'] = rgb.T
    tmp = f + '.tmp'
    with open(tmp, 'wb') as fh:
        fh.write((f'ply\nformat binary_little_endian 1.0\nelement vertex {len(v)}\n'
                  'property float x\nproperty float y\nproperty float z\n'
                  'property uchar red\nproperty uchar green\nproperty uchar blue\nend_header\n').encode())
        fh.write(v.tobytes())
    os.replace(tmp, f)


def _save_job(eid, r: SaveReq):
    st = STATUS[eid]
    d = f'{EDITS}/{eid}'
    try:
        xs, cs, srcs = [], [], []
        for k, L in enumerate(r.layers):
            st.update(stage=f'레이어 {k + 1}/{len(r.layers)} 원본 읽는 중: {L.get("name", L["src"])}')
            raw, rgb = read_points(check_src(L['src']))
            m, xyz = layer_keep(raw, L, r.crops, k)
            del raw
            xs.append(xyz[m]); cs.append(rgb[m]); srcs.append({'source': L['src'], 'points': int(m.sum()), 'of': int(len(m))})
        xyz, rgb = np.concatenate(xs), np.concatenate(cs)
        if r.voxel > 0:
            st.update(stage=f'{r.voxel * 100:.0f} cm 격자로 합치는 중 ({len(xyz):,}점)')
            import open3d as o3d
            pc = o3d.geometry.PointCloud(o3d.utility.Vector3dVector(xyz))
            pc.colors = o3d.utility.Vector3dVector(rgb / 255.0)
            pc = pc.voxel_down_sample(r.voxel)
            xyz, rgb = np.asarray(pc.points), np.clip(np.asarray(pc.colors) * 255 + 0.5, 0, 255).astype(np.uint8)
        st.update(stage=f'저장 중 ({len(xyz):,}점)')
        _write_ply(f'{d}/merged.ply', xyz, rgb)
        n = int(len(xyz)); del xs, cs, xyz, rgb
        assets = {}
        if r.assets:   # the captures' mesh / textured mesh / GS, moved and cut the same way
            import edit_assets
            assets = edit_assets.merge_all(d, r.layers, r.crops, st)
        e = read_json(f'{d}/edit.json')
        e.update(count=n, sources=srcs, assets=assets, status='saved', updated=time.strftime('%Y-%m-%d %H:%M'))
        write_json(f'{d}/edit.json', e)
        if r.publish and PUBLISH:
            st.update(stage='로컬에 저장됨 → P3D 뷰어 등록 중', count=n)
            _publish_steps(eid, st)
            st.update(stage=f'로컬에 저장됨: {d}/merged.ply · P3D 뷰어에 등록됨', done=True)
        else:
            st.update(stage=f'로컬에 저장됨: {d}/merged.ply', done=True, count=n)
    except Exception as ex:
        traceback.print_exc()
        st.update(stage=f'실패: {ex}', done=True, error=True)


@router.post('/save')
def save(r: SaveReq):
    if not r.layers:
        raise HTTPException(400, '레이어가 없습니다')
    for L in r.layers:
        check_src(L.get('src'))
    if r.eid:
        if not re.fullmatch(r'EDIT_[\w-]+', r.eid) or not os.path.exists(f'{EDITS}/{r.eid}/edit.json'):
            raise HTTPException(404, 'no such edit')
        eid = r.eid
        e = read_json(f'{EDITS}/{eid}/edit.json')
    else:
        eid = 'EDIT_' + time.strftime('%Y%m%d_%H%M%S')
        e = {'id': eid, 'created': time.strftime('%Y-%m-%d %H:%M'), 'publish': False}
    if STATUS.get(eid, {}).get('done') is False:
        raise HTTPException(409, '이 편집은 아직 저장 중입니다')
    os.makedirs(f'{EDITS}/{eid}', exist_ok=True)
    e.update(name=r.name.strip() or eid, layers=r.layers, crops=r.crops, voxel=r.voxel, status='saving')
    write_json(f'{EDITS}/{eid}/edit.json', e)
    STATUS[eid] = {'id': eid, 'stage': '시작', 'done': False}
    threading.Thread(target=_save_job, args=(eid, r), daemon=True).start()
    return {'id': eid}


def _publish_job(eid):
    st = STATUS[eid]
    try:
        _publish_steps(eid, st)
        st.update(stage='NAS 뷰어에 게시됨', done=True)
    except Exception as ex:
        traceback.print_exc()
        st.update(stage=f'게시 실패: {ex}', done=True, error=True)


def _publish_steps(eid, st):
    d = f'{EDITS}/{eid}'
    if True:
        e = read_json(f'{d}/edit.json'); e['publish'] = True; write_json(f'{d}/edit.json', e)
        st.update(stage='NAS 뷰어 게시 대기 (다른 게시 작업이 끝나길 기다림)')
        while True:
            try:
                os.mkdir(LOCKDIR); break
            except FileExistsError:
                time.sleep(15)
        try:
            st.update(stage='NAS 뷰어에 게시 중')
            with open(f'{d}/publish.log', 'w', encoding='utf-8') as log:
                rc = subprocess.call([sys.executable, str(P3D / 'nas_export.py'), '--only', eid], cwd=str(P3D),
                                     stdout=log, stderr=subprocess.STDOUT, env=dict(os.environ, PYTHONUTF8='1', PYTHONUNBUFFERED='1'))
        finally:
            os.rmdir(LOCKDIR)
        if rc:
            raise RuntimeError(f'nas_export 실패 (rc {rc}), {d}/publish.log 참조')
        e = read_json(f'{d}/edit.json'); e['status'] = 'published'; write_json(f'{d}/edit.json', e)


@router.post('/publish/{eid}')
def publish(eid: str):
    """send a saved edit to the NAS viewer (only on request; saving alone stays local)"""
    if not PUBLISH:
        raise HTTPException(400, '이 PC에서는 NAS 뷰어 게시를 쓸 수 없습니다 (nas_export.py 없음)')
    if not re.fullmatch(r'EDIT_[\w-]+', eid) or not os.path.exists(f'{EDITS}/{eid}/merged.ply'):
        raise HTTPException(404, '저장된 편집이 없습니다')
    if STATUS.get(eid, {}).get('done') is False:
        raise HTTPException(409, '이 편집은 아직 작업 중입니다')
    STATUS[eid] = {'id': eid, 'stage': '게시 시작', 'done': False}
    threading.Thread(target=_publish_job, args=(eid,), daemon=True).start()
    return {'id': eid}


@router.get('/status/{eid}')
def status(eid: str):
    if eid not in STATUS:
        raise HTTPException(404, 'unknown')
    return STATUS[eid]
