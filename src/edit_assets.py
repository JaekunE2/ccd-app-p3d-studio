"""Mesh, textured mesh and 3DGS of the layers of a PCD edit, moved and cut like the points (11-06).

A capture's coloured PCD, Poisson mesh (out/mesh_sensor_c.ply), textured mesh (out/mesh_textured.glb) and GS
(<work>/out/splat_sn<N>_<P>_dn.ply) share one z-up frame (checked on SN_00022 PRJ_003), so the transform
found on the points (gizmo / pairs / ICP) applies unchanged to them. Lasso cuts and crop boxes remove a face
when its centroid is removed, and a Gaussian when its centre is. Gaussians also turn: quaternion and the SH
degree 1-3 coefficients (rotation matrix per band fitted on sampled directions, 3DGS / gsplat basis).
An earlier edit can be a layer too: its own mesh.ply / textured.glb / gs.ply go along.
"""
from __future__ import annotations
import os, re, subprocess, sys
from pathlib import Path
import numpy as np
import edit_api as ea


def _early():
    try:
        sys.path.insert(0, str(ea.P3D))
        import nas_export
        return nas_export.EARLY
    except Exception:
        return {}


def project_assets(L):
    """{'mesh': ply, 'textured': glb, 'gs': splat ply} of the capture (or edit) a layer came from"""
    p, src = L.get('project') or '', (L.get('src') or '').replace('\\', '/')
    if re.fullmatch(r'EDIT_[\w-]+', p):
        d = f'{ea.EDITS}/{p}'
        c = {'mesh': f'{d}/mesh.ply', 'textured': f'{d}/textured.glb', 'gs': f'{d}/gs.ply'}
        return {k: f for k, f in c.items() if os.path.exists(f)}
    m = re.fullmatch(r'SN_(\d+)_SLAM_PRJ_(\d+)', p)
    if not m:
        return sidecar(src)
    person = '/ns_data_person/' in src
    pj = f'{ea.W}/projects/{p}'
    c = {'mesh': f'{pj}/out/mesh_sensor_c.ply',
         'textured': f'{pj}/out{"_person" if person else ""}/mesh_textured.glb',
         'gs': f'{ea.W}/out/splat_sn{int(m[1])}_{int(m[2])}_dn{"_person" if person else ""}.ply'}
    for k, f in _early().get(p, {}).items():
        if k in c and not os.path.exists(c[k]):
            c[k] = f
    return {k: f for k, f in c.items() if os.path.exists(f)}


def sidecar(src):
    """a cloud added by path: <name>.mesh.ply / <name>.textured.glb / <name>.gs.ply next to it, or (a folder
    laid out like an edit) mesh.ply / textured.glb / gs.ply. They must be in the cloud's own coordinates."""
    if not src or not os.path.isfile(src):
        return {}
    d, stem = os.path.dirname(src), os.path.splitext(os.path.basename(src))[0]
    out = {}
    for k, ext in (('mesh', 'mesh.ply'), ('textured', 'textured.glb'), ('gs', 'gs.ply')):
        for c in (f'{d}/{stem}.{ext}', f'{d}/{ext}'):
            if os.path.isfile(c) and os.path.normcase(os.path.abspath(c)) != os.path.normcase(os.path.abspath(src)):
                out[k] = c.replace('\\', '/'); break
    return out


def _keep(xyz, L, crops, k):
    keep, _ = ea.layer_keep(np.asarray(xyz, np.float64), L, crops, k)
    return keep


def merge_mesh(layers, crops, out):
    import trimesh
    parts = []
    for k, L in enumerate(layers):
        f = L['_assets'].get('mesh')
        if not f:
            continue
        m = trimesh.load(f, process=False, force='mesh')
        keep = _keep(m.vertices[m.faces].mean(1), L, crops, k)
        m.update_faces(keep); m.remove_unreferenced_vertices()
        m.apply_transform(ea.mat(L['T']))
        parts.append(m)
    if not parts:
        return None
    trimesh.util.concatenate(parts).export(out)
    return out


def merge_textured(layers, crops, out):
    import trimesh
    sc, n = trimesh.Scene(), 0
    for k, L in enumerate(layers):
        f = L['_assets'].get('textured')
        if not f:
            continue
        s = trimesh.load(f, process=False)
        if isinstance(s, trimesh.Trimesh):
            s = trimesh.Scene(s)
        for node in s.graph.nodes_geometry:
            T0, gname = s.graph[node]
            g = s.geometry[gname].copy()
            g.apply_transform(T0)
            keep = _keep(g.vertices[g.faces].mean(1), L, crops, k)
            g.update_faces(keep); g.remove_unreferenced_vertices()
            g.apply_transform(ea.mat(L['T']))
            sc.add_geometry(g, geom_name=f'layer{k}_{gname}'); n += 1
    if not n:
        return None
    sc.export(out)
    return out


# ---------------------------------------------------------------- Gaussians
_C1 = 0.4886025119029199
_C2 = (1.0925484305920792, -1.0925484305920792, 0.31539156525252005, -1.0925484305920792, 0.5462742152960396)
_C3 = (-0.5900435899266435, 2.890611442640554, -0.4570457994644658, 0.3731763325901154, -0.4570457994644658,
       1.445305721320277, -0.5900435899266435)


def _sh_basis(d):
    """real SH degree 1-3 (15 functions) in the 3DGS / gsplat convention, d (n,3) unit"""
    x, y, z = d[:, 0], d[:, 1], d[:, 2]
    xx, yy, zz = x * x, y * y, z * z
    return np.stack([
        -_C1 * y, _C1 * z, -_C1 * x,
        _C2[0] * x * y, _C2[1] * y * z, _C2[2] * (2 * zz - xx - yy), _C2[3] * x * z, _C2[4] * (xx - yy),
        _C3[0] * y * (3 * xx - yy), _C3[1] * x * y * z, _C3[2] * y * (4 * zz - xx - yy), _C3[3] * z * (2 * zz - 3 * xx - 3 * yy),
        _C3[4] * x * (4 * zz - xx - yy), _C3[5] * z * (xx - yy), _C3[6] * x * (xx - 3 * yy)], 1)


def sh_rotation(R, n):
    """X (n,n) with  sum_k (X c)_k Y_k(d) = sum_k c_k Y_k(R^T d): the colour seen along d after the turn is
    the colour seen along R^T d before it. n = 3 / 8 / 15 coefficients (degree 1 / 2 / 3)."""
    d = np.random.default_rng(0).normal(size=(4000, 3)); d /= np.linalg.norm(d, axis=1, keepdims=True)
    A, B = _sh_basis(d)[:, :n], _sh_basis(d @ R)[:, :n]
    return np.linalg.lstsq(A, B, rcond=None)[0]   # A X = B  ->  Y(d) (X c) = Y(R^T d) c


def _qmul(a, b):  # (w, x, y, z)
    w1, x1, y1, z1 = a.T; w2, x2, y2, z2 = b.T
    return np.stack([w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2, w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
                     w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2], 1)


def merge_gs(layers, crops, out):
    from plyfile import PlyData, PlyElement
    from scipy.spatial.transform import Rotation
    arrs, dtype, skipped = [], None, []
    for k, L in enumerate(layers):
        f = L['_assets'].get('gs')
        if not f:
            continue
        a = PlyData.read(f)['vertex'].data
        if dtype is not None and a.dtype != dtype:
            skipped.append(os.path.basename(f)); continue
        dtype = a.dtype
        xyz = np.stack([a['x'], a['y'], a['z']], 1).astype(np.float64)
        keep = _keep(xyz, L, crops, k)
        a = a[keep].copy(); xyz = xyz[keep]
        T = ea.mat(L['T']); R = T[:3, :3]
        w = ea.apply_T(xyz, T)
        a['x'], a['y'], a['z'] = w[:, 0], w[:, 1], w[:, 2]
        names = a.dtype.names
        if 'rot_0' in names:
            qx, qy, qz, qw = Rotation.from_matrix(R).as_quat()
            q = np.stack([a['rot_0'], a['rot_1'], a['rot_2'], a['rot_3']], 1).astype(np.float64)
            q = _qmul(np.tile([qw, qx, qy, qz], (len(q), 1)), q)
            for j in range(4):
                a[f'rot_{j}'] = q[:, j]
        if 'nx' in names:
            nrm = np.stack([a['nx'], a['ny'], a['nz']], 1) @ R.T
            a['nx'], a['ny'], a['nz'] = nrm[:, 0], nrm[:, 1], nrm[:, 2]
        nr = sum(1 for x in names if x.startswith('f_rest_')) // 3   # per colour channel (channel-major)
        if nr in (3, 8, 15) and not np.allclose(R, np.eye(3)):
            X = sh_rotation(R, nr)
            for ch in range(3):
                cols = [f'f_rest_{ch * nr + j}' for j in range(nr)]
                blk = np.stack([a[c] for c in cols], 1).astype(np.float64) @ X.T
                for j, c in enumerate(cols):
                    a[c] = blk[:, j]
        arrs.append(a)
    if not arrs:
        return None, skipped
    PlyData([PlyElement.describe(np.concatenate(arrs), 'vertex')]).write(out)
    sc = Path(__file__).resolve().parent / 'splat_convert.py'
    if not sc.exists():
        sc = Path(__file__).resolve().parent / 'splat_convert.py'   # shared package: shipped next to this file
    subprocess.call([sys.executable, str(sc), out], cwd=str(sc.parent),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out, skipped


def merge_all(d, layers, crops, st):
    """write d/mesh.ply, d/textured.glb, d/gs.ply (+ gs.splat) for the layers that have them; returns a summary"""
    layers = [dict(L, _assets=project_assets(L)) for L in layers]
    done = {}
    for kind, fn, out in (('mesh', merge_mesh, 'mesh.ply'), ('textured', merge_textured, 'textured.glb'), ('gs', merge_gs, 'gs.ply')):
        have = [L['name'] for L in layers if kind in L['_assets']]
        f = f'{d}/{out}'
        if not have:
            if os.path.exists(f):
                os.remove(f)
            continue
        label = {'mesh': '메시', 'textured': '텍스처 메시', 'gs': '3DGS'}[kind]
        st.update(stage=f'{label} 합치는 중 ({len(have)}개 레이어)')
        r = fn(layers, crops, f)
        if kind == 'gs':
            r, skipped = r
            if skipped:
                done['gs_skipped'] = skipped
        if r:
            done[kind] = have
    return done
