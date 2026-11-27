"""Shared loaders for the Pocket3D + Insta360 X5 PoC (SLAM GO POST outputs)."""
import numpy as np
import cv2
from scipy.spatial.transform import Rotation as R, Slerp

# ---- active project (switchable from the UI; config.json is written by the server) ----
import os as _os0, json as _json0, glob as _glob0

_HERE = _os0.path.dirname(_os0.path.abspath(__file__))
# raw captures stay on the capture drive; everything we produce lives on the work drive
from paths import WORK as _W, STATE as _STATE, fwd as _fwd
WORK = _fwd(_W)
_DEFAULT = {"raw": "", "prj": "",
            "out": "out", "dataset": "ns_data2", "work": WORK}


def project_config():
    """config.json is owned by the UI; env vars override it so CLI runs are not disturbed
    when someone switches projects in the browser (P3D_RAW / P3D_PRJ / P3D_OUT / P3D_DATASET)."""
    p = str(_STATE / "config.json")
    cfg = dict(_DEFAULT)
    if _os0.path.exists(p):
        try:
            cfg.update(_json0.load(open(p, encoding="utf-8")))
        except Exception:
            pass
    for key, env in (("raw", "P3D_RAW"), ("prj", "P3D_PRJ"), ("out", "P3D_OUT"),
                     ("dataset", "P3D_DATASET"), ("work", "P3D_WORK")):
        v = _os0.environ.get(env)
        if v:
            cfg[key] = v
    return cfg


def _find_las(prj):
    if not prj:
        return ""   # no project selected: never glob from a drive root
    c = sorted(_glob0.glob(prj + "/temp/optimised_*.las"), key=_os0.path.getmtime, reverse=True)
    if not c:
        c = sorted(_glob0.glob(prj + "/**/*.las", recursive=True), key=_os0.path.getmtime, reverse=True)
    return c[0].replace("\\", "/") if c else ""


_CFG = project_config()
WORK = _CFG.get("work", WORK)
RAW = _CFG["raw"]
PRJ = _CFG["prj"]
OUT = _CFG.get("out", "out")          # per-project output dir (scripts write here)
IMG_DIR = PRJ + "/3DGS/3DGS/images"   # images/{0,1}/pano_%06d.jpg, 3840x3840 fisheye
MASK_DIR = PRJ + "/3DGS/3DGS/mask"    # white = keep, black = operator/device
LAS = _CFG.get("las") or _find_las(PRJ)
_os0.makedirs(_os0.path.join(WORK, OUT), exist_ok=True)


def out(*parts):
    """path inside the active project's output dir (on the work drive)"""
    return _os0.path.join(WORK, OUT, *parts).replace("\\", "/")


def data(*parts):
    """path inside the active project's dataset dir (on the work drive)"""
    return _os0.path.join(WORK, _CFG.get("dataset", "ns_data2"), *parts).replace("\\", "/")

# T_body_cam (camera pose in SLAM body frame), from pano_insta_calib.yaml
T_BC = {
    0: np.array([0.999633, 0.016703, 0.021316, -0.046928, -0.021449, 0.007824, 0.999740, 0.017290,
                 0.016531, -0.999828, 0.008179, 0.130487, 0, 0, 0, 1.0]).reshape(4, 4),
    1: np.array([-0.999641, 0.014615, -0.022387, -0.066914, 0.022496, 0.007347, -0.999719, -0.016360,
                 -0.014444, -0.999864, -0.007673, 0.135084, 0, 0, 0, 1.0]).reshape(4, 4),
}
# camera_instrinsic_parameters: [w, h, model, cx, cy, fx, fy, k1..k4] (calibrated at 2880 px, X4)
INTR = {
    0: [2880, 2880, 2.0, 1432.877967, 1446.397588, 782.098302, 781.811635, 0.048641, 0.014062, -0.010507, 0.000854],
    1: [2880, 2880, 2.0, 1437.147750, 1450.228615, 782.695804, 782.461719, 0.047473, 0.015257, -0.010914, 0.000891],
}


def fisheye_K_D(cam, size=3840):
    w, h, _, cx, cy, fx, fy, *d = INTR[cam]
    s = size / w
    K = np.array([[fx * s, 0, cx * s], [0, fy * s, cy * s], [0, 0, 1.0]])
    return K, np.array(d, float)


def frame_times():
    """LiDAR-clock time of each 30 fps video frame (index = images/*/pano_%06d)."""
    E = np.loadtxt(RAW + "/PANO_CAM/ExposureData.txt")
    # camerapos.csv: time_new = time_org*1e-6 + const (const includes gyro time-match shift)
    c = np.loadtxt(RAW + "/PANO_CAM/camerapos.csv", delimiter=",", comments="#")
    off = np.median(c[:, 1] - c[:, 2] * 1e-6)
    return E * 1e-6 + off


class Trajectory:
    """SLAM poses. Prefers odometer/HF_odometry.txt; falls back to temp/IMUPOS.bin, which the
    SLAM core always writes (cols 1..3 = ZYX Euler in rad, cols 7..9 = position; verified against
    HF_odometry on SN_00009 to 0.000 deg / 0.3 mm)."""

    def __init__(self, path=None):
        path = path or self._find()
        if str(path).lower().endswith(".bin"):
            M = np.fromfile(path, dtype="<f8").reshape(-1, 22)
            self.t = M[:, 0]
            self.p = M[:, 7:10]
            self.rot = R.from_euler("ZYX", M[:, 1:4])
        else:
            H = np.loadtxt(path)          # idx t x y z roll pitch yaw(deg) qw qx qy qz
            self.t = H[:, 1]
            self.p = H[:, 2:5]
            self.rot = R.from_quat(H[:, [9, 10, 11, 8]])
        self.source = str(path)
        self.slerp = Slerp(self.t, self.rot)

    @staticmethod
    def _find():
        for cand in (PRJ + "/odometer/HF_odometry.txt", PRJ + "/temp/temp/HF_odometry.txt",
                     PRJ + "/temp/IMUPOS.bin"):
            if _os0.path.exists(cand):
                return cand
        raise FileNotFoundError("no trajectory (HF_odometry.txt / IMUPOS.bin) under " + PRJ)

    def valid(self, t):
        return (t >= self.t[0]) & (t <= self.t[-1])

    def T_wb(self, t):
        T = np.eye(4)
        T[:3, :3] = self.slerp([t])[0].as_matrix()
        T[:3, 3] = [np.interp(t, self.t, self.p[:, k]) for k in range(3)]
        return T

    def T_wc(self, t, cam):
        return self.T_wb(t) @ T_BC[cam]


def load_las(path=LAS):
    import laspy
    las = laspy.read(path)
    xyz = np.stack([las.x, las.y, las.z], 1).astype(np.float64)
    return xyz, np.asarray(las.intensity), np.asarray(las.gps_time)


def project_fisheye(Xw, T_wc, cam, size=3840, max_theta=np.radians(100)):
    """World points -> pixel coords with OpenCV fisheye (equidistant + k1..k4). Returns uv, depth, valid."""
    Tcw = np.linalg.inv(T_wc)
    Xc = Xw @ Tcw[:3, :3].T + Tcw[:3, 3]
    r = np.linalg.norm(Xc, axis=1)
    theta = np.arccos(np.clip(Xc[:, 2] / np.maximum(r, 1e-9), -1, 1))
    ok = (theta < max_theta) & (r > 0.2)
    K, D = fisheye_K_D(cam, size)
    rho = np.linalg.norm(Xc[:, :2], axis=1) + 1e-12
    th2 = theta ** 2
    thd = theta * (1 + D[0] * th2 + D[1] * th2 ** 2 + D[2] * th2 ** 3 + D[3] * th2 ** 4)
    u = K[0, 0] * thd * Xc[:, 0] / rho + K[0, 2]
    v = K[1, 1] * thd * Xc[:, 1] / rho + K[1, 2]
    ok &= (u >= 0) & (u < size) & (v >= 0) & (v < size)
    return np.stack([u, v], 1), r, ok


def read_img(cam, i, scale=1.0):
    im = cv2.imread(f"{IMG_DIR}/{cam}/pano_{i:06d}.jpg")
    if im is None:            # ExposureData can list a few more frames than 3dgs_pre extracted
        return None
    if scale != 1.0:
        im = cv2.resize(im, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return im


_STATIC_MASK = {}


def _static_mask(cam):
    """프레임별 마스크가 없을 때 쓸 렌즈별 정적 마스크(make_static_mask.py 가 만든다).

    SN_00007 은 마스크가 lens0 38% / lens1 11% 만 있어서, 없는 프레임에서는 촬영자의 몸이
    정적 장면처럼 학습됐다. lens1 은 촬영자가 늘 같은 방향에 있어 정적 마스크가 유효하다
    (화소 7.2% 가 프레임의 90% 이상에서 가려짐). lens0 은 움직이는 가림이라 만들지 않는다.
    """
    if cam not in _STATIC_MASK:
        p = out(f"static_mask/lens{cam}.png")
        m = cv2.imread(p, cv2.IMREAD_GRAYSCALE) if _os0.path.exists(p) else None
        _STATIC_MASK[cam] = m
    return _STATIC_MASK[cam]


def read_mask(cam, i, scale=1.0, size=3840):
    """operator/device mask; 프레임별 파일이 없으면 정적 마스크를, 그것도 없으면 '가릴 것 없음'

    P3D_STATIC_MASK_ONLY=1: 벤더 프레임별 마스크(사람 전부를 가림)를 쓰지 않고 정적 마스크(촬영자·장비)만.
    사람을 찍은 촬영본에서 피사체를 지우지 않기 위함."""
    if _os0.environ.get("P3D_STATIC_MASK_ONLY"):
        m = None
    else:
        m = cv2.imread(f"{MASK_DIR}/{cam}/pano_{i:06d}.jpg", cv2.IMREAD_GRAYSCALE)
    if m is None:
        m = _static_mask(cam)
    if m is None:
        n = int(size * scale)
        return np.ones((n, n), bool)
    if scale != 1.0:
        m = cv2.resize(m, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    return m > 127


# ---- refined calibration (handeye.py): image folder -> lens, rotation, time offset ----
import json as _json, os as _os
_HE = out("handeye_calib.json")


def refined():
    """Returns {imgdir: dict(cam, T_bc (4x4), dt)}; translation kept from the calib yaml."""
    he = _json.load(open(_HE))
    out = {}
    for k, v in he.items():
        T = T_BC[v["cam"]].copy()
        T[:3, :3] = np.array(v["R_bc"])
        out[int(k)] = dict(cam=v["cam"], T_bc=T, dt=v["dt"])
    return out


def T_wc_img(tr, t, calib):
    """Camera-to-world pose for an image folder at LiDAR time t (before dt)."""
    return tr.T_wb(t + calib["dt"]) @ calib["T_bc"]
