"""Pipeline step registry for the P3D Studio web UI.

Each step is a subprocess we already use from the CLI, so the UI stays a thin driver:
the same scripts run whether they are launched from here or from a terminal.
"""
from __future__ import annotations
import os, sys, json
from dataclasses import dataclass, field, asdict
from pathlib import Path

from paths import PIPELINE as ROOT, STATE, WORK as _WORK, fwd   # all locations: paths.py
BASE_PY = sys.executable                                # Anaconda base (numpy/cv2/laspy/open3d)


def cfg() -> dict:
    """active project (config.json is written by /api/select_project)"""
    p = STATE / "config.json"
    d = {"raw": "", "prj": "", "out": "out", "dataset": "ns_data2", "work": fwd(_WORK)}
    if p.exists():
        try:
            d.update(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    return d


def workroot() -> Path:
    return _WORK   # the install setting, not a saved value


def outdir() -> Path:
    d = workroot() / cfg().get("out", "out")
    d.mkdir(parents=True, exist_ok=True)
    return d


OUT = outdir()                                          # kept for imports; resolved per request below


@dataclass
class Param:
    name: str
    label: str
    type: str = "text"            # text | number | select | bool
    default: object = ""
    options: list = field(default_factory=list)
    help: str = ""


@dataclass
class Step:
    key: str
    title: str
    desc: str
    cmd: list                      # argv template; {param} placeholders substituted
    params: list = field(default_factory=list)
    outputs: list = field(default_factory=list)   # files that prove the step ran
    gpu: bool = False

    def resolved(self, values: dict) -> list:
        out = []
        for a in self.cmd:
            for p in self.params:
                a = a.replace("{" + p.name + "}", str(values.get(p.name, p.default)))
            out.append(a)
        return out


STEPS = [
    Step(
        key="slamgo",
        title="0. SLAM 처리 (미처리 촬영본)",
        desc="SLAM GO POST의 CLI(SlamCore_P3D, 3dgs_pre)를 직접 호출해 포즈·점군·어안 프레임을 만듭니다. "
             "이미 처리된 프로젝트에는 필요 없습니다.",
        cmd=[BASE_PY, "slamgo_run.py", "{raw}", "--stage", "{stage}",
             "--time-offset", "{time_offset}", "--range-max", "{range_max}"],
        params=[
            Param("raw", "원본 폴더", "text", ""),
            Param("stage", "단계", "select", "all", options=["all", "slam", "frames"],
                  help="slam=포즈·점군(약 2분), frames=어안 프레임·마스크(약 15분)"),
            Param("time_offset", "시작 건너뛰기(s)", "number", 1),
            Param("range_max", "최대 거리(m)", "number", 100),
        ],
        outputs=[],
    ),
    Step(
        key="calib",
        title="1. 자체 캘리브레이션",
        desc="어안 상대회전과 SLAM 회전을 맞춰 렌즈↔body 회전·시간오프셋(hand-eye)과 X5 내부파라미터를 추정합니다.",
        cmd=[BASE_PY, "calibrate.py", "--step", "{step}"],
        params=[Param("step", "프레임 간격", "number", 12, help="작을수록 정밀하고 느림")],
        outputs=["{out}/handeye_calib.json", "{out}/intrinsics_refined.json"],
    ),
    Step(
        key="colorize",
        title="2. 컬러매핑",
        desc="파노라마 어안 프레임을 z-buffer 가림 판정과 운용자 마스크를 거쳐 LiDAR 점군에 투영합니다.",
        cmd=[BASE_PY, "colorize.py", "{step}"],
        params=[Param("step", "프레임 간격", "number", 5, help="작을수록 정밀하고 느림")],
        outputs=["{out}/colored_mean.las", "{out}/colors_mean.npy"],
    ),
    Step(
        key="export",
        title="3. 3DGS 데이터셋 생성",
        desc="어안 → 핀홀 가상뷰 3장, 노출 보정, LiDAR 깊이맵, 컬러 점군 초기값을 내보냅니다.",
        cmd=[BASE_PY, "export_ns2.py", "{dataset}", "{step}"],
        params=[Param("step", "프레임 간격", "number", 4),
                Param("dataset", "출력 폴더", "text", "ns_data2")],
        outputs=["{data}/transforms.json"],
    ),
    Step(
        key="train",
        title="4. 3DGS 학습",
        desc="SLAM 포즈·LiDAR 초기값이 이미 있으므로 SfM 없이 바로 학습합니다. fast 프리셋은 포즈 최적화를 끄고 densify를 줄여 크게 단축합니다.",
        cmd=["cmd", "/c", str(ROOT / "run_train.bat"), "{method}", "{iters}", "{data}", "{preset}"],
        params=[
            Param("method", "학습 방법", "select", "dn-splatter",
                  options=["splatfacto", "dn-splatter", "cad-splatter"],
                  help="dn-splatter=LiDAR 깊이, cad-splatter=CAD 깊이·노멀 prior"),
            Param("iters", "반복 수", "number", 7000),
            Param("preset", "프리셋", "select", "fast", options=["fast", "quality"],
                  help="fast=SLAM 포즈를 신뢰(포즈 최적화 off, SH2, 짧은 densify) → 3~4배 빠름"),
            Param("data", "데이터셋", "select", "ns_data2", options=["ns_data2", "ns_data"]),
        ],
        outputs=["runs"],
        gpu=True,
    ),
    Step(
        key="mesh",
        title="5. 메시 생성 (후처리 포함)",
        desc="점군 노이즈가 표면 요철로 남지 않도록 디노이즈 → 복원 → 스무딩 → 정리 순서로 처리합니다.",
        cmd=[BASE_PY, "mesh_build2.py", "--method", "{method}", "--depth", "{depth}",
             "--point-weight", "{point_weight}", "--samples-per-node", "{spn}",
             "--voxel-tsdf", "{voxel_tsdf}", "--tsdf-step", "{tsdf_step}",
             "--smooth", "{smooth}", "--smooth-iters", "{smooth_iters}",
             "--min-component", "{min_component}", "--target-tris", "{target_tris}", "--out", "{mesh_out}"],
        params=[
            Param("method", "복원 방법", "select", "tsdf", options=["tsdf", "screened", "poisson", "bpa", "alpha"],
                  help="tsdf=깊이맵 융합(실내에서 가장 깨끗, 색도 사진에서), screened=스크리닝 포아송"),
            Param("mesh_out", "출력 파일", "text", "out/mesh.ply"),
            Param("voxel_tsdf", "TSDF 복셀(m)", "number", 0.025, help="작을수록 디테일↑ 메모리↑"),
            Param("tsdf_step", "TSDF 뷰 간격", "number", 2),
            Param("depth", "옥트리 depth", "number", 10, help="클수록 디테일↑ 노이즈↑"),
            Param("point_weight", "점 밀착도", "number", 4.0, help="낮출수록 매끈(기본 4, 매끈하게 1~2)"),
            Param("spn", "노드당 샘플", "number", 5.0, help="높을수록 노이즈에 둔감"),
            Param("smooth", "스무딩", "select", "taubin", options=["taubin", "hc", "laplacian", "none"],
                  help="taubin=수축 없는 스무딩, hc=볼륨 보존형"),
            Param("smooth_iters", "스무딩 반복", "number", 12),
            Param("min_component", "작은 조각 제거(삼각형 수)", "number", 2000),
            Param("target_tris", "목표 삼각형 수", "number", 600000),
        ],
        outputs=["{out}/mesh.ply"],
    ),
    Step(
        key="texture",
        title="6. 텍스처 베이크",
        desc="정점 색 대신 UV 아틀라스에 텍스처를 굽습니다. 360 영상 직접 투영 또는 학습된 3DGS 색상 중 선택.",
        cmd=[BASE_PY, "texture_bake.py", "--mesh", "{mesh}", "--source", "{source}",
             "--atlas", "{atlas}", "--ray-size", "{ray_size}", "--frame-step", "{frame_step}",
             "--out", "{tex_out}"],
        params=[
            Param("mesh", "입력 메시", "text", "out/mesh_tsdf.ply"),
            Param("tex_out", "출력 접두어", "text", "out/mesh_textured"),
            Param("source", "색 소스", "select", "fisheye", options=["fisheye", "gs"],
                  help="fisheye=360 영상 직접 투영(선명), gs=3DGS 색(구멍 적고 부드러움)"),
            Param("atlas", "아틀라스 해상도", "select", "2048", options=["1024", "2048", "4096"]),
            Param("ray_size", "프레임당 레이 그리드", "number", 768),
            Param("frame_step", "프레임 간격", "number", 12),
        ],
        outputs=["{out}/mesh_textured.glb"],
    ),
    Step(
        key="splat_export",
        title="7. 3DGS 내보내기",
        desc="학습된 최신 런을 splat .ply로 내보내 웹 뷰어에서 볼 수 있게 합니다.",
        cmd=["cmd", "/c", str(ROOT / "export_splat.bat"), "{method}"],
        params=[Param("method", "실험 이름", "select", "auto",
                      options=["auto", "p3d_dn-splatter", "p3d_splatfacto", "p3d_cad-splatter", "p3d_lidarinit"],
                      help="auto = 가장 최근 학습 런")],
        outputs=[],
        gpu=True,
    ),
    Step(
        key="eval",
        title="8. 평가 · 비교",
        desc="홀드아웃 프레임에서 마스크 적용 PSNR/SSIM을 계산하고 v1/v2 렌더를 비교합니다.",
        cmd=[BASE_PY, "compare_runs.py"],
        outputs=["{out}/compare_metrics.json"],
    ),
]


def _resolve(o: str) -> Path:
    c = cfg()
    base = workroot() if o.startswith(("{out}", "{data}")) else ROOT
    return base / o.replace("{out}", c.get("out", "out")).replace("{data}", c.get("dataset", "ns_data2"))


def step_status(s: Step) -> dict:
    paths = [_resolve(o) for o in s.outputs]
    done = all(p.exists() for p in paths) if paths else False
    mtime = max([p.stat().st_mtime for p in paths if p.exists()], default=None)
    return dict(done=done, mtime=mtime)


def serialize():
    out = []
    for s in STEPS:
        d = asdict(s)
        d.pop("cmd")
        d.update(step_status(s))
        out.append(d)
    return out
