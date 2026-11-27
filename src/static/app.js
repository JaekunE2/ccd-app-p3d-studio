import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import * as GS3D from '@mkkellogg/gaussian-splats-3d';

const $ = s => document.querySelector(s);
const wrap = $('#canvasWrap'), logEl = $('#log');

// ---------- three.js scene ----------
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
wrap.appendChild(renderer.domElement);
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x090c10);
const camera = new THREE.PerspectiveCamera(55, 1, 0.05, 500);
camera.position.set(4, -6, 3); camera.up.set(0, 0, 1);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.12;
controls.zoomToCursor = true;      // 휠 줌은 커서가 가리키는 지점을 향해
controls.zoomSpeed = 0.7;
controls.panSpeed = 0.8;
controls.screenSpacePanning = true;
controls.minDistance = 0.15;
controls.maxDistance = 120;
controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
// 터치: 한 손가락 회전, 두 손가락 이동(확대는 아래 핀치 핸들러가 따로 처리한다)
controls.touches = { ONE: THREE.TOUCH.ROTATE, TWO: THREE.TOUCH.DOLLY_PAN };
// 폰은 점군을 다 받으면 버겁다: 좁은 화면이면 밀도를 낮춰 시작한다
if (innerWidth <= 820) { const d = document.querySelector('#density'); if (d) d.value = '900000'; }

// ---------- stepped zoom: 휠 한 칸 = 한 단계, 단계 사이는 부드럽게 보간 ----------
controls.enableZoom = false;              // OrbitControls 기본 줌 대신 직접 처리
const ZOOM = { steps: 28, min: 0.18, max: 90, level: 14, anim: null };
const stepDist = lv => ZOOM.min * Math.pow(ZOOM.max / ZOOM.min, lv / (ZOOM.steps - 1));
const levelOf = d => THREE.MathUtils.clamp(
  Math.round((ZOOM.steps - 1) * Math.log(d / ZOOM.min) / Math.log(ZOOM.max / ZOOM.min)), 0, ZOOM.steps - 1);

const _plane = new THREE.Plane();
const _ray = new THREE.Raycaster();
function focusPoint(ev) {
  // cursor ray x plane through the current target, perpendicular to the view: always defined,
  // so zoom never jumps when the cursor is over empty space
  const r = renderer.domElement.getBoundingClientRect();
  const ndc = new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  _ray.setFromCamera(ndc, camera);
  const n = new THREE.Vector3(); camera.getWorldDirection(n);
  _plane.setFromNormalAndCoplanarPoint(n, controls.target);
  const p = new THREE.Vector3();
  return _ray.ray.intersectPlane(_plane, p) ? p : controls.target.clone();
}

function stepZoom(dir, ev) {
  if (!dir) return;
  const cur = camera.position.distanceTo(controls.target);
  ZOOM.level = THREE.MathUtils.clamp(levelOf(cur) - dir, 0, ZOOM.steps - 1);
  const ratio = stepDist(ZOOM.level) / Math.max(cur, 1e-6);
  const focus = focusPoint(ev);
  // scale the camera->focus offset; the target follows only a little so the view does not swing
  const toEye = focus.clone().add(camera.position.clone().sub(focus).multiplyScalar(ratio));
  const toT = controls.target.clone().lerp(focus, 0.12 * (1 - ratio > 0 ? 1 : 1));
  ZOOM.anim = { from: camera.position.clone(), fromT: controls.target.clone(), toEye, toT,
                t0: performance.now(), dur: 130 };
  updateZoomTag();
}

renderer.domElement.addEventListener('wheel', ev => {
  ev.preventDefault();
  stepZoom(Math.sign(ev.deltaY) || 0, ev);
}, { passive: false });

// 핀치 줌: 손가락 간 거리가 한 단계분(≈15%) 변할 때마다 휠 한 칸과 같게 움직인다
const PINCH = { d0: 0, cx: 0, cy: 0, on: false };
const touchDist = t => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);

renderer.domElement.addEventListener('touchstart', ev => {
  if (ev.touches.length !== 2) { PINCH.on = false; return; }
  const t = [ev.touches[0], ev.touches[1]];
  PINCH.on = true; PINCH.d0 = touchDist(t);
  PINCH.cx = (t[0].clientX + t[1].clientX) / 2;
  PINCH.cy = (t[0].clientY + t[1].clientY) / 2;
}, { passive: true });

renderer.domElement.addEventListener('touchmove', ev => {
  if (!PINCH.on || ev.touches.length !== 2) return;
  const t = [ev.touches[0], ev.touches[1]];
  const d = touchDist(t), r = d / Math.max(PINCH.d0, 1);
  if (r > 0.86 && r < 1.16) return;                 // 한 단계 미만은 무시(손떨림)
  PINCH.cx = (t[0].clientX + t[1].clientX) / 2;
  PINCH.cy = (t[0].clientY + t[1].clientY) / 2;
  PINCH.d0 = d;
  stepZoom(r > 1 ? -1 : 1, { clientX: PINCH.cx, clientY: PINCH.cy });
}, { passive: true });

renderer.domElement.addEventListener('touchend', () => { PINCH.on = false; }, { passive: true });

function tickZoom() {
  const a = ZOOM.anim;
  if (!a) return;
  const k = Math.min(1, (performance.now() - a.t0) / a.dur);
  const e = 1 - Math.pow(1 - k, 3);                 // easeOutCubic: 즉각 반응 후 부드럽게 정지
  camera.position.lerpVectors(a.from, a.toEye, e);
  controls.target.lerpVectors(a.fromT, a.toT, e);
  if (k >= 1) { ZOOM.anim = null; updateZoomTag(); }
}
function updateZoomTag() {
  const el = document.querySelector('#zoomTag');
  if (el) el.textContent = `zoom ${ZOOM.level + 1}/${ZOOM.steps} · ${camera.position.distanceTo(controls.target).toFixed(2)} m`;
}

// ---------- WASD fly: 바라보는 방향 기준 3차원 이동 ----------
const KEYS = new Set();
const FLY = { speed: 1.8, last: performance.now() };   // m/s, Shift로 가속
const typing = e => /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName);
addEventListener('keydown', e => { if (!typing(e)) KEYS.add(e.code); });
addEventListener('keyup', e => KEYS.delete(e.code));
addEventListener('blur', () => KEYS.clear());

function tickFly() {
  const now = performance.now(), dt = Math.min(0.05, (now - FLY.last) / 1000);
  FLY.last = now;
  const fwd = new THREE.Vector3(), right = new THREE.Vector3();
  camera.getWorldDirection(fwd);
  right.crossVectors(fwd, camera.up).normalize();
  const up = camera.up.clone().normalize();
  const move = new THREE.Vector3();
  if (KEYS.has('KeyW')) move.add(fwd);
  if (KEYS.has('KeyS')) move.sub(fwd);
  if (KEYS.has('KeyD')) move.add(right);
  if (KEYS.has('KeyA')) move.sub(right);
  if (KEYS.has('KeyE') || KEYS.has('Space')) move.add(up);
  if (KEYS.has('KeyQ')) move.sub(up);
  if (move.lengthSq() === 0) return;
  const mult = (KEYS.has('ShiftLeft') || KEYS.has('ShiftRight')) ? 3.5 : 1;
  move.normalize().multiplyScalar(FLY.speed * mult * dt);
  camera.position.add(move);
  controls.target.add(move);            // 시선 방향 유지한 채 평행 이동
  ZOOM.anim = null;
  updateZoomTag();
}
// ---------- 1인칭 회전: 카메라 자신을 축으로 시선을 돌린다 ----------
// OrbitControls는 target을 중심으로 카메라를 돌리므로(제3자 시점) 실내를 걸어다니는 느낌이 안 난다.
// 컨트롤을 갈아끼우는 대신 target만 카메라 주위로 옮긴다: OrbitControls는 매 프레임 offset을
// 현재 카메라/타깃에서 다시 계산하므로 카메라 위치는 그대로 있고 시선만 바뀐다.
const LOOK = { on: false, sens: 0.0026, drag: false, px: 0, py: 0, id: null };
const dom = renderer.domElement;
const _upZ = new THREE.Vector3(0, 0, 1);

function lookBy(yaw, pitch) {
  const dir = controls.target.clone().sub(camera.position);
  const r = dir.length() || 1;
  dir.normalize();
  const right = new THREE.Vector3().crossVectors(dir, _upZ).normalize();
  // 위/아래 극점에서 뒤집히지 않도록 남은 여유만큼만 회전
  const ang = Math.acos(THREE.MathUtils.clamp(dir.dot(_upZ), -1, 1));
  pitch = THREE.MathUtils.clamp(pitch, -(Math.PI - 0.05 - ang), ang - 0.05);
  dir.applyAxisAngle(right, pitch).applyAxisAngle(_upZ, yaw).normalize();
  controls.target.copy(camera.position).addScaledVector(dir, r);
  ZOOM.anim = null;
}

function setLook(on) {
  LOOK.on = on;
  controls.enableRotate = !on;          // 두 방식이 동시에 회전하지 않도록
  // 궤도 회전의 damping 잔여가 1인칭으로 넘어오면 카메라가 계속 흘러간다. 1인칭은 즉시 반응이 맞다.
  controls.enableDamping = !on;
  controls.update();
  const box = $('#fpsmode');
  if (box) box.checked = on;
  dom.style.cursor = on ? 'crosshair' : '';
}

dom.addEventListener('pointerdown', e => {
  if (!LOOK.on || e.button !== 0) return;
  LOOK.drag = true; LOOK.px = e.clientX; LOOK.py = e.clientY; LOOK.id = e.pointerId;
  try { dom.setPointerCapture(e.pointerId); } catch (_) {}
});
dom.addEventListener('pointermove', e => {
  if (!LOOK.drag) return;
  lookBy(-(e.clientX - LOOK.px) * LOOK.sens, -(e.clientY - LOOK.py) * LOOK.sens);
  LOOK.px = e.clientX; LOOK.py = e.clientY;
});
['pointerup', 'pointercancel', 'pointerleave'].forEach(t => dom.addEventListener(t, () => {
  if (!LOOK.drag) return;
  LOOK.drag = false;
  try { dom.releasePointerCapture(LOOK.id); } catch (_) {}
}));
addEventListener('keydown', e => {
  if ((e.key === 'v' || e.key === 'V') && !typing(e)) setLook(!LOOK.on);
});
window.lookBy = lookBy; window.setLook = setLook; window.LOOK = LOOK;   // headless 테스트용

scene.add(new THREE.AmbientLight(0xffffff, 1.6));
scene.add(new THREE.HemisphereLight(0xffffff, 0xbfc7d0, 1.2));
const dir = new THREE.DirectionalLight(0xffffff, 0.9); dir.position.set(3, -5, 6); scene.add(dir);
const dir2 = new THREE.DirectionalLight(0xffffff, 0.6); dir2.position.set(-4, 4, 2); scene.add(dir2);
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.NoToneMapping;
const grid = new THREE.GridHelper(24, 24, 0x2b3440, 0x1b2129);
grid.rotation.x = Math.PI / 2; grid.position.z = -1.4; scene.add(grid);
const layers = { points: new THREE.Group(), mesh: new THREE.Group(), tex: new THREE.Group(), splat: new THREE.Group() };
window.layers = layers;                 // headless tests inspect the scene graph
Object.values(layers).forEach(g => scene.add(g));

function resize() {
  const r = wrap.getBoundingClientRect();
  renderer.setSize(r.width, r.height, false);
  camera.aspect = r.width / Math.max(r.height, 1); camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(wrap); resize();
window.__renderer = renderer; window.__layers = layers; window.__camera = camera;  // 디버그 핸들
window.camera = camera; window.controls = controls;      // headless 테스트가 카메라를 검사한다
window.ZOOM = ZOOM;                                       // 줌 단계도 테스트에서 읽는다
(function loop() { tickZoom(); tickFly(); controls.update(); renderer.render(scene, camera); requestAnimationFrame(loop); })();

let lastBox = null;
function frame(box) {
  lastBox = box;
  const c = box.getCenter(new THREE.Vector3()), s = box.getSize(new THREE.Vector3());
  controls.target.copy(c);
  camera.position.copy(c).add(new THREE.Vector3(s.x * 0.55, -s.y * 0.85, Math.max(s.z, 2) * 1.3));
  camera.near = Math.max(0.02, s.length() / 4000); camera.far = s.length() * 20 + 50;
  camera.updateProjectionMatrix();
  controls.update();
  ZOOM.min = Math.max(0.05, s.length() / 400); ZOOM.max = s.length() * 4;
  ZOOM.anim = null; updateZoomTag();
}
$('#fit').onclick = () => lastBox && frame(lastBox);
addEventListener('keydown', e => { if ((e.key === 'f' || e.key === 'F') && !/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) $('#fit').click(); });
$('#density').onchange = () => { layers.points.clear(); loaded.points = 0; setView('points'); };
$('#flyspeed').oninput = e => { FLY.speed = parseFloat(e.target.value); };
$('#fpsmode').onchange = e => setLook(e.target.checked);
function applyShading() {
  const unlit = $('#unlit').checked;
  const b = parseFloat($('#expo').value);
  // 메시/텍스처 레이어만 손댄다. 스플랫(SplatMesh)도 THREE.Mesh라서 씬 전체를 훑으면
  // 가우시안 ShaderMaterial을 덮어써서 3DGS가 통째로 사라진다.
  [layers.mesh, layers.tex].forEach(root => root.traverse(o => {
    if (!o.isMesh || o.material.isShaderMaterial) return;
    const map = o.material.map || (o.userData.litMaterial && o.userData.litMaterial.map);
    const vc = o.material.vertexColors || (o.userData.litMaterial && o.userData.litMaterial.vertexColors);
    if (unlit) {
      if (!o.userData.unlit) o.userData.unlit = new THREE.MeshBasicMaterial({ map, vertexColors: vc, side: THREE.DoubleSide });
      o.material = o.userData.unlit;
    } else {
      if (!o.userData.lit) o.userData.lit = new THREE.MeshLambertMaterial({ map, vertexColors: vc, side: THREE.DoubleSide });
      o.material = o.userData.lit;
    }
    o.material.color.setScalar(b);          // 밝기 배율(텍스처/정점색에 곱해짐)
    o.material.needsUpdate = true;
  }));
}
$('#unlit').onchange = applyShading;
$('#expo').oninput = applyShading;

$('#psize').oninput = e => {
  const v = parseFloat(e.target.value) / 100;     // slider 0.2..4  ->  0.002..0.04 m
  [layers.points, layers.splat].forEach(root => root.traverse(o => {
    if (o.isPoints) { o.material.size = v; o.material.needsUpdate = true; }
  }));
};

// ---------- progress ----------
function setLoad(pct, label) {
  const bar = $('#loadbar');
  bar.style.display = 'block';
  bar.querySelector('.fill').style.width = `${Math.max(2, Math.min(100, pct))}%`;
  bar.querySelector('.txt').textContent = label;
}
function clearLoad() { $('#loadbar').style.display = 'none'; }

async function fetchWithProgress(url, label) {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  const total = +r.headers.get('content-length') || 0;
  if (!total || !r.body) { setLoad(50, `${label} 불러오는 중…`); const b = await r.arrayBuffer(); clearLoad(); return b; }
  const reader = r.body.getReader();
  const chunks = []; let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value); got += value.length;
    setLoad(100 * got / total, `${label} ${(got / 1e6).toFixed(1)} / ${(total / 1e6).toFixed(1)} MB`);
  }
  const buf = new Uint8Array(got); let off = 0;
  for (const c of chunks) { buf.set(c, off); off += c.length; }
  clearLoad();
  return buf.buffer;
}

const onLoaderProgress = label => (e) => {
  if (e && e.lengthComputable && e.total) setLoad(100 * e.loaded / e.total, `${label} ${(e.loaded / 1e6).toFixed(1)} / ${(e.total / 1e6).toFixed(1)} MB`);
  else if (e && e.loaded) setLoad(50, `${label} ${(e.loaded / 1e6).toFixed(1)} MB`);
};

// ---------- viewers ----------
let loaded = {};
async function showPoints() {
  if (!loaded.points) {
    const buf = await fetchWithProgress('/api/points?max_points=' + ($('#density').value || 0), '점군');
    const n = Math.floor(buf.byteLength / 15);
    const pos = new Float32Array(buf, 0, n * 3);
    const rgb = new Uint8Array(buf, n * 12, n * 3);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    g.setAttribute('color', new THREE.BufferAttribute(rgb, 3, true));
    const pts = new THREE.Points(g, new THREE.PointsMaterial({ size: parseFloat(document.querySelector('#psize').value)/100, vertexColors: true }));
    layers.points.add(pts);
    // the red scanner trajectory was dropped (2026-10-14): too often wrong; the orange camera path stays
    loaded.points = n;
    g.computeBoundingBox(); frame(g.boundingBox);
  }
  return `${(loaded.points / 1e6).toFixed(2)}M points (전체 대비 밀도 조절 가능)`;
}

async function showMesh() {
  const pick = pickAsset('mesh');
  if (!pick) return '메시 없음 — 5단계(메시 생성)를 실행하세요';
  if (loaded.mesh && loaded.meshUrl === pick.url) return loaded.meshMsg;
  layers.mesh.clear();
  const geo = await new PLYLoader().loadAsync(pick.url, onLoaderProgress('메시'));
  clearLoad();
  geo.computeVertexNormals();
  layers.mesh.add(new THREE.Mesh(geo, new THREE.MeshLambertMaterial({
    vertexColors: !!geo.attributes.color, side: THREE.DoubleSide })));
  loaded.mesh = geo.attributes.position.count;
  loaded.meshUrl = pick.url;
  applyShading();
  geo.computeBoundingBox(); frame(geo.boundingBox);
  loaded.meshMsg = `${pick.name}: ${(loaded.mesh / 1e3).toFixed(0)}K verts`;
  return loaded.meshMsg;
}

let splatViewer = null;
async function splatPointFallback() {
  if (loaded.splatPts) return loaded.splatPts;
  const buf = await fetchWithProgress('/api/splat?max_points=900000', '스플랫 점');
  const n = Math.floor(buf.byteLength / 15);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(buf, 0, n * 3), 3));
  g.setAttribute('color', new THREE.BufferAttribute(new Uint8Array(buf, n * 12, n * 3), 3, true));
  layers.splat.add(new THREE.Points(g, new THREE.PointsMaterial({
    size: parseFloat($('#psize').value) / 100, vertexColors: true })));
  g.computeBoundingBox(); frame(g.boundingBox);
  loaded.splatPts = n;
  return n;
}

async function showSplat() {
  if (loaded.splat) return loaded.splatMsg;
  setLoad(4, '3DGS 준비 중 (.splat 변환 확인)');
  const chosen = pickAsset('splat');
  const r0 = await fetch('/api/ensure_splat?name=' +
                         encodeURIComponent(chosen ? chosen.name.replace('splat_', '') : ''));
  if (!r0.ok) { clearLoad(); return (await r0.json()).detail || '3DGS 없음'; }
  const info = await r0.json();
  try {
    // DropInViewer = THREE.Group: 우리 씬/카메라/컨트롤을 그대로 쓰므로 줌·WASD가 동일하게 동작한다
    splatViewer = new GS3D.DropInViewer({
      sharedMemoryForWorkers: false,
      gpuAcceleratedSort: false,   // CPU(WASM) 정렬: 드라이버 호환성이 훨씬 넓다
      sphericalHarmonicsDegree: 0,
      dynamicScene: false,
    });
    await splatViewer.addSplatScenes([{
      path: info.url,
      splatAlphaRemovalThreshold: 5,
    }], false, (pct, msg) => setLoad(pct || 0, `3DGS ${msg || ''} ${Math.round(pct || 0)}%`));
    layers.splat.add(splatViewer);
    window.__splat = splatViewer;
    clearLoad();
    // frame on the splat centres so the first view is never empty
    const pts = await fetch('/api/splat?max_points=60000').then(r => r.arrayBuffer());
    const n = Math.floor(pts.byteLength / 15);
    const pos = new Float32Array(pts, 0, n * 3);
    const box = new THREE.Box3();
    for (let i = 0; i < n; i++) box.expandByPoint(new THREE.Vector3(pos[i * 3], pos[i * 3 + 1], pos[i * 3 + 2]));
    frame(box);
    loaded.splat = 1;
    loaded.splatMsg = `3DGS [${info.name}] ${(info.splats / 1e3).toFixed(0)}K 스플랫 · ${info.mb} MB (원본 ply ${info.source_mb} MB)`;
    return loaded.splatMsg;
  } catch (e) {
    console.error('[splat]', e);
    if (splatViewer) { try { layers.splat.remove(splatViewer); } catch (_) {} splatViewer = null; }
    const n = await splatPointFallback();
    loaded.splat = n;
    loaded.splatMsg = `스플랫 렌더 실패(${e.message || e}) → 중심점 ${(n / 1e3).toFixed(0)}K개로 대체`;
    return loaded.splatMsg;
  }
}

async function showTex() {
  const pick = pickAsset('textured');
  if (!pick) return '텍스처 메시 없음 — 6단계(텍스처 베이크)를 실행하세요';
  if (loaded.tex && loaded.texUrl === pick.url) return loaded.texMsg;
  layers.tex.clear();
  const gltf = await new GLTFLoader().loadAsync(pick.url, onLoaderProgress('텍스처 메시'));
  clearLoad();
  const box = new THREE.Box3();
  gltf.scene.traverse(o => {
    if (!o.isMesh) return;
    const map = o.material && o.material.map;
    o.userData.litMaterial = o.material;
    o.material = new THREE.MeshBasicMaterial({ map, side: THREE.DoubleSide });
    if (map) map.colorSpace = THREE.SRGBColorSpace;
    box.expandByObject(o);
  });
  layers.tex.add(gltf.scene);
  loaded.tex = 1; loaded.texUrl = pick.url;
  frame(box); applyShading();
  loaded.texMsg = `${pick.name} (${pick.mb}MB) · UV 아틀라스 텍스처`;
  return loaded.texMsg;
}

async function setView(v) {
  document.querySelectorAll('.tabs button[data-v]').forEach(b => b.classList.toggle('active', b.dataset.v === v));
  Object.entries(layers).forEach(([k, g]) => g.visible = k === v);
  $('#splatWrap').style.display = 'none';        // 스플랫도 메인 캔버스에서 렌더한다
  $('#hint').textContent = '불러오는 중…'; $('#hint').style.display = 'flex';
  try {
    const msg = v === 'points' ? await showPoints() : v === 'mesh' ? await showMesh() : v === 'tex' ? await showTex() : await showSplat();
    $('#stats').textContent = msg;
    $('#hint').style.display = loaded[v] ? 'none' : 'flex';
    if (!loaded[v]) $('#hint').textContent = msg;
  } catch (e) {
    $('#hint').textContent = '불러오기 실패: ' + e.message;
  }
}
document.querySelectorAll('.tabs button[data-v]').forEach(b => b.onclick = () => setView(b.dataset.v));

// ---------- asset browser ----------
const KIND_LABEL = { mesh: "메시", textured: "텍스처 메시", splat: "3DGS", cloud: "점군" };
const KIND_TAB = { mesh: "mesh", textured: "tex", splat: "splat", cloud: "points" };
let ASSETS = [], CHOSEN = {};          // kind -> url currently loaded

async function loadAssets() {
  const all = $('#assetAll').checked ? "&scope=all" : "";
  const j = await (await fetch('/api/assets?x=1' + all)).json();
  ASSETS = j.assets;
  $('#assetProj').textContent = $('#assetAll').checked ? "모든 프로젝트" : (j.project || "-");
  $('#assetCount').textContent = `자산 ${ASSETS.length}개`;
  renderAssetBar();
}

function renderAssetBar() {
  const el = $('#assetList');
  el.innerHTML = ASSETS.map((a, i) => `
    <div class="asset ${CHOSEN[a.kind] === a.url ? 'on' : ''}" data-i="${i}">
      <div class="k">${KIND_LABEL[a.kind] || a.kind}</div>
      <div class="n" title="${a.name}">${a.name}</div>
      <div class="m">${a.mb}MB · ${a.when}${$('#assetAll').checked ? ' · ' + a.project.replace('SLAM_PRJ_', 'P') : ''}</div>
    </div>`).join('');
  el.querySelectorAll('.asset').forEach(d => d.onclick = () => {
    const a = ASSETS[+d.dataset.i];
    CHOSEN[a.kind] = a.url;
    // loading an asset resets that layer so the new version actually replaces the old one
    if (a.kind === 'mesh') { layers.mesh.clear(); loaded.mesh = 0; }
    if (a.kind === 'textured') { layers.tex.clear(); loaded.tex = 0; }
    if (a.kind === 'splat') {
      if (splatViewer) { try { layers.splat.remove(splatViewer); splatViewer.dispose(); } catch (e) {} splatViewer = null; }
      layers.splat.clear(); loaded.splat = 0; loaded.splatPts = 0;
    }
    if (a.kind === 'cloud') { layers.points.clear(); loaded.points = 0; }
    renderAssetBar();
    setView(KIND_TAB[a.kind] || 'points');
  });
}

function pickAsset(kind) {
  const list = ASSETS.filter(a => a.kind === kind);
  if (!list.length) return null;
  return list.find(a => a.url === CHOSEN[kind]) || list[0];
}

$('#assetAll').onchange = loadAssets;
$('#assetRefresh').onclick = loadAssets;

// ---------- camera poses ----------
const camGroup = new THREE.Group(); camGroup.visible = false; scene.add(camGroup);
window.__camGroup = camGroup;
let camsLoaded = false;

async function loadCameras() {
  if (camsLoaded) return;
  const j = await (await fetch('/api/cameras?max_n=500', { cache: 'no-store' })).json();
  // 촬영 방향만 작은 반투명 화살표로: 프러스텀은 크고 서로 겹쳐서 경로가 안 보였다.
  // 화살표끼리 겹치지 않도록 앞 화살표에서 길이의 1.5배 이상 떨어진 위치만 그린다.
  const diag = lastBox ? lastBox.getSize(new THREE.Vector3()).length() : 10;
  const len = Math.min(0.6, Math.max(0.12, diag * 0.01));
  const arrowMat = new THREE.LineBasicMaterial({ color: 0xffd23f, transparent: true, opacity: 0.55, depthWrite: false });
  const headMat = new THREE.MeshBasicMaterial({ color: 0xffd23f, transparent: true, opacity: 0.55, depthWrite: false });
  const headGeo = new THREE.ConeGeometry(len * 0.14, len * 0.35, 8);
  const shafts = [];
  let last = null, nArrows = 0;
  // arrows = [x, y, z, dx, dy, dz]: device heading from the SLAM trajectory (body +x). Older servers
  // only send camera poses, whose +z is lens 0 and points 90 deg to the side.
  const items = (j.arrows && j.arrows.length)
    ? j.arrows.map(a => [new THREE.Vector3(a[0], a[1], a[2]), new THREE.Vector3(a[3], a[4], a[5]).normalize()])
    : j.poses.map(m => { const M = new THREE.Matrix4().fromArray(m.flat()).transpose();
                         return [new THREE.Vector3().setFromMatrixPosition(M), new THREE.Vector3(0, 0, 1).transformDirection(M)]; });
  for (const [o, d] of items) {
    if (last && o.distanceTo(last) < len * 1.5) continue;
    last = o;
    const tip = o.clone().addScaledVector(d, len);
    shafts.push(o.x, o.y, o.z, tip.x, tip.y, tip.z);
    const head = new THREE.Mesh(headGeo, headMat);
    head.position.copy(tip);
    head.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), d);
    camGroup.add(head);
    nArrows++;
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(shafts, 3));
  camGroup.add(new THREE.LineSegments(g, arrowMat));
  // 촬영 경로: 프레임 위치를 촬영 순서대로 이은 선. 프러스텀만 보면 걸어간 순서를 알 수 없다.
  if (j.path && j.path.length > 1) {
    const pg = new THREE.BufferGeometry().setFromPoints(j.path.map(p => new THREE.Vector3(...p)));
    camGroup.add(new THREE.Line(pg, new THREE.LineBasicMaterial({ color: 0xff8c3a })));
  }
  camsLoaded = true;
  $('#stats').textContent += ` · 주황선 = ${j.project || ''} 촬영 경로, 노란 화살표 = 촬영 방향 ${nArrows}개 (${j.source})`;
}

$('#showcams').onchange = async e => {
  if (e.target.checked) { setLoad(30, '카메라 포즈 불러오는 중'); await loadCameras(); clearLoad(); }
  camGroup.visible = e.target.checked;
};

// ---------- projects ----------
async function loadProjects() {
  const j = await (await fetch('/api/projects')).json();
  const sel = $('#projSel');
  sel.innerHTML = j.projects.map(p =>
    `<option value="${p.raw}|${p.prj}" ${p.raw === j.current.raw ? 'selected' : ''} ${p.ready ? '' : 'disabled'}>
       ${p.name ? p.name + ' · ' : ''}${p.id} — ${p.status}</option>`).join('');
  const cur = j.projects.find(p => p.raw === j.current.raw);
  $('#projStatus').textContent = cur ? (cur.ready ? '사용 가능' : cur.status) : '';
  sel.onchange = async () => {
    const [raw, prj] = sel.value.split('|');
    await fetch('/api/select_project', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                         body: JSON.stringify({ raw, prj }) });
    location.reload();     // 모든 산출물 경로가 바뀌므로 통째로 다시 읽는다
  };
}

// ---------- steps ----------
let stepsData = [];
async function loadSteps() {
  const j = await (await fetch('/api/steps')).json();
  stepsData = j.steps;
  $('#steps').innerHTML = stepsData.map(s => `
    <div class="step" data-k="${s.key}">
      <h3><span class="dot ${s.done ? 'done' : ''}" id="dot-${s.key}"></span>${s.title}${s.gpu ? ' <span style="color:#8b98a5;font-weight:400">· GPU</span>' : ''}</h3>
      <div class="body">
        <p>${s.desc}</p>
        ${s.params.map(p => p.type === 'select'
          ? `<label>${p.label}<select data-p="${p.name}">${p.options.map(o => `<option ${o === p.default ? 'selected' : ''}>${o}</option>`).join('')}</select></label>`
          : `<label>${p.label}<input data-p="${p.name}" type="${p.type}" value="${p.default}"></label>`).join('')}
        ${s.params.filter(p => p.help).map(p => `<div style="font-size:11px;color:#6f7d8c">${p.label}: ${p.help}</div>`).join('')}
        <div style="margin-top:10px"><button data-run="${s.key}">실행</button>
        ${s.done ? `<span style="margin-left:8px;font-size:11px">완료 · ${new Date(s.mtime * 1000).toLocaleString()}</span>` : ''}</div>
      </div>
    </div>`).join('');
  document.querySelectorAll('.step h3').forEach(h => h.onclick = () => h.parentElement.classList.toggle('open'));
  document.querySelectorAll('[data-run]').forEach(b => b.onclick = ev => { ev.stopPropagation(); run(b.dataset.run); });
  const m = (await (await fetch('/api/project')).json()).metrics || {};
  $('#metrics').innerHTML = Object.keys(m).length
    ? Object.entries(m).map(([k, v]) => `<b>${k}</b> — PSNR ${v.psnr?.toFixed(2)} dB · SSIM ${v.ssim?.toFixed(3)} (n=${v.n})`).join(' &nbsp;|&nbsp; ')
    : '평가 결과 없음 — 6단계를 실행하면 여기에 표시됩니다.';
}

let currentJob = null;
let jobStart = 0;

// 각 단계 스크립트가 찍는 진행 로그에서 퍼센트를 뽑아낸다
function parseProgress(line) {
  let m;
  if ((m = line.match(/(\d+)\s*\((\d+(?:\.\d+)?)%\)/))) return +m[2];          // ns-train "1510 (5.03%)"
  if ((m = line.match(/^\s*(\d+)\s*\/\s*(\d+)\s+frames/))) return 100 * +m[1] / +m[2];  // colorize / texture bake
  if ((m = line.match(/^\s*(\d+)\s*\/\s*(\d+)\s*$/))) return 100 * +m[1] / +m[2];        // tsdf views
  if ((m = line.match(/^(\d+)\s+(\d+)\s+gain/))) return 100 * +m[1] / +m[2];               // export_ns2
  if ((m = line.match(/^(\d+)\s+(\d+)$/))) return 100 * +m[1] / +m[2];                      // export_ns
  if (/img1:/.test(line)) return 55;                                                           // calib: 2번째 렌즈 시작
  return null;
}

function setJobProgress(pct) {
  const bar = $('#jobbar').querySelector('.fill');
  if (pct == null) { bar.style.width = '0'; $('#jobpct').textContent = ''; $('#jobeta').textContent = ''; return; }
  bar.style.width = `${Math.max(1, Math.min(100, pct))}%`;
  $('#jobpct').textContent = `${pct.toFixed(0)}%`;
  const el = (Date.now() - jobStart) / 1000;
  if (pct > 3) {
    const eta = el * (100 - pct) / pct;
    $('#jobeta').textContent = eta > 90 ? `~${Math.round(eta / 60)}분 남음` : `~${Math.round(eta)}초 남음`;
  }
}
async function run(key) {
  const el = document.querySelector(`.step[data-k="${key}"]`);
  const params = {};
  el.querySelectorAll('[data-p]').forEach(i => params[i.dataset.p] = i.value);
  const r = await fetch('/api/run/' + key, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ params })
  });
  if (!r.ok) { logEl.innerHTML += `<div class="err">${(await r.json()).detail}</div>`; return; }
  const j = await r.json();
  currentJob = j.job; jobStart = Date.now();
  setJobProgress(0);
  $('#dot-' + key).className = 'dot running';
  $('#jobName').textContent = `${key} 실행 중 — ${j.argv.slice(-3).join(' ')}`;
  $('#stopBtn').disabled = false;
  logEl.textContent = '';
  const es = new EventSource('/api/log/' + j.job);
  es.onmessage = e => {
    logEl.textContent += JSON.parse(e.data) + '\n';
    logEl.scrollTop = logEl.scrollHeight;
  };
  es.addEventListener('end', e => {
    const st = JSON.parse(e.data);
    $('#dot-' + key).className = 'dot ' + (st === 'done' ? 'done' : 'failed');
    $('#jobName').textContent = `${key} ${st}`;
    $('#stopBtn').disabled = true;
    setJobProgress(st === 'done' ? 100 : null);
    es.close(); currentJob = null;
    loaded = {}; Object.values(layers).forEach(g => g.clear());
    loadSteps(); setView(document.querySelector('.tabs button.active').dataset.v);
  });
}
$('#stopBtn').onclick = () => currentJob && fetch('/api/stop/' + currentJob, { method: 'POST' });
$('#reload').onclick = () => { loadAssets(); camsLoaded = false; camGroup.clear(); if (splatViewer) { try { splatViewer.dispose(); } catch (e) {} splatViewer = null; } loaded = {}; Object.values(layers).forEach(g => g.clear()); loadProjects(); loadSteps(); loadAssets().then(() => setView('points')); };

setInterval(async () => {
  const jobs = await (await fetch('/api/jobs')).json();
  const running = jobs.find(j => j.state === 'running');
  $('#gpuTag').textContent = running ? (running.gpu ? 'GPU 사용 중' : 'CPU 작업 중') : 'GPU idle';
}, 4000);

loadProjects(); loadSteps(); loadAssets().then(() => setView('points'));

// the log is the only panel that may steal height from the viewer; let it be folded away
$('#logToggle').onclick = () => {
  const el = $('#log');
  el.style.display = el.style.display === 'none' ? '' : 'none';
  resize();
};

// 좁은 화면에서 단계 패널은 서랍으로 연다. 열고 닫을 때 캔버스 크기를 다시 잡아준다.
(function mobileDrawer() {
  const aside = document.querySelector('aside'), back = $('#backdrop'), btn = $('#drawerBtn');
  const set = open => {
    aside.classList.toggle('open', open);
    back.classList.toggle('on', open);
    resize();
  };
  if (btn) btn.onclick = () => set(!aside.classList.contains('open'));
  if (back) back.onclick = () => set(false);
  // 단계를 실행하면 결과를 봐야 하므로 서랍을 닫는다
  aside.addEventListener('click', e => {
    if (e.target.tagName === 'BUTTON' && innerWidth <= 820) setTimeout(() => set(false), 150);
  });
})();
