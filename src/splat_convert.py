"""3DGS .ply -> .splat (32 bytes/splat) for fast browser loading.

nerfstudio writes the full INRIA ply: 62 float properties per splat, of which 45 are SH degree-3
coefficients (73% of the file) that a DC-only viewer never reads. The .splat format keeps
position, scale, DC colour and rotation only — ~8x smaller and trivial to parse in the browser.

  python splat_convert.py out/splat_p3d_lidarinit.ply [out/splat_p3d_lidarinit.splat]
"""
import numpy as np, sys, os
from plyfile import PlyData

SH_C0 = 0.28209479177387814


def convert(src, dst=None, min_opacity=0.0):
    dst = dst or os.path.splitext(src)[0] + ".splat"
    v = PlyData.read(src)["vertex"]
    n = len(v["x"])
    xyz = np.stack([v["x"], v["y"], v["z"]], 1).astype(np.float32)
    scale = np.exp(np.stack([v["scale_0"], v["scale_1"], v["scale_2"]], 1)).astype(np.float32)
    opacity = 1.0 / (1.0 + np.exp(-np.asarray(v["opacity"], np.float32)))
    rgb = 0.5 + SH_C0 * np.stack([v["f_dc_0"], v["f_dc_1"], v["f_dc_2"]], 1)
    rot = np.stack([v["rot_0"], v["rot_1"], v["rot_2"], v["rot_3"]], 1).astype(np.float32)
    rot /= np.maximum(np.linalg.norm(rot, axis=1, keepdims=True), 1e-9)

    keep = opacity > min_opacity
    # biggest, most opaque splats first: a streaming viewer can show the scene before it finishes
    score = scale.prod(1) * opacity
    order = np.argsort(-score)
    order = order[keep[order]]

    buf = np.zeros((len(order), 32), np.uint8)
    buf[:, 0:12] = xyz[order].view(np.uint8).reshape(-1, 12)
    buf[:, 12:24] = scale[order].view(np.uint8).reshape(-1, 12)
    col = np.concatenate([np.clip(rgb[order], 0, 1) * 255, (opacity[order] * 255)[:, None]], 1)
    buf[:, 24:28] = np.clip(col, 0, 255).astype(np.uint8)
    buf[:, 28:32] = np.clip(rot[order] * 128 + 128, 0, 255).astype(np.uint8)
    buf.tofile(dst)
    print(f"{os.path.basename(src)} {os.path.getsize(src)/1e6:.1f} MB ({n} splats)"
          f" -> {os.path.basename(dst)} {os.path.getsize(dst)/1e6:.1f} MB ({len(order)} splats)", flush=True)
    return dst


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None,
            float(sys.argv[3]) if len(sys.argv) > 3 else 0.0)
