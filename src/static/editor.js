// P3D PCD editor (11-05): load published p3dc clouds as layers, align them (gizmo / point pairs / ICP on the
// server), cut with boxes (previewed in the shader), and save the merge as a new project (app/edit_api.py).
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { TransformControls } from 'three/addons/controls/TransformControls.js';

const $ = (s) => document.querySelector(s);
const view = $('#view');
const renderer = new THREE.WebGLRenderer({ antialias: false });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
view.prepend(renderer.domElement);
const scene = new THREE.Scene(); scene.background = new THREE.Color(0x090c10);
const camera = new THREE.PerspectiveCamera(55, 1, 0.05, 3000); camera.up.set(0, 0, 1);
camera.position.set(20, -20, 15);
const controls = new OrbitControls(camera, renderer.domElement); controls.enableDamping = true;
controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.PAN };
const grid = new THREE.GridHelper(200, 100, 0x2b3440, 0x161c23); grid.rotation.x = Math.PI / 2; scene.add(grid);
const tc = new TransformControls(camera, renderer.domElement); scene.add(tc);
tc.addEventListener('dragging-changed', (e) => { controls.enabled = !e.value; if (e.value) snapshot(); });
tc.addEventListener('objectChange', () => { refreshCrops(); showXf(); });

const PALETTE = [0xff7b54, 0x4cc9f0, 0xa3e635, 0xf472b6, 0xfacc15, 0xa78bfa, 0x2dd4bf, 0xfb923c];
const MAXBOX = 8;
const layers = [];   // {uid, name, project, path, count, meta, pivot (Group), pts (Points), mat, color}
const boxes = [];    // {uid, mode: keep|cut, mesh, targets: 'all' | [layer uid]}
let uidN = 0, sel = null, tint = false, currentEid = null;
const msg = (t) => { $('#msg').innerHTML = t; };
const prog = (f) => { $('#prog').style.width = `${Math.round(f * 100)}%`; };
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const Z = new THREE.Vector3(0, 0, 1);
const ASSET = { mesh: '메시', textured: '텍스처', gs: 'GS' };
const assetTags = (a) => (a || []).map((k) => `<span class="at" title="저장할 때 이것도 같은 위치로 합칩니다">${ASSET[k] || k}</span>`).join('');
function renameInline(el, cur, done) {   // swap a name for an input: Enter / leaving = keep, Esc = cancel
  const inp = Object.assign(document.createElement('input'), { className: 'rn', value: cur });
  el.replaceChildren(inp); inp.focus(); inp.select();
  let fin = false;
  const end = (ok) => { if (fin) return; fin = true; const v = inp.value.trim(); ok && v && v !== cur ? done(v) : done(null); };
  inp.onclick = (e) => e.stopPropagation();
  inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter') end(true); else if (e.key === 'Escape') end(false); };
  inp.onblur = () => end(true);
}

function resize() {
  const w = view.clientWidth, h = view.clientHeight;
  renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix();
}
addEventListener('resize', resize); resize();
(function loop() {
  controls.update();
  const scale = view.clientHeight * renderer.getPixelRatio() / (2 * Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2));
  for (const L of layers) L.mat.uniforms.scale.value = scale;
  renderer.render(scene, camera); requestAnimationFrame(loop);
})();

// ------------------------------------------------------------------ point material with crop preview
const VS = `
uniform float size, scale, bright, tint; uniform vec3 tintColor;
uniform int nBox; uniform float hasKeep; uniform mat4 boxInv[${MAXBOX}]; uniform float boxMode[${MAXBOX}];
attribute vec3 rgb; attribute float del; varying vec3 vC;
void main() {
  if (del > 0.5) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); gl_PointSize = 0.0; return; }   // lasso-deleted
  vec4 w = modelMatrix * vec4(position, 1.0);
  bool keep = false, cut = false;
  for (int i = 0; i < ${MAXBOX}; i++) {
    if (i >= nBox) break;
    vec3 q = (boxInv[i] * w).xyz;
    bool inside = all(lessThanEqual(abs(q), vec3(0.5)));
    if (boxMode[i] > 0.0) { if (inside) keep = true; } else if (inside) cut = true;
  }
  if (cut || (hasKeep > 0.5 && !keep)) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); gl_PointSize = 0.0; return; }
  vec4 mv = viewMatrix * w;
  gl_Position = projectionMatrix * mv;
  gl_PointSize = clamp(size * scale / -mv.z, 1.5, 48.0);
  vC = mix(min(rgb * bright, vec3(1.0)), tintColor, tint);
}`;
const FS = `varying vec3 vC; void main() { gl_FragColor = vec4(vC, 1.0); }`;
function pointMaterial(color) {
  return new THREE.ShaderMaterial({
    vertexShader: VS, fragmentShader: FS,
    uniforms: {
      size: { value: psize() }, scale: { value: 800 }, bright: { value: 1 }, tint: { value: tint ? 0.55 : 0 },
      tintColor: { value: new THREE.Color(color) }, nBox: { value: 0 }, hasKeep: { value: 0 },
      boxInv: { value: Array.from({ length: MAXBOX }, () => new THREE.Matrix4()) }, boxMode: { value: new Array(MAXBOX).fill(0) },
    },
  });
}
const psize = () => Number($('#psize').value) / 1000;
$('#psize').oninput = () => layers.forEach((L) => (L.mat.uniforms.size.value = psize()));
$('#bright').oninput = () => layers.forEach((L) => (L.mat.uniforms.bright.value = Number($('#bright').value) / 100));

function boxesFor(L) { return boxes.filter((b) => b.targets === 'all' || b.targets.includes(L.uid)).slice(0, MAXBOX); }
function refreshCrops() {
  for (const b of boxes) b.mesh.updateMatrixWorld();
  for (const L of layers) {
    const bs = boxesFor(L), u = L.mat.uniforms;
    u.nBox.value = bs.length; u.hasKeep.value = bs.some((b) => b.mode === 'keep') ? 1 : 0;
    bs.forEach((b, i) => { u.boxInv.value[i].copy(b.mesh.matrixWorld).invert(); u.boxMode.value[i] = b.mode === 'keep' ? 1 : -1; });
  }
}
function visibleAt(L, w) {
  const bs = boxesFor(L); let keep = false, cut = false;
  const q = new THREE.Vector3(), inv = new THREE.Matrix4();
  for (const b of bs) {
    q.copy(w).applyMatrix4(inv.copy(b.mesh.matrixWorld).invert());
    const inside = Math.abs(q.x) <= 0.5 && Math.abs(q.y) <= 0.5 && Math.abs(q.z) <= 0.5;
    if (b.mode === 'keep') keep ||= inside; else cut ||= inside;
  }
  return !cut && (!bs.some((b) => b.mode === 'keep') || keep);
}

// ------------------------------------------------------------------ layers
const layerT = (L) => { L.pts.updateMatrixWorld(true); return L.pts.matrixWorld.clone(); };
function setLayerT(L, T) {  // T = full points->world transform; the pivot sits at the cloud centre
  const c = new THREE.Vector3(...L.meta.center);
  const M = T.clone().multiply(new THREE.Matrix4().makeTranslation(c.x, c.y, c.z));
  M.decompose(L.pivot.position, L.pivot.quaternion, L.pivot.scale);
  L.pivot.updateMatrixWorld(true);
}

async function addLayer(src, T = null) {
  const url = (f) => `/api/edit/cloud/${f}?src=${encodeURIComponent(src.src)}`;   // preview of a local file
  msg(`<b>${esc(src.name)}</b> 읽는 중… (처음 여는 파일은 미리보기를 만드느라 수십 초 걸립니다)`); prog(0);
  const r0 = await fetch(url('cloud.json'));
  if (!r0.ok) { msg(`<b>${esc(src.name)}</b> 못 읽음: ${esc(await r0.text()).slice(0, 200)}`); return null; }
  const meta = await r0.json();
  const want = src.density ?? Number($('#dens').value);
  const chunks = meta.chunks.slice(0, Math.max(1, Math.ceil(meta.chunks.length * want)));
  const total = chunks.reduce((s, c) => s + c.count, 0);
  const pos = new Float32Array(total * 3), col = new Uint8Array(total * 3);
  const geo = new THREE.BufferGeometry();
  const pa = new THREE.BufferAttribute(pos, 3), ca = new THREE.BufferAttribute(col, 3, true);
  const del = new Uint8Array(total), da = new THREE.BufferAttribute(del, 1);
  geo.setAttribute('position', pa); geo.setAttribute('rgb', ca); geo.setAttribute('del', da); geo.setDrawRange(0, 0);
  const color = PALETTE[uidN % PALETTE.length];
  const mat = pointMaterial(color);
  mat.uniforms.bright.value = Number($('#bright').value) / 100;
  const pts = new THREE.Points(geo, mat); pts.frustumCulled = false;
  const c = meta.center;
  pts.position.set(-c[0], -c[1], -c[2]);
  const pivot = new THREE.Group(); pivot.position.set(...c); pivot.add(pts); scene.add(pivot);
  const L = { uid: ++uidN, name: src.name, project: src.project, src: src.src, count: total, meta, pivot, pts, mat, color, visible: true,
    pos, del, da, cuts: [], ndel: 0, loaded: 0, assets: src.assets || [] };
  layers.push(L);
  if (T) setLayerT(L, T);
  refreshCrops(); renderLayers();
  if (layers.length === 1) fitAll();
  let off = 0;
  for (let i = 0; i < chunks.length; i++) {
    const buf = await (await fetch(url(chunks[i].file))).arrayBuffer(), n = chunks[i].count;
    pos.set(new Float32Array(buf, 0, n * 3), off * 3); col.set(new Uint8Array(buf, n * 12, n * 3), off * 3);
    off += n; L.loaded = off; pa.needsUpdate = true; ca.needsUpdate = true; geo.setDrawRange(0, off);
    prog((i + 1) / chunks.length); msg(`<b>${esc(src.name)}</b> ${off.toLocaleString()} / ${total.toLocaleString()} 점`);
  }
  if (L.cuts.length) recomputeCuts(L);   // cuts drawn while it was still loading
  msg(`<b>${esc(src.name)}</b> 추가됨 (미리보기 ${total.toLocaleString()}점 / 원본 ${meta.sourceCount.toLocaleString()}점). 저장할 때는 원본 전체 해상도로 합칩니다.`);
  if (!sel) select({ type: 'layer', ref: L });
  return L;
}

function removeLayer(L) {
  snapshot();
  scene.remove(L.pivot); L.pts.geometry.dispose(); L.mat.dispose();
  layers.splice(layers.indexOf(L), 1);
  for (const b of boxes) if (b.targets !== 'all') b.targets = b.targets.filter((u) => u !== L.uid);
  if (sel?.ref === L) select(null);
  refreshCrops(); renderLayers(); renderBoxes();
}

function renderLayers() {
  $('#nlayers').textContent = layers.length ? `${layers.length}개` : '';
  const el = $('#layers');
  if (!layers.length) { el.innerHTML = '점군을 추가하세요. 첫 레이어가 기준(고정)입니다.'; $('#xfbox').style.display = 'none'; }
  else el.innerHTML = '';
  layers.forEach((L, k) => {
    const d = document.createElement('div');
    d.className = 'item' + (sel?.ref === L ? ' sel' : '');
    const at = assetTags(L.assets);
    d.innerHTML = `<span class="sw" style="background:#${L.color.toString(16).padStart(6, '0')}"></span>
      <span class="nm" title="${esc(L.name)}\n${esc(L.src)}">${esc(L.name)}<span class="ren" data-a="ren" title="이 레이어 이름 바꾸기 (저장되는 편집에 쓰임)">✎</span><br><span class="meta">${L.count.toLocaleString()}점${refLayer() === L ? ' · 기준' : ''}${L.ndel ? ` · ${L.ndel.toLocaleString()}점 지움` : ''}</span>${at}</span>
      ${L.cuts.length ? '<button class="ghost sm" data-a="uncut" title="이 레이어에서 드래그로 지운 것을 모두 되살림">↺</button>' : ''}
      <button class="ghost sm" data-a="vis">${L.visible ? '숨김' : '보기'}</button><button class="ghost sm" data-a="del">✕</button>`;
    d.onclick = (e) => {
      const a = e.target.dataset?.a;
      if (a === 'ren') return renameInline(e.target.parentElement, L.name, (v) => { if (v) { snapshot(); L.name = v; } renderLayers(); });
      if (a === 'uncut') { snapshot(); L.cuts = []; recomputeCuts(L); renderLayers(); return; }
      if (a === 'vis') { L.visible = !L.visible; L.pivot.visible = L.visible; renderLayers(); }
      else if (a === 'del') removeLayer(L);
      else select({ type: 'layer', ref: L });
    };
    el.appendChild(d);
  });
  const rs = $('#refSel'), keep = rs.value;
  rs.innerHTML = layers.map((L) => `<option value="${L.uid}">${esc(L.name)}</option>`).join('');
  if (layers.some((L) => String(L.uid) === keep)) rs.value = keep;
  renderBoxTargets();
}
$('#refSel').onchange = renderLayers;
const refLayer = () => layers.find((L) => String(L.uid) === $('#refSel').value) || layers[0];

function select(s) {
  sel = s;
  if (!s) tc.detach();
  else tc.attach(s.type === 'layer' ? s.ref.pivot : s.ref.mesh);
  if (s?.type === 'layer' && tc.mode === 'scale') setMode('translate');
  applyRotAxes();
  renderLayers(); renderBoxes(); showXf();
}

function showXf() {
  const L = sel?.type === 'layer' ? sel.ref : null;
  $('#xfbox').style.display = L ? '' : 'none';
  if (!L) return;
  const p = L.pivot.position, e = new THREE.Euler().setFromQuaternion(L.pivot.quaternion, 'ZYX');
  for (const [id, v] of [['tx', p.x], ['ty', p.y], ['tz', p.z], ['tyaw', THREE.MathUtils.radToDeg(e.z)]])
    if (document.activeElement !== $('#' + id)) $('#' + id).value = v.toFixed(id === 'tyaw' ? 2 : 3);
}
for (const id of ['tx', 'ty', 'tz', 'tyaw']) {
  $('#' + id).onchange = () => {
    const L = sel?.type === 'layer' ? sel.ref : null; if (!L) return;
    snapshot();
    const v = Number($('#' + id).value);
    if (id === 'tyaw') {
      const cur = new THREE.Euler().setFromQuaternion(L.pivot.quaternion, 'ZYX').z;
      L.pivot.quaternion.premultiply(new THREE.Quaternion().setFromAxisAngle(Z, THREE.MathUtils.degToRad(v) - cur));
    } else L.pivot.position[id[1]] = v;
    L.pivot.updateMatrixWorld(true); refreshCrops(); showXf();
  };
}
$('#resetT').onclick = () => {
  const L = sel?.type === 'layer' ? sel.ref : null; if (!L) return;
  snapshot(); setLayerT(L, new THREE.Matrix4()); refreshCrops(); showXf();
};
$('#nudge').onclick = () => msg('선택한 레이어·상자: 화살표 = 수평 이동 5 cm, PgUp/PgDn = 높이, [ ] = 0.5° 회전 (Shift = 10배)');

// ------------------------------------------------------------------ boxes
function addBox(mode) {
  snapshot();
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshBasicMaterial({
    color: mode === 'keep' ? 0x3fb950 : 0xf85149, transparent: true, opacity: 0.08, depthWrite: false }));
  mesh.add(new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1)),
    new THREE.LineBasicMaterial({ color: mode === 'keep' ? 0x3fb950 : 0xf85149 })));
  const d = camera.position.distanceTo(controls.target);
  mesh.position.copy(controls.target); mesh.scale.set(d * 0.4, d * 0.4, Math.max(3, d * 0.15));
  scene.add(mesh);
  const b = { uid: ++uidN, mode, mesh, targets: 'all' };
  boxes.push(b); refreshCrops(); select({ type: 'box', ref: b });
  if (tc.mode === 'rotate') setMode('translate');
  return b;
}
$('#addKeep').onclick = () => addBox('keep');
$('#addCut').onclick = () => addBox('cut');
function removeBox(b) {
  snapshot();
  scene.remove(b.mesh); boxes.splice(boxes.indexOf(b), 1);
  if (sel?.ref === b) select(null);
  refreshCrops(); renderBoxes();
}
function renderBoxes() {
  $('#nboxes').textContent = boxes.length ? `${boxes.length}개${boxes.length > MAXBOX ? ` (미리보기는 레이어당 ${MAXBOX}개까지)` : ''}` : '';
  const el = $('#boxes');
  if (!boxes.length) el.innerHTML = '남길 영역이 하나라도 있으면 그 안쪽만 남습니다. 지울 영역은 항상 빠집니다.';
  else el.innerHTML = '';
  boxes.forEach((b, k) => {
    const s = b.mesh.scale, d = document.createElement('div');
    d.className = 'item' + (sel?.ref === b ? ' sel' : '');
    const tgt = b.targets === 'all' ? '전체' : (b.targets.map((u) => layers.find((L) => L.uid === u)?.name).filter(Boolean).join(', ') || '없음');
    d.innerHTML = `<span class="sw" style="background:${b.mode === 'keep' ? '#3fb950' : '#f85149'}"></span>
      <span class="nm">${b.mode === 'keep' ? '남길 영역' : '지울 영역'} ${k + 1}<br><span class="meta">${s.x.toFixed(1)}×${s.y.toFixed(1)}×${s.z.toFixed(1)} m · ${esc(tgt)}</span></span>
      <button class="ghost sm" data-a="flip">${b.mode === 'keep' ? '→지우기' : '→남기기'}</button><button class="ghost sm" data-a="del">✕</button>`;
    d.onclick = (e) => {
      const a = e.target.dataset?.a;
      if (a === 'del') return removeBox(b);
      if (a === 'flip') {
        snapshot(); b.mode = b.mode === 'keep' ? 'cut' : 'keep';
        const c = b.mode === 'keep' ? 0x3fb950 : 0xf85149; b.mesh.material.color.set(c); b.mesh.children[0].material.color.set(c);
        refreshCrops(); renderBoxes(); return;
      }
      select({ type: 'box', ref: b });
    };
    el.appendChild(d);
  });
  $('#boxOpt').style.display = sel?.type === 'box' ? '' : 'none';
  renderBoxTargets();
}
function renderBoxTargets() {
  const b = sel?.type === 'box' ? sel.ref : null; if (!b) return;
  $('#boxTarget').innerHTML = '<option value="all">전체 레이어</option>' +
    layers.map((L) => `<option value="${L.uid}">${esc(L.name)}만</option>`).join('');
  $('#boxTarget').value = b.targets === 'all' ? 'all' : String(b.targets[0] ?? 'all');
}
$('#boxTarget').onchange = () => {
  const b = sel?.type === 'box' ? sel.ref : null; if (!b) return;
  snapshot(); const v = $('#boxTarget').value;
  b.targets = v === 'all' ? 'all' : [Number(v)]; refreshCrops(); renderBoxes();
};
tc.addEventListener('mouseUp', () => { if (sel?.type === 'box') renderBoxes(); });

// ------------------------------------------------------------------ drag-to-delete (lasso / rectangle), 11-06
// A cut is stored per layer in the layer's SOURCE frame: M = projection · view · layer T at the time of the cut,
// poly in NDC. It removes everything inside (or outside) the outline through the whole depth, like
// CloudCompare's segmentation. The server applies the same test to the full-resolution file on save
// (edit_api.cut_mask, same 2048² raster), and to the mesh faces / Gaussians of the capture (edit_assets.py).
const CUT_R = 2048;
const lc = $('#lasso'), lctx = lc.getContext('2d');
const lasso = { on: false, drawing: false, rect: false, pts: [] };
function cutRaster(poly) {
  const cv = cutRaster.cv || (cutRaster.cv = Object.assign(document.createElement('canvas'), { width: CUT_R, height: CUT_R }));
  const g = cv.getContext('2d', { willReadFrequently: true });
  g.clearRect(0, 0, CUT_R, CUT_R); g.fillStyle = '#fff'; g.beginPath();
  poly.forEach(([x, y], i) => { const u = (x + 1) / 2 * (CUT_R - 1), v = (1 - y) / 2 * (CUT_R - 1); i ? g.lineTo(u, v) : g.moveTo(u, v); });
  g.closePath(); g.fill();
  const a = g.getImageData(0, 0, CUT_R, CUT_R).data, m = new Uint8Array(CUT_R * CUT_R);
  for (let i = 0; i < m.length; i++) m[i] = a[i * 4 + 3] > 127 ? 1 : 0;
  return m;
}
function applyCut(L, c, mask = cutRaster(c.poly)) {
  const e = c.M, p = L.pos, d = L.del, n = L.loaded, del = c.mode !== 'out', R1 = CUT_R - 1;
  let k = 0;
  for (let i = 0; i < n; i++) {
    if (d[i]) continue;
    const x = p[i * 3], y = p[i * 3 + 1], z = p[i * 3 + 2];
    const w = e[3] * x + e[7] * y + e[11] * z + e[15];
    let ins = false;
    if (w > 1e-9) {
      const nx = Math.max(-2, Math.min(2, (e[0] * x + e[4] * y + e[8] * z + e[12]) / w));
      const ny = Math.max(-2, Math.min(2, (e[1] * x + e[5] * y + e[9] * z + e[13]) / w));
      const u = Math.round((nx + 1) / 2 * R1), v = Math.round((1 - ny) / 2 * R1);
      ins = u >= 0 && u < CUT_R && v >= 0 && v < CUT_R && mask[v * CUT_R + u] === 1;
    }
    if (ins === del) { d[i] = 1; k++; }
  }
  L.ndel += k; L.da.needsUpdate = true;
  return k;
}
function recomputeCuts(L) {
  L.del.fill(0); L.ndel = 0;
  for (const c of L.cuts) applyCut(L, c);
  L.da.needsUpdate = true;
}
function setLasso(on) {
  lasso.on = on; lasso.drawing = false;
  controls.mouseButtons.LEFT = on ? -1 : THREE.MOUSE.ROTATE;
  cv3.style.cursor = on ? 'crosshair' : '';
  $('#lassoBtn').classList.toggle('on', on); $('#lassoTool').classList.toggle('on', on);
  if (on) { tc.detach(); msg('드래그로 둘러싸면 그 부분을 지웁니다. Shift+드래그 = 사각형 · 화면 이동은 오른쪽 드래그·휠 · L/Esc = 끝내기'); }
  else if (sel) select(sel);
  drawLasso();
}
function drawLasso() {
  const w = lc.clientWidth, h = lc.clientHeight;
  if (lc.width !== w || lc.height !== h) { lc.width = w; lc.height = h; }
  lctx.clearRect(0, 0, w, h);
  if (!lasso.drawing || lasso.pts.length < 2) return;
  const out = $('#cutMode').value === 'out';
  lctx.strokeStyle = out ? '#facc15' : '#f85149'; lctx.fillStyle = out ? 'rgba(250,204,21,.08)' : 'rgba(248,81,73,.12)';
  lctx.lineWidth = 1.5; lctx.setLineDash([6, 4]); lctx.beginPath();
  lassoPoly().forEach(([x, y], i) => (i ? lctx.lineTo(x, y) : lctx.moveTo(x, y)));
  lctx.closePath(); lctx.fill(); lctx.stroke();
}
function lassoPoly() {   // canvas pixels
  if (!lasso.rect) return lasso.pts;
  const [a, b] = [lasso.pts[0], lasso.pts[lasso.pts.length - 1]];
  return [[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]];
}
// the overlay only draws; the left button of the 3D canvas draws the outline while the lasso is on
// (OrbitControls' LEFT is switched off then, so right-drag pan and the wheel keep working)
const cv3 = renderer.domElement;
cv3.addEventListener('pointerdown', (e) => {
  if (!lasso.on || e.button !== 0) return;
  cv3.setPointerCapture(e.pointerId);
  lasso.drawing = true; lasso.rect = e.shiftKey; lasso.pts = [[e.offsetX, e.offsetY]];
});
cv3.addEventListener('pointermove', (e) => {
  if (!lasso.drawing) return;
  const l = lasso.pts[lasso.pts.length - 1];
  if (lasso.rect) lasso.pts[1] = [e.offsetX, e.offsetY];
  else if (Math.hypot(e.offsetX - l[0], e.offsetY - l[1]) > 3) lasso.pts.push([e.offsetX, e.offsetY]);
  drawLasso();
});
cv3.addEventListener('pointerup', () => {
  if (!lasso.drawing) return;
  lasso.drawing = false;
  const px = lassoPoly(); drawLasso();
  if (px.length < 3) return;
  const w = lc.clientWidth, h = lc.clientHeight;
  const poly = px.map(([x, y]) => [+(x / w * 2 - 1).toFixed(5), +(-(y / h * 2 - 1)).toFixed(5)]);
  const area = Math.abs(px.reduce((s, [x, y], i) => { const [x2, y2] = px[(i + 1) % px.length]; return s + x * y2 - x2 * y; }, 0)) / 2;
  if (area < 20) return;
  cutWith(poly);
});
function cutWith(poly) {
  lasso.pts = []; lctx.clearRect(0, 0, lc.width, lc.height);   // the outline goes once it has cut
  const mode = $('#cutMode').value;
  const targets = $('#cutSel').checked ? (sel?.type === 'layer' ? [sel.ref] : []) : layers.filter((L) => L.visible);
  if (!targets.length) return msg('지울 레이어가 없습니다 (「선택한 레이어만」이면 레이어를 먼저 선택)');
  camera.updateMatrixWorld();
  const VP = new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);
  snapshot();
  const mask = cutRaster(poly);
  let tot = 0;
  for (const L of targets) {
    const c = { M: new THREE.Matrix4().multiplyMatrices(VP, layerT(L)).elements.map((v) => +v.toPrecision(10)), poly, mode };
    const k = applyCut(L, c, mask);
    if (k) { L.cuts.push(c); tot += k; }
  }
  renderLayers();
  msg(tot ? `${tot.toLocaleString()}점 지움 (미리보기 기준, 저장할 때 원본에도 같은 영역 적용) · Ctrl+Z = 취소` : '둘러싼 곳에 점이 없습니다');
}
$('#lassoBtn').onclick = () => setLasso(!lasso.on);
$('#lassoTool').onclick = () => setLasso(!lasso.on);
$('#cutMode').onchange = drawLasso;

// ------------------------------------------------------------------ gizmo modes, view
function setMode(m) {
  if (m === 'scale' && sel?.type !== 'box') { msg('크기 조절은 자르기 상자에만 씁니다'); return; }
  tc.setMode(m); applyRotAxes();
  document.querySelectorAll('#tools [data-mode]').forEach((b) => b.classList.toggle('on', b.dataset.mode === m));
}
function applyRotAxes() {
  const yawOnly = tc.mode === 'rotate' && ($('#yawOnly').checked || sel?.type === 'box');
  tc.showX = !yawOnly; tc.showY = !yawOnly; tc.showZ = true;
}
$('#yawOnly').onchange = applyRotAxes;
document.querySelectorAll('#tools [data-mode]').forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
$('#tintBtn').onclick = () => {
  tint = !tint; $('#tintBtn').classList.toggle('on', tint);
  layers.forEach((L) => (L.mat.uniforms.tint.value = tint ? 0.55 : 0));
};
function worldBox() {
  const box = new THREE.Box3();
  for (const L of layers) {
    if (!L.visible) continue;
    const [lo, hi] = L.meta.bbox, T = layerT(L);
    for (const x of [lo[0], hi[0]]) for (const y of [lo[1], hi[1]]) for (const z of [lo[2], hi[2]])
      box.expandByPoint(new THREE.Vector3(x, y, z).applyMatrix4(T));
  }
  return box;
}
function fitAll(top = false) {
  const box = worldBox(); if (box.isEmpty()) return;
  const c = box.getCenter(new THREE.Vector3()), s = box.getSize(new THREE.Vector3());
  const r = Math.max(s.x, s.y, s.z) * 0.75 || 10;
  controls.target.copy(c);
  if (top) camera.position.set(c.x, c.y - r * 0.02, c.z + r * 1.6);
  else camera.position.set(c.x + r * 0.6, c.y - r * 0.9, c.z + r * 0.8);
  camera.near = r / 2000; camera.far = r * 40; camera.updateProjectionMatrix();
  grid.position.set(Math.round(c.x), Math.round(c.y), box.min.z);
}
$('#fitBtn').onclick = () => fitAll();
$('#topBtn').onclick = () => fitAll(true);

// ------------------------------------------------------------------ picking: double-click focus, point pairs
const ray = new THREE.Raycaster();
function pick(ev, only = null) {
  const r = renderer.domElement.getBoundingClientRect();
  const ndc = new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  ray.params.Points.threshold = Math.max(0.02, camera.position.distanceTo(controls.target) * 0.006);
  const cands = (only ? [only] : layers.filter((L) => L.visible));
  let best = null;
  for (const L of cands) {
    for (const h of ray.intersectObject(L.pts, false)) {
      if (h.distanceToRay > ray.params.Points.threshold * 0.6 || L.del[h.index]) continue;
      if (!visibleAt(L, h.point)) continue;
      if (!best || h.distance < best.distance) best = { ...h, layer: L };
      break;  // hits come sorted by distance along the ray
    }
  }
  return best;
}
renderer.domElement.addEventListener('dblclick', (ev) => {
  const h = pick(ev); if (!h) return;
  const d = h.point.clone().sub(controls.target);
  controls.target.add(d); camera.position.add(d);
});

const pair = { on: false, step: 'a', list: [], markers: [] };
function marker(p, color) {
  const s = new THREE.Mesh(new THREE.SphereGeometry(1, 12, 8), new THREE.MeshBasicMaterial({ color, depthTest: false }));
  s.renderOrder = 10; s.position.copy(p);
  const d = camera.position.distanceTo(p); s.scale.setScalar(Math.max(0.03, d * 0.006));
  scene.add(s); pair.markers.push(s); return s;
}
function pairBar() {
  const A = refLayer(), B = sel?.type === 'layer' ? sel.ref : null, n = pair.list.filter((p) => p.b).length;
  $('#pairbar').style.display = pair.on ? 'block' : 'none';
  if (!pair.on) return;
  $('#pairbar').innerHTML = `${pair.step === 'a' ? `<b>기준 「${esc(A.name)}」</b>에서 점 클릭` : `<b>이동 「${esc(B.name)}」</b>에서 같은 지점 클릭`}
    · 짝 ${n}개 &nbsp;<button class="sm" id="pairGo" ${n >= 2 ? '' : 'disabled'}>맞추기 (2개 이상)</button>
    <button class="ghost sm" id="pairUndo">마지막 취소</button><button class="ghost sm" id="pairEnd">끝내기</button>`;
  $('#pairGo').onclick = solvePairs; $('#pairUndo').onclick = undoPair; $('#pairEnd').onclick = endPairs;
}
function endPairs() { pair.on = false; pair.list = []; pair.markers.forEach((m) => scene.remove(m)); pair.markers = []; $('#pairBtn').classList.remove('on'); pairBar(); }
function undoPair() {
  const last = pair.list[pair.list.length - 1]; if (!last) return;
  if (last.b) { last.b = null; pair.step = 'b'; scene.remove(pair.markers.pop()); }
  else { pair.list.pop(); pair.step = 'a'; scene.remove(pair.markers.pop()); }
  pairBar();
}
$('#pairBtn').onclick = () => {
  if (pair.on) return endPairs();
  const A = refLayer(), B = sel?.type === 'layer' ? sel.ref : null;
  if (!A || !B || A === B) return msg('기준과 다른 레이어를 목록에서 선택한 뒤 누르세요 (선택한 레이어가 움직입니다)');
  pair.on = true; pair.step = 'a'; pair.list = []; $('#pairBtn').classList.add('on'); pairBar();
  msg('같은 지점(기둥 모서리, 문틀, 바닥 표시 등)을 기준 → 이동 순서로 클릭. 멀리 떨어진 2~4쌍이 좋습니다.');
};
let downAt = null;
renderer.domElement.addEventListener('pointerdown', (e) => { downAt = [e.clientX, e.clientY]; });
renderer.domElement.addEventListener('pointerup', (ev) => {
  if (!pair.on || ev.button !== 0 || !downAt || Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) > 4 || tc.dragging) return;
  const A = refLayer(), B = sel?.ref;
  const h = pick(ev, pair.step === 'a' ? A : B);
  if (!h) return msg('점을 못 찾았습니다. 점이 있는 곳을 클릭하세요 (확대하면 쉽습니다)');
  if (pair.step === 'a') { pair.list.push({ a: h.point.clone(), b: null }); marker(h.point, 0xfacc15); pair.step = 'b'; }
  else { pair.list[pair.list.length - 1].b = B.pts.worldToLocal(h.point.clone()); marker(h.point, 0x22d3ee); pair.step = 'a'; }
  pairBar();
});
function solvePairs() {
  const B = sel?.ref; const P = pair.list.filter((p) => p.b);
  const a = P.map((p) => p.a), b = P.map((p) => B.pts.localToWorld(p.b.clone()));
  const ca = a.reduce((s, v) => s.add(v), new THREE.Vector3()).divideScalar(a.length);
  const cb = b.reduce((s, v) => s.add(v), new THREE.Vector3()).divideScalar(b.length);
  let sn = 0, cs = 0;
  for (let i = 0; i < a.length; i++) {
    const ax = a[i].x - ca.x, ay = a[i].y - ca.y, bx = b[i].x - cb.x, by = b[i].y - cb.y;
    sn += bx * ay - by * ax; cs += bx * ax + by * ay;
  }
  const th = Math.atan2(sn, cs);
  const R = new THREE.Matrix4().makeRotationZ(th);
  const t = ca.clone().sub(cb.clone().applyMatrix4(R));
  const D = new THREE.Matrix4().makeTranslation(t.x, t.y, t.z).multiply(R);
  snapshot(); setLayerT(B, D.clone().multiply(layerT(B)));
  const err = b.map((v, i) => v.clone().applyMatrix4(D).distanceTo(a[i]));
  $('#alignRes').textContent = `점 짝 ${a.length}개: ${THREE.MathUtils.radToDeg(th).toFixed(2)}° 회전, ${t.length().toFixed(2)} m 이동\n짝 오차 평균 ${(err.reduce((s, e) => s + e, 0) / err.length * 100).toFixed(1)} cm, 최대 ${(Math.max(...err) * 100).toFixed(1)} cm → 이어서 ICP 정밀 맞춤 권장`;
  endPairs(); refreshCrops(); showXf();
}

// ------------------------------------------------------------------ ICP / global (server)
async function serverAlign(kind) {
  const A = refLayer(), B = sel?.type === 'layer' ? sel.ref : null;
  if (!A || !B || A === B) return msg('기준과 다른 레이어를 목록에서 선택하세요 (선택한 레이어가 움직입니다)');
  const btns = ['#icpBtn', '#globalBtn', '#pairBtn'].map((s) => $(s)); btns.forEach((b) => (b.disabled = true));
  msg(kind === 'icp' ? `ICP 맞춤 중: <b>${esc(B.name)}</b> → ${esc(A.name)}` : `자동 대략 맞춤 중 (특징점, 수십 초): <b>${esc(B.name)}</b>`);
  try {
    const r = await fetch(`/api/edit/${kind}`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ref: A.src, ref_T: layerT(A).elements, mov: B.src, mov_T: layerT(B).elements,
        max_dist: Number($('#icpDist').value), yaw_only: $('#yawOnly').checked,
        // 11-06: align what is left after the drag-deletes and the boxes (the overlap only, if cut down to it)
        ...($('#icpCut').checked ? { ref_cuts: A.cuts, mov_cuts: B.cuts, ref_crops: cropsOf(A), mov_crops: cropsOf(B) } : {}) }) });
    if (!r.ok) throw new Error(await r.text());
    const j = await r.json();
    snapshot(); setLayerT(B, new THREE.Matrix4().fromArray(j.T)); refreshCrops(); showXf();
    const good = j.fitness > 0.3;
    const cut = $('#icpCut').checked && (A.cuts.length || B.cuts.length || cropsOf(A).length || cropsOf(B).length);
    $('#alignRes').textContent = `${kind === 'icp' ? 'ICP' : '자동 대략'}${cut ? ' (지우고 자른 결과 기준)' : ''}: ${j.turned_deg.toFixed(2)}° 회전, ${j.moved_m.toFixed(2)} m 이동 (${j.sec}s)\n겹침 비율 ${(j.fitness * 100).toFixed(0)}%, 겹친 점 오차 ${(j.rmse * 100).toFixed(1)} cm${good ? '' : '\n겹침이 적음: 결과가 틀렸을 수 있습니다. 「레이어 색」으로 확인하고, 아니면 되돌리기'}`;
    msg('맞춤 적용됨. 마음에 안 들면 「되돌리기」(Ctrl+Z)');
  } catch (e) { msg('맞춤 실패: ' + esc(e.message).slice(0, 300)); }
  btns.forEach((b) => (b.disabled = false));
}
function cropsOf(L) {   // the boxes that act on L, in world coordinates
  return boxes.filter((b) => b.targets === 'all' || b.targets.includes(L.uid))
    .map((b) => (b.mesh.updateMatrixWorld(true), { mode: b.mode, M: b.mesh.matrixWorld.elements, targets: 'all' }));
}
$('#icpBtn').onclick = () => serverAlign('icp');
$('#globalBtn').onclick = () => serverAlign('global');

// ------------------------------------------------------------------ undo
const hist = [];
function snapshot() {
  hist.push({ layers: layers.map((L) => [L, layerT(L), L.cuts.slice(), L.name]),
    boxes: boxes.map((b) => ({ b, mode: b.mode, targets: b.targets === 'all' ? 'all' : [...b.targets], M: new THREE.Matrix4().compose(b.mesh.position, b.mesh.quaternion, b.mesh.scale) })) });
  if (hist.length > 60) hist.shift();
}
function undo() {
  const s = hist.pop(); if (!s) return msg('되돌릴 것이 없습니다');
  for (const [L, T, cuts, name] of s.layers) {
    if (!layers.includes(L)) continue;
    setLayerT(L, T); L.name = name;
    if (cuts.length !== L.cuts.length || cuts.some((c, i) => c !== L.cuts[i])) { L.cuts = cuts; recomputeCuts(L); }
  }
  for (const b of [...boxes]) if (!s.boxes.some((x) => x.b === b)) { scene.remove(b.mesh); boxes.splice(boxes.indexOf(b), 1); }
  for (const x of s.boxes) {
    if (!boxes.includes(x.b)) { boxes.push(x.b); scene.add(x.b.mesh); }
    x.b.mode = x.mode; x.b.targets = x.targets; x.M.decompose(x.b.mesh.position, x.b.mesh.quaternion, x.b.mesh.scale);
    const c = x.mode === 'keep' ? 0x3fb950 : 0xf85149; x.b.mesh.material.color.set(c); x.b.mesh.children[0].material.color.set(c);
  }
  if (sel && !layers.includes(sel.ref) && !boxes.includes(sel.ref)) select(null);
  refreshCrops(); renderLayers(); renderBoxes(); showXf(); msg('되돌림');
}
$('#undoBtn').onclick = undo;

addEventListener('keydown', (e) => {
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT') return;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); return undo(); }
  const k = e.key.toLowerCase();
  if (k === 'w') setMode('translate'); else if (k === 'e') setMode('rotate'); else if (k === 'r') setMode('scale');
  else if (k === 't') $('#tintBtn').click(); else if (k === 'f') fitAll();
  else if (k === 'l') return setLasso(!lasso.on);
  else if (k === 'escape') { if (lasso.on) return setLasso(false); if (pair.on) endPairs(); else select(null); }
  else if (k === 'delete' && sel) sel.type === 'box' ? removeBox(sel.ref) : removeLayer(sel.ref);
  const o = sel ? (sel.type === 'layer' ? sel.ref.pivot : sel.ref.mesh) : null;
  if (!o) return;
  const m = e.shiftKey ? 10 : 1, st = 0.05 * m;
  const fwd = new THREE.Vector3(); camera.getWorldDirection(fwd); fwd.z = 0; fwd.normalize();
  const right = new THREE.Vector3().crossVectors(fwd, Z);
  const mv = { arrowup: fwd, arrowdown: fwd.clone().negate(), arrowright: right, arrowleft: right.clone().negate(),
    pageup: Z, pagedown: Z.clone().negate() }[k];
  const rot = { '[': 1, ']': -1 }[e.key];
  if (!mv && !rot) return;
  e.preventDefault();
  if (!e.repeat) snapshot();
  if (mv) o.position.addScaledVector(mv, st);
  else o.rotateOnWorldAxis(Z, THREE.MathUtils.degToRad(0.5 * m * rot));
  o.updateMatrixWorld(true); refreshCrops(); showXf();
});

// ------------------------------------------------------------------ catalog, edits, save
let CAT = { projects: [], edits: [] };
async function loadCatalog() {
  CAT = await (await fetch('/api/edit/catalog')).json();
  if (CAT.publish === false) {   // shared package on another PC: no NAS viewer
    const p = $('#savePub'); p.checked = false; p.closest('.row').style.display = 'none';
  }
  renderCatalog(); renderEdits();
}
function renderCatalog() {
  const q = $('#q').value.trim().toLowerCase();
  const el = $('#catalog'); el.innerHTML = '';
  const ps = CAT.projects.filter((p) => !q || p.name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q));
  if (!ps.length) el.textContent = '없음';
  for (const p of ps) {
    const d = document.createElement('div'); d.className = 'proj';
    d.innerHTML = `<div class="pn"><span title="${esc(p.id)}"><span class="pnm">${esc(p.name)}</span><span class="ren" data-a="ren" title="촬영 이름 바꾸기 (P3D 뷰어 제목에도 반영)" style="cursor:pointer;color:var(--dim);margin-left:3px">✎</span></span><span>${assetTags(p.assets)}${p.bad ? '<span class="tag">실패 촬영</span>' : ''}</span></div><div class="ks"></div>`;
    d.querySelector('[data-a=ren]').onclick = () => renameInline(d.querySelector('.pnm'), p.name, (v) => (v ? renameItem('project', p.id, v) : renderCatalog()));
    for (const c of p.clouds) {
      const b = document.createElement('button'); b.className = 'ghost sm';
      b.textContent = `+ ${c.label}`;
      b.title = `${c.src}\n${c.mb} MB · ${c.when}`;
      b.onclick = () => addLayer({ name: `${p.name}${c.kind === 'slam' ? ' (SLAM)' : c.kind === 'colored' ? ' (LAS)' : ''}`, project: p.id, src: c.src,
        assets: p.assets });   // PCD, LAS and SLAM cloud of a capture share its mesh/GS frame
      d.querySelector('.ks').appendChild(b);
    }
    el.appendChild(d);
  }
  renderFiles();
}
function renderFiles() {   // files added by path, with their names (<edits>/_files.json)
  const el = $('#files'); el.innerHTML = '';
  const fs = CAT.files || [];
  if (!fs.length) return;
  el.innerHTML = '<div class="muted" style="margin-top:4px">직접 추가한 파일</div>';
  for (const f of fs) {
    const d = document.createElement('div'); d.className = 'item';
    d.innerHTML = `<span class="nm" title="${esc(f.src)}"><span class="fnm">${esc(f.name)}</span><span class="ren" data-a="ren" title="이름 바꾸기">✎</span><br><span class="meta">${f.exists ? `${f.mb} MB` : '파일 없음'}</span></span>
      <button class="ghost sm" data-a="add" ${f.exists ? '' : 'disabled'}>+</button><button class="ghost sm" data-a="forget" title="목록에서만 빼기 (파일은 그대로)">✕</button>`;
    d.onclick = (e) => {
      const a = e.target.dataset?.a;
      if (a === 'ren') renameInline(d.querySelector('.fnm'), f.name, (v) => (v ? renameItem('file', f.src, v) : renderFiles()));
      else if (a === 'add') addLayer({ name: f.name, project: '', src: f.src, assets: f.assets });
      else if (a === 'forget') fetch('/api/edit/forget', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ src: f.src }) }).then(loadCatalog);
    };
    el.appendChild(d);
  }
}
async function renameItem(kind, id, name) {
  const r = await fetch('/api/edit/rename', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind, id, name }) });
  if (!r.ok) return msg('이름 바꾸기 실패: ' + esc(await r.text()).slice(0, 200));
  const j = await r.json();
  msg(`이름을 <b>${esc(name)}</b>(으)로 바꿨습니다${j.viewer ? ' · P3D 뷰어 제목도 곧 바뀝니다' : ''}`);
  loadCatalog();
}
$('#q').oninput = renderCatalog;
function renderEdits() {
  const el = $('#edits');
  if (!CAT.edits.length) { el.textContent = '아직 없음'; return; }
  el.innerHTML = '';
  for (const e of CAT.edits.slice().reverse()) {
    const d = document.createElement('div'); d.className = 'item';
    const st = { published: 'NAS 게시됨', saved: '로컬 저장됨', saving: '저장 중' }[e.status] || e.status || '';
    d.innerHTML = `<span class="nm" title="${esc(e.src || '')}"><span class="enm">${esc(e.name)}</span><span class="ren" data-a="ren" title="이름 바꾸기">✎</span><br><span class="meta">${esc(e.id)} · ${(e.count || 0).toLocaleString()}점 · ${esc(st)}</span>${assetTags(e.assets)}</span>
      <button class="ghost sm" data-a="open" title="이 편집의 레이어·상자를 다시 열어 고치기">열기</button>
      <button class="ghost sm" data-a="add" title="합친 결과를 한 레이어로 추가" ${e.src ? '' : 'disabled'}>+레이어</button>
      ${CAT.publish === false ? '' : `<button class="ghost sm" data-a="pub" title="NAS 뷰어(Delta Hub)에 올리기" ${e.src && e.status !== 'published' ? '' : 'disabled'}>NAS 게시</button>`}`;
    d.onclick = (ev) => {
      const a = ev.target.dataset?.a;
      if (a === 'ren') renameInline(d.querySelector('.enm'), e.name, (v) => (v ? renameItem('edit', e.id, v) : renderEdits()));
      else if (a === 'open') openEdit(e.id);
      else if (a === 'add') addLayer({ name: e.name, project: e.id, src: e.src, assets: e.assets });
      else if (a === 'pub') publishEdit(e, ev.target);
    };
    el.appendChild(d);
  }
}
async function openEdit(eid) {
  const e = await (await fetch(`/api/edit/get/${eid}`)).json();
  if (layers.length && !confirmClear()) return;
  for (const L of [...layers]) { scene.remove(L.pivot); L.pts.geometry.dispose(); L.mat.dispose(); }
  layers.length = 0; for (const b of boxes) scene.remove(b.mesh); boxes.length = 0; hist.length = 0; select(null);
  const uids = [];
  for (const L of e.layers) {
    const p = CAT.projects.find((q) => q.id === L.project) || CAT.edits.find((q) => q.id === L.project);
    const N = await addLayer({ name: L.name, project: L.project, src: L.src, assets: p?.assets }, new THREE.Matrix4().fromArray(L.T));
    if (N && L.cuts?.length) { N.cuts = L.cuts; recomputeCuts(N); }
    uids.push(N?.uid);
  }
  renderLayers();
  for (const c of e.crops || []) {
    const b = addBox(c.mode);
    new THREE.Matrix4().fromArray(c.M).decompose(b.mesh.position, b.mesh.quaternion, b.mesh.scale);
    b.targets = c.targets === 'all' ? 'all' : c.targets.map((k) => uids[k]).filter(Boolean);
  }
  hist.length = 0; refreshCrops(); renderLayers(); renderBoxes(); fitAll();
  currentEid = eid; $('#saveName').value = e.name; $('#overBtn').style.display = '';
  msg(`편집 <b>${esc(e.name)}</b> 열림`);
}
function confirmClear() {   // no browser dialogs (they block automation): a second click within 4 s confirms
  const now = Date.now();
  if (confirmClear.at && now - confirmClear.at < 4000) { confirmClear.at = 0; return true; }
  confirmClear.at = now; msg('지금 레이어를 모두 닫고 엽니다. 한 번 더 누르면 진행'); return false;
}
async function save(over) {
  if (!layers.length) return msg('저장할 레이어가 없습니다');
  const name = $('#saveName').value.trim();
  if (!name) { $('#saveName').focus(); return msg('프로젝트 이름을 넣으세요'); }
  const idx = new Map(layers.map((L, k) => [L.uid, k]));
  const body = {
    name, voxel: Number($('#saveVoxel').value), eid: over ? currentEid : null, publish: $('#savePub').checked,
    assets: $('#saveAssets').checked,
    layers: layers.map((L) => ({ name: L.name, project: L.project, src: L.src, T: layerT(L).elements, cuts: L.cuts })),
    crops: boxes.map((b) => (b.mesh.updateMatrixWorld(true), { mode: b.mode, M: b.mesh.matrixWorld.elements,
      targets: b.targets === 'all' ? 'all' : b.targets.map((u) => idx.get(u)).filter((k) => k !== undefined) })),
  };
  if (layers.some((L) => !L.visible)) msg('숨긴 레이어도 함께 저장됩니다 (빼려면 ✕로 지우세요)');
  $('#saveBtn').disabled = $('#overBtn').disabled = true;
  try {
    const r = await fetch('/api/edit/save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) throw new Error(await r.text());
    const { id } = await r.json(); currentEid = id; $('#overBtn').style.display = '';
    for (;;) {
      const s = await (await fetch(`/api/edit/status/${id}`)).json();
      $('#saveRes').textContent = `${id}\n${s.stage}${s.count ? `\n${s.count.toLocaleString()}점` : ''}`;
      if (s.done) { msg(s.error ? `<b>저장 실패</b>: ${esc(s.stage)}` : `<b>${esc(name)}</b> ${esc(s.stage)}`); break; }
      await new Promise((ok) => setTimeout(ok, 2000));
    }
    loadCatalog();
  } catch (e) { msg('저장 실패: ' + esc(e.message).slice(0, 300)); }
  $('#saveBtn').disabled = $('#overBtn').disabled = false;
}
$('#saveBtn').onclick = () => save(false);
async function publishEdit(e, btn) {   // two clicks within 4 s: publishing puts it on the team share
  const now = Date.now();
  if (!(publishEdit.at && publishEdit.id === e.id && now - publishEdit.at < 4000)) {
    publishEdit.at = now; publishEdit.id = e.id;
    return msg(`<b>${esc(e.name)}</b>을(를) 팀 NAS 뷰어에 올립니다. 4초 안에 「NAS 게시」를 한 번 더 누르면 진행`);
  }
  publishEdit.at = 0; btn.disabled = true;
  const r = await fetch(`/api/edit/publish/${e.id}`, { method: 'POST' });
  if (!r.ok) { btn.disabled = false; return msg('게시 실패: ' + esc(await r.text()).slice(0, 200)); }
  for (;;) {
    const s = await (await fetch(`/api/edit/status/${e.id}`)).json();
    msg(`<b>${esc(e.name)}</b> ${esc(s.stage)}`);
    if (s.done) break;
    await new Promise((ok) => setTimeout(ok, 3000));
  }
  loadCatalog();
}
$('#pathAdd').onclick = async () => {
  const p = $('#pathIn').value.trim().replace(/^"|"$/g, ''); if (!p) return;
  const r = await fetch('/api/edit/probe?src=' + encodeURIComponent(p));
  if (!r.ok) return msg(esc((await r.json().catch(() => ({}))).detail || '파일을 못 찾았습니다'));
  const j = await r.json();
  addLayer({ name: j.name, project: '', src: j.src, assets: j.assets });
};
$('#pathIn').onkeydown = (e) => { if (e.key === 'Enter') $('#pathAdd').click(); };
$('#overBtn').onclick = () => save(true);

loadCatalog().then(() => {
  msg('왼쪽에서 점군을 추가하세요. 첫 레이어가 기준, 나머지를 선택해서 맞춥니다.');
  const pre = new URLSearchParams(location.search).get('add');   // ?add=SN_x,SN_y : open these projects' best cloud
  if (pre) (async () => {
    for (const id of pre.split(',')) {
      const p = CAT.projects.find((q) => q.id === id); if (!p) continue;
      const c = p.clouds[0];
      await addLayer({ name: `${p.name}${c.kind === 'slam' ? ' (SLAM)' : c.kind === 'colored' ? ' (LAS)' : ''}`, project: p.id, src: c.src,
        assets: p.assets });
    }
    fitAll();
  })();
}).catch((e) => msg('목록을 못 읽었습니다: ' + esc(e.message)));
