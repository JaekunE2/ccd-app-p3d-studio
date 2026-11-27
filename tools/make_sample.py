"""Write a small synthetic scene into the data folder so the viewer and the editor can be tried without a capture.

  <data>/work/out/colored_mean.las   a coloured room (floor, walls, table, shelves), shown by the viewer
  <data>/samples/scan_a.ply          the same room seen by a first walk (left half)
  <data>/samples/scan_b.ply          a second walk (right half), moved 0.4 m and turned 8 deg: align, crop, save
Both PLYs are registered in the editor's file list. Synthetic only; nothing is read from anywhere else.
"""
from __future__ import annotations
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import paths  # noqa: E402

rng = np.random.default_rng(7)


def plane(n, origin, u, v, color, jitter=0.004):
    a, b = rng.random((n, 1)), rng.random((n, 1))
    p = np.asarray(origin) + a * np.asarray(u) + b * np.asarray(v)
    p += rng.normal(0, jitter, p.shape)
    c = np.clip(np.asarray(color, float) + rng.normal(0, 10, (n, 3)), 0, 255)
    return p, c


def box(n, lo, hi, color):
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    d = hi - lo
    parts = [plane(n // 6, lo, [d[0], 0, 0], [0, d[1], 0], color), plane(n // 6, [lo[0], lo[1], hi[2]], [d[0], 0, 0], [0, d[1], 0], color),
             plane(n // 6, lo, [d[0], 0, 0], [0, 0, d[2]], color), plane(n // 6, [lo[0], hi[1], lo[2]], [d[0], 0, 0], [0, 0, d[2]], color),
             plane(n // 6, lo, [0, d[1], 0], [0, 0, d[2]], color), plane(n // 6, [hi[0], lo[1], lo[2]], [0, d[1], 0], [0, 0, d[2]], color)]
    return np.concatenate([p for p, _ in parts]), np.concatenate([c for _, c in parts])


def room():
    parts = [
        plane(120000, [0, 0, 0], [8, 0, 0], [0, 5, 0], [150, 140, 128]),          # floor
        plane(50000, [0, 0, 0], [8, 0, 0], [0, 0, 2.8], [210, 205, 195]),          # back wall
        plane(35000, [0, 0, 0], [0, 5, 0], [0, 0, 2.8], [196, 206, 214]),          # left wall
        plane(35000, [8, 0, 0], [0, 5, 0], [0, 0, 2.8], [214, 200, 186]),          # right wall
        box(30000, [2.5, 1.8, 0.0], [4.3, 2.8, 0.75], [120, 82, 50]),             # table
        box(24000, [0.2, 0.2, 0.0], [0.7, 1.6, 2.0], [60, 90, 140]),              # shelf
        box(24000, [6.6, 0.3, 0.0], [7.6, 1.0, 1.2], [70, 130, 80]),              # cabinet
        box(9000, [5.0, 3.6, 0.0], [5.5, 4.1, 0.9], [200, 120, 40]),              # crate
    ]
    return np.concatenate([p for p, _ in parts]), np.concatenate([c for _, c in parts]).astype(np.uint8)


def write_ply(f, xyz, rgb):
    from plyfile import PlyData, PlyElement
    v = np.empty(len(xyz), dtype=[("x", "f4"), ("y", "f4"), ("z", "f4"), ("red", "u1"), ("green", "u1"), ("blue", "u1")])
    v["x"], v["y"], v["z"] = xyz.T
    v["red"], v["green"], v["blue"] = rgb.T
    PlyData([PlyElement.describe(v, "vertex")], text=False).write(str(f))


def write_las(f, xyz, rgb):
    import laspy
    h = laspy.LasHeader(point_format=3, version="1.2")
    h.offsets, h.scales = xyz.min(0), np.array([0.001, 0.001, 0.001])
    las = laspy.LasData(h)
    las.x, las.y, las.z = xyz.T
    las.red, las.green, las.blue = (rgb.astype(np.uint16) * 257).T
    las.write(str(f))


def main():
    xyz, rgb = room()
    out = paths.WORK / "out"
    out.mkdir(parents=True, exist_ok=True)
    write_las(out / "colored_mean.las", xyz, rgb)
    sd = paths.DATA / "samples"
    sd.mkdir(parents=True, exist_ok=True)
    a = xyz[:, 0] < 5.0
    b = xyz[:, 0] > 3.0
    write_ply(sd / "scan_a.ply", xyz[a], rgb[a])
    yaw = np.radians(8)
    R = np.array([[np.cos(yaw), -np.sin(yaw), 0], [np.sin(yaw), np.cos(yaw), 0], [0, 0, 1]])
    write_ply(sd / "scan_b.ply", xyz[b] @ R.T + [0.4, -0.25, 0], rgb[b])
    files = paths.EDITS / "_files.json"
    reg = json.loads(files.read_text(encoding="utf-8")) if files.exists() else {}
    reg = {k: v for k, v in reg.items() if os.path.exists(k)}   # entries whose file moved away (e.g. an old app folder)
    for name in ("scan_a", "scan_b"):
        src = paths.fwd(sd / f"{name}.ply")
        reg.setdefault(src, {"name": f"sample {name}", "added": time.strftime("%Y-%m-%d %H:%M")})
    files.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[sample] {len(xyz):,} points -> {paths.fwd(out / 'colored_mean.las')}")
    print(f"[sample] editor layers: {paths.fwd(sd / 'scan_a.ply')}, {paths.fwd(sd / 'scan_b.ply')}")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    main()
