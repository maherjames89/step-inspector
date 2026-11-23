import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { marked } from "marked";
import DOMPurify from "dompurify";
import { createTree } from "./tree.js?v=17";

const $ = (id) => document.getElementById(id);
const messages = $("messages");

function addMsg(text, cls) {
  const el = document.createElement("div");
  el.className = `msg ${cls}`;
  el.textContent = text;
  messages.appendChild(el);
  messages.scrollTop = messages.scrollHeight;
  return el;
}

// ---------- Three.js viewer ----------
const viewerEl = $("viewer");
const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
renderer.setPixelRatio(window.devicePixelRatio);
viewerEl.appendChild(renderer.domElement);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 1e6);
camera.up.set(0, 0, 1); // CAD convention: Z up
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;

scene.add(new THREE.HemisphereLight(0xffffff, 0x666666, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.4);
scene.add(sun);

// ---------- Model state ----------
let model = null;               // THREE.Group with everything
let baseMaterial = null;
let modelData = null;           // upload response
const faceMeshes = new Map();   // face ID -> mesh
const faceSolid = new Map();    // face ID -> solid ID
const solidLines = new Map();   // solid ID -> LineSegments of its B-rep edges
const edgePoints = new Map();   // edge ID -> flat [x,y,z,...] polyline
const hiddenSolids = new Set();

// Selection: individual faces, or whole solids (from the tree or double-click).
const selection = new Map();    // face ID -> info from /api/faces (or null while loading)
const selectedSolids = new Set();
let hoverFaces = new Set();
let hoverEdgeLine = null;

const selectMaterial = new THREE.MeshStandardMaterial({
  color: "#ffd21f", emissive: "#ffd21f", emissiveIntensity: 0.55, metalness: 0, roughness: 0.4, side: THREE.DoubleSide,
});
const hoverMaterial = new THREE.MeshStandardMaterial({
  color: "#5ab0ff", emissive: "#5ab0ff", emissiveIntensity: 0.45, metalness: 0, roughness: 0.4, side: THREE.DoubleSide,
});

// A face's look, strongest first: a face you clicked > hovered in the tree > highlighted by
// Claude > part of a selected solid > see-through (blocking a focus target) > plain.
// Claude's highlights beat solid selection, so "show me the hole in this part" stays visible.
function applyMaterial(mesh) {
  const id = mesh.userData.faceId;
  const sid = faceSolid.get(id);
  if (selection.has(id)) mesh.material = selectMaterial;
  else if (hoverFaces.has(id)) mesh.material = hoverMaterial;
  else if (mesh.userData.hl) mesh.material = mesh.userData.hl;
  else if (selectedSolids.has(sid)) mesh.material = selectMaterial;
  else if (ghostSolids.has(sid)) mesh.material = ghostMaterial;
  else mesh.material = baseMaterial;
}
function applyAll() {
  for (const m of faceMeshes.values()) applyMaterial(m);
}

// ---------- Highlighting (driven by Claude's highlight_faces tool calls) ----------
const PALETTE = ["#e8772e", "#2f7fd8", "#3aa35b", "#9b59d0", "#e0b52a"];
let highlightCount = 0;
let turnHasHighlighted = false;

function clearHighlights() {
  if (ghostSolids.size) setGhosts([]);
  for (const m of faceMeshes.values()) { m.userData.hl = null; applyMaterial(m); }
  highlightCount = 0;
  $("legend").innerHTML = "";
  $("legend").hidden = true;
}

// opts.color overrides the next palette color; opts.count/unit change the legend count (default: faces).
function highlightFaces(faceIds, label, opts = {}) {
  const color = opts.color || PALETTE[highlightCount++ % PALETTE.length];
  const mat = new THREE.MeshStandardMaterial({
    color, emissive: color, emissiveIntensity: 0.35, metalness: 0.1, roughness: 0.5, side: THREE.DoubleSide,
  });
  let found = 0;
  for (const id of faceIds) {
    const m = faceMeshes.get(id);
    if (m) { m.userData.hl = mat; applyMaterial(m); found++; }
  }
  const row = document.createElement("div");
  row.className = "legend-row";
  row.innerHTML = `<span class="swatch"></span><span class="label"></span>`;
  row.querySelector(".swatch").style.background = color;
  row.querySelector(".label").textContent = `${label || "Highlighted"} (${opts.count ?? found}${opts.unit ? " " + opts.unit : ""})`;
  $("legend").appendChild(row);
  if (!$("legend").querySelector(".clear")) {
    const btn = document.createElement("button");
    btn.className = "clear";
    btn.textContent = "Clear";
    btn.onclick = clearHighlights;
    $("legend").prepend(btn);
  }
  $("legend").hidden = false;
}

// ---------- Visibility ----------
function setSolidsHidden(ids, hidden) {
  for (const id of ids) hidden ? hiddenSolids.add(id) : hiddenSolids.delete(id);
  applyVisibility();
}
function showAll() {
  hiddenSolids.clear();
  applyVisibility();
}
function isolate(ids) {
  const keep = new Set(ids);
  hiddenSolids.clear();
  for (const s of modelData?.solids || []) if (!keep.has(s.id)) hiddenSolids.add(s.id);
  applyVisibility();
}
function applyVisibility() {
  for (const [fid, mesh] of faceMeshes) mesh.visible = !hiddenSolids.has(faceSolid.get(fid));
  for (const [sid, lines] of solidLines) lines.visible = !hiddenSolids.has(sid) && !ghostSolids.has(sid);
  $("showAll").hidden = hiddenSolids.size === 0;
  updateStats();
  tree.refresh();
}
function hiddenState(solidIds) {
  if (!solidIds.length) return "visible";
  let hidden = 0;
  for (const id of solidIds) if (hiddenSolids.has(id)) hidden++;
  return hidden === 0 ? "visible" : hidden === solidIds.length ? "hidden" : "partial";
}

// ---------- Tree ----------
const tree = createTree($("treeBody"), {
  onHover(t) {
    setHover(t);
  },
  onClick(t, e) {
    if (t.kind === "solid" || t.kind === "assembly") {
      const ids = t.solidIds;
      if (e.shiftKey) {
        const allIn = ids.every((id) => selectedSolids.has(id));
        for (const id of ids) allIn ? selectedSolids.delete(id) : selectedSolids.add(id);
        setSelection([...selection.keys()]);
      } else {
        const same = ids.length === selectedSolids.size && ids.every((id) => selectedSolids.has(id)) && !selection.size;
        selectedSolids.clear();
        if (!same) ids.forEach((id) => selectedSolids.add(id));
        setSelection([]);
      }
    } else if (t.kind === "face") {
      if (!e.shiftKey) selectedSolids.clear();
      toggleFaceSelection(t.id, e.shiftKey);
    }
  },
  onToggle(t) {
    const state = hiddenState(t.solidIds);
    setSolidsHidden(t.solidIds, state !== "hidden");
  },
  hiddenState,
  isSelected(t) {
    if (t.kind === "face") return selection.has(t.id);
    if (t.kind === "solid") return selectedSolids.has(t.id);
    return false;
  },
  fetchEdges: (ids) => fetch(`/api/edges?ids=${ids.join(",")}`).then((r) => r.json()),
});

$("showAll").onclick = showAll;
// Collapse the tree to a thin strip; remember the choice for next visit (best effort).
function setTreeCollapsed(collapsed) {
  $("tree").classList.toggle("collapsed", collapsed);
  try { localStorage.setItem("treeCollapsed", collapsed ? "1" : "0"); } catch {}
}
$("treeCollapse").onclick = () => setTreeCollapsed(true);
$("treeExpand").onclick = () => setTreeCollapsed(false);
try { if (localStorage.getItem("treeCollapsed") === "1") $("tree").classList.add("collapsed"); } catch {}

function setHover(t) {
  const before = hoverFaces;
  hoverFaces = new Set();
  if (hoverEdgeLine) { scene.remove(hoverEdgeLine); hoverEdgeLine.geometry.dispose(); hoverEdgeLine = null; }
  if (t) {
    if (t.faceIds) t.faceIds.forEach((id) => hoverFaces.add(id));
    else if (t.solidIds.length) {
      const ids = new Set(t.solidIds);
      for (const [fid, sid] of faceSolid) if (ids.has(sid)) hoverFaces.add(fid);
    }
    if (t.edgeIds) {
      const pos = [];
      for (const id of t.edgeIds) pushSegments(pos, edgePoints.get(id));
      if (pos.length) {
        const g = new THREE.BufferGeometry();
        g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
        hoverEdgeLine = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: "#5ab0ff", depthTest: false }));
        hoverEdgeLine.renderOrder = 10;
        scene.add(hoverEdgeLine);
      }
    }
  }
  for (const id of new Set([...before, ...hoverFaces])) {
    const m = faceMeshes.get(id);
    if (m) applyMaterial(m);
  }
}

function pushSegments(out, pts) {
  if (!pts) return;
  for (let i = 0; i + 5 < pts.length; i += 3) out.push(pts[i], pts[i + 1], pts[i + 2], pts[i + 3], pts[i + 4], pts[i + 5]);
}

// ---------- Picking in the viewer: click a face, shift-click to add, double-click selects its solid ----------
const raycaster = new THREE.Raycaster();
let downAt = null;

function pick(e) {
  const r = renderer.domElement.getBoundingClientRect();
  const ndc = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  raycaster.setFromCamera(ndc, camera);
  // Ghosted (see-through) parts don't catch clicks, so you can pick what's behind them.
  const visible = [...faceMeshes.values()].filter((m) => m.visible && !ghostSolids.has(faceSolid.get(m.userData.faceId)));
  return raycaster.intersectObjects(visible, false)[0]?.object.userData.faceId;
}

renderer.domElement.addEventListener("pointerdown", (e) => { downAt = [e.clientX, e.clientY]; });
renderer.domElement.addEventListener("pointerup", (e) => {
  if (!downAt || e.button !== 0) return;
  const moved = Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]);
  downAt = null;
  if (moved > 4 || !model) return; // a drag is a rotate, not a pick
  const id = pick(e);
  if (!e.shiftKey) {
    selectedSolids.clear();
    const keepOnly = id && selection.size === 1 && selection.has(id) ? null : id; // click again to deselect
    setSelection(keepOnly ? [keepOnly] : []);
  } else if (id) {
    toggleFaceSelection(id, true);
  }
  if (id) tree.reveal(faceSolid.get(id));
});
renderer.domElement.addEventListener("dblclick", (e) => {
  const id = pick(e);
  if (!id) return;
  const sid = faceSolid.get(id);
  if (!e.shiftKey) selectedSolids.clear();
  selectedSolids.add(sid);
  setSelection([]);
  tree.reveal(sid);
});
window.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && (selection.size || selectedSolids.size)) {
    selectedSolids.clear();
    setSelection([]);
  }
});

function toggleFaceSelection(id, additive) {
  if (!additive) return setSelection(selection.size === 1 && selection.has(id) ? [] : [id]);
  setSelection(selection.has(id) ? [...selection.keys()].filter((x) => x !== id) : [...selection.keys(), id]);
}

function setSelection(ids) {
  const next = new Map(ids.map((id) => [id, selection.get(id) ?? null]));
  selection.clear();
  for (const [k, v] of next) selection.set(k, v);
  applyAll();
  renderChips();
  tree.refresh();
  const missing = ids.filter((id) => !selection.get(id));
  if (missing.length) {
    fetch(`/api/faces?ids=${missing.join(",")}`).then((r) => r.json()).then((infos) => {
      for (const info of infos) if (selection.has(info.face_id)) selection.set(info.face_id, info);
      renderChips();
    });
  }
}

const solidById = (id) => modelData?.solids[id - 1];

function describeFace(id, info) {
  if (!info) return `Face ${id}`;
  let s = `Face ${id} · ${info.type}`;
  if (info.diameter) s += ` Ø${+info.diameter.toFixed(2)}`;
  return s;
}
const describeSolid = (id) => `${solidById(id)?.name || "Solid"} (solid ${id})`;

function renderChips() {
  const box = $("chips");
  box.innerHTML = "";
  const addChip = (text, title, onRemove) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.title = title;
    chip.innerHTML = `<span class="t"></span><button aria-label="Remove">×</button>`;
    chip.querySelector(".t").textContent = text;
    chip.querySelector("button").onclick = onRemove;
    box.appendChild(chip);
  };
  const solids = [...selectedSolids];
  if (solids.length > 6) {
    addChip(`${solids.length} solids`, solids.map(describeSolid).join(", "), () => { selectedSolids.clear(); setSelection([...selection.keys()]); });
  } else {
    for (const id of solids) {
      addChip(describeSolid(id), "", () => { selectedSolids.delete(id); setSelection([...selection.keys()]); });
    }
  }
  for (const [id, info] of selection) {
    addChip(describeFace(id, info), info ? `area ${info.area} mm²` : "", () => setSelection([...selection.keys()].filter((x) => x !== id)));
  }
  const n = selection.size + selectedSolids.size;
  box.hidden = n === 0;
  $("input").placeholder = n ? "Ask about the selection…" : "Ask about the part…";
}

let modelRadius = 0; // bounding-sphere radius of the loaded model

// Camera distance at which a sphere of radius r just fits, both across and up/down,
// at the current aspect (the field of view is vertical, so narrow windows need more distance).
function fitDistance(r) {
  const vfov = THREE.MathUtils.degToRad(camera.fov);
  const hfov = 2 * Math.atan(Math.tan(vfov / 2) * camera.aspect);
  return r / Math.sin(Math.min(vfov, hfov) / 2);
}

function resize() {
  const { clientWidth: w, clientHeight: h } = viewerEl;
  if (!w || !h) return;
  // Keep the part framed the same way after a resize: remember the zoom relative to a full
  // fit at the old size, and re-apply it at the new size (the user's own zoom is preserved).
  const zoom = modelRadius ? camera.position.distanceTo(controls.target) / fitDistance(modelRadius) : 0;
  renderer.setSize(w, h);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  if (zoom) {
    const dir = camera.position.clone().sub(controls.target).normalize();
    camera.position.copy(controls.target).addScaledVector(dir, zoom * fitDistance(modelRadius));
  }
}
new ResizeObserver(resize).observe(viewerEl);

// Smooth camera moves (focus tool): position and orbit target ease to their goals.
let camTween = null;
const ghostSolids = new Set();          // solids made see-through because they block a focus target
const ghostMaterial = new THREE.MeshStandardMaterial({
  color: 0xb8bcc4, transparent: true, opacity: 0.12, depthWrite: false, side: THREE.DoubleSide,
});

function setGhosts(ids) {
  const changed = new Set([...ghostSolids, ...ids]);
  ghostSolids.clear();
  ids.forEach((id) => ghostSolids.add(id));
  for (const [fid, mesh] of faceMeshes) if (changed.has(faceSolid.get(fid))) applyMaterial(mesh);
  for (const [sid, lines] of solidLines) lines.visible = !hiddenSolids.has(sid) && !ghostSolids.has(sid);
}

// Up to n sample points spread over the target faces (from the viewer's own mesh).
function samplePoints(faceIds, n = 24) {
  const pts = [];
  for (const id of faceIds) {
    const pos = faceMeshes.get(id)?.geometry.getAttribute("position");
    if (!pos) continue;
    const step = Math.max(1, Math.floor(pos.count / Math.ceil(n / faceIds.length)));
    for (let i = 0; i < pos.count; i += step) pts.push(new THREE.Vector3().fromBufferAttribute(pos, i));
  }
  return pts;
}

// For a camera position, which solids sit in front of the sample points? Returns the count of
// rays blocked by the target's own solids (can't be ghosted) and the set of other blockers.
function blockers(from, pts, targetFaces, targetSolids, visible) {
  let selfBlocked = 0;
  const others = new Set();
  for (const p of pts) {
    const toP = p.clone().sub(from);
    const len = toP.length();
    raycaster.set(from, toP.normalize());
    raycaster.far = len - Math.max(len * 1e-3, 1e-4);
    for (const hit of raycaster.intersectObjects(visible, false)) {
      const fid = hit.object.userData.faceId;
      if (targetFaces.has(fid)) break;
      const sid = faceSolid.get(fid);
      if (targetSolids.has(sid)) { selfBlocked++; break; }
      others.add(sid);
    }
  }
  raycaster.far = Infinity;
  return { selfBlocked, others };
}

// Candidate view directions (target -> camera), most natural first. Holes and bosses: tilted
// about 35 degrees off their axis (looking straight in shows only the fastener filling it).
function candidateDirections(axis) {
  const current = camera.position.clone().sub(controls.target).normalize();
  const dirs = [];
  if (axis) {
    const a = new THREE.Vector3(...axis).normalize();
    const u = new THREE.Vector3().crossVectors(a, Math.abs(a.z) < 0.9 ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1, 0, 0)).normalize();
    const v = new THREE.Vector3().crossVectors(a, u);
    for (const side of [a, a.clone().negate()]) {
      for (let k = 0; k < 8; k++) {
        const t = (k / 8) * 2 * Math.PI;
        const off = u.clone().multiplyScalar(Math.cos(t)).addScaledVector(v, Math.sin(t));
        dirs.push(side.clone().multiplyScalar(Math.cos(0.6)).addScaledVector(off, Math.sin(0.6)).normalize());
      }
    }
  } else {
    dirs.push(current);
    for (const x of [-1, 0, 1]) for (const y of [-1, 0, 1]) for (const z of [-1, 0, 1]) {
      if (x || y || z) dirs.push(new THREE.Vector3(x, y, z).normalize());
    }
  }
  return dirs.sort((p, q) => q.dot(current) - p.dot(current));
}

function focusOn(center, radius, padding = 1.5, faceIds = null, axis = null) {
  // Very small or point-like targets still get a sensible view.
  const r = Math.max(radius, modelRadius * 0.01, 1e-3);
  const target = new THREE.Vector3(...center);
  const dist = fitDistance(r) * padding;
  let dir = camera.position.clone().sub(controls.target).normalize();
  let ghosts = [];
  if (faceIds?.length) {
    const targetFaces = new Set(faceIds);
    const targetSolids = new Set(faceIds.map((f) => faceSolid.get(f)));
    const visible = [...faceMeshes.values()].filter((m) => m.visible);
    const pts = samplePoints(faceIds);
    // Pick the direction where the target's own part hides the least of it, then the one that
    // needs the fewest other parts ghosted (ties: closest to the current view, since the
    // candidates come sorted that way). Then ghost every other part still in the way.
    let best = null;
    for (const d of candidateDirections(axis)) {
      const b = blockers(target.clone().addScaledVector(d, dist), pts, targetFaces, targetSolids, visible);
      const score = b.selfBlocked * 1000 + b.others.size;
      if (!best || score < best.score) best = { d, b, score };
      if (score === 0) break;
    }
    dir = best.d;
    ghosts = [...best.b.others];
  }
  setGhosts(ghosts);
  camTween = {
    t0: performance.now(), dur: 600,
    fromPos: camera.position.clone(), toPos: target.clone().addScaledVector(dir, dist),
    fromTarget: controls.target.clone(), toTarget: target,
  };
}

(function loop() {
  requestAnimationFrame(loop);
  if (camTween) {
    const k = Math.min((performance.now() - camTween.t0) / camTween.dur, 1);
    const e = k < 0.5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2;   // ease in-out
    camera.position.lerpVectors(camTween.fromPos, camTween.toPos, e);
    controls.target.lerpVectors(camTween.fromTarget, camTween.toTarget, e);
    if (k === 1) camTween = null;
  }
  controls.update();
  // Near plane follows the zoom so close-ups of small features on big models aren't clipped.
  if (modelRadius) {
    const near = Math.max(camera.position.distanceTo(controls.target) / 100, modelRadius / 1e5);
    if (Math.abs(near - camera.near) > near * 0.05) {
      camera.near = near;
      camera.updateProjectionMatrix();
    }
  }
  sun.position.copy(camera.position);
  renderer.render(scene, camera);
})();

function updateStats() {
  if (!modelData) return;
  const sz = modelData.bbox.max.map((v, i) => (v - modelData.bbox.min[i]).toFixed(2));
  const hidden = hiddenSolids.size ? ` (${hiddenSolids.size} hidden)` : "";
  $("stats").textContent = `${modelData.solidCount} solid(s)${hidden} · ${modelData.faceCount} faces · ${sz.join(" × ")}`;
  $("stats").hidden = false;
}

function showModel(data) {
  if (model) {
    model.traverse((o) => o.geometry?.dispose());
    scene.remove(model);
  }
  modelData = data;
  model = new THREE.Group();
  faceMeshes.clear();
  faceSolid.clear();
  solidLines.clear();
  edgePoints.clear();
  hiddenSolids.clear();
  selection.clear();
  selectedSolids.clear();
  hoverFaces = new Set();
  renderChips();
  baseMaterial = new THREE.MeshStandardMaterial({ color: 0xb8bcc4, metalness: 0.2, roughness: 0.55, side: THREE.DoubleSide });
  clearHighlights();

  for (const s of data.solids) for (const fid of s.faceIds) faceSolid.set(fid, s.id);
  for (const f of data.faces) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(f.positions, 3));
    g.setIndex(f.indices);
    g.computeVertexNormals();
    const mesh = new THREE.Mesh(g, baseMaterial);
    mesh.name = `face-${f.id}`; // stable face ID shared with backend tools
    mesh.userData.faceId = f.id;
    faceMeshes.set(f.id, mesh);
    model.add(mesh);
  }

  // Real B-rep edges, one line object per solid so hiding a solid hides its edges.
  for (const e of data.edges) edgePoints.set(e.id, e.points);
  const edgeMat = new THREE.LineBasicMaterial({ color: 0x222222, transparent: true, opacity: 0.45 });
  const addLines = (key, edgeIds) => {
    const pos = [];
    for (const id of edgeIds) pushSegments(pos, edgePoints.get(id));
    if (!pos.length) return;
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    const lines = new THREE.LineSegments(g, edgeMat);
    model.add(lines);
    if (key != null) solidLines.set(key, lines);
  };
  for (const s of data.solids) addLines(s.id, s.edgeIds);
  addLines(null, data.loose.edgeIds);
  scene.add(model);

  // Frame the camera on the part.
  const box = new THREE.Box3().setFromObject(model);
  const center = box.getCenter(new THREE.Vector3());
  const radius = box.getSize(new THREE.Vector3()).length() / 2 || 1;
  controls.target.copy(center);
  camera.near = radius / 100;
  camera.far = radius * 100;
  modelRadius = radius;
  camera.position.copy(center).add(new THREE.Vector3(1, -1.2, 0.9).normalize().multiplyScalar(fitDistance(radius) * 1.1));
  camera.updateProjectionMatrix();

  $("viewerEmpty").hidden = true;
  $("tree").hidden = false;
  tree.load(data);
  applyVisibility();
}

// ---------- File loading ----------
async function loadFile(file) {
  if (!/\.(step|stp)$/i.test(file.name)) {
    addMsg(`${file.name} isn't a STEP file (.step / .stp).`, "sys");
    return;
  }
  const status = addMsg(`Loading ${file.name}…`, "sys");
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await fetch("/api/upload", { method: "POST", body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    showModel(data);
    $("fileLabel").textContent = data.name;
    status.textContent = `Loaded ${data.name}`;
    addMsg(`Loaded ${data.name}: ${data.solidCount} solid(s), ${data.faceCount} faces. Ask me anything about it.`, "bot");
  } catch (e) {
    status.textContent = `Failed to load ${file.name}: ${e.message}`;
  }
}

let dragDepth = 0;
window.addEventListener("dragenter", (e) => { e.preventDefault(); dragDepth++; document.body.classList.add("dragging"); });
window.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; document.body.classList.remove("dragging"); } });
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => {
  e.preventDefault();
  dragDepth = 0;
  document.body.classList.remove("dragging");
  const file = e.dataTransfer.files[0];
  if (file) loadFile(file);
});
$("picker").addEventListener("change", (e) => e.target.files[0] && loadFile(e.target.files[0]));

// ---------- Chat (streams Claude's activity, then the answer) ----------
const md = (text) => DOMPurify.sanitize(marked.parse(text));

function addTurn() {
  const turn = document.createElement("div");
  turn.className = "turn";
  turn.innerHTML = `<div class="activity"></div><div class="thinking">Thinking…</div>`;
  messages.appendChild(turn);
  return turn;
}

function addToolCall(turn, ev) {
  const d = document.createElement("details");
  d.className = "tool";
  d.dataset.id = ev.id;
  d.dataset.name = ev.name;
  const args = Object.keys(ev.input || {}).length ? JSON.stringify(ev.input) : "";
  d.innerHTML = `<summary><span class="dot"></span><code></code><span class="args"></span></summary>
    <pre class="result">running…</pre>`;
  d.querySelector("code").textContent = ev.name;
  d.querySelector(".args").textContent = args;
  turn.querySelector(".activity").appendChild(d);
}

function setToolResult(turn, ev) {
  const d = turn.querySelector(`.tool[data-id="${ev.id}"]`);
  if (!d) return;
  d.classList.add(ev.isError ? "err" : "ok");
  let parsed = null;
  try { parsed = JSON.parse(ev.text); } catch {}
  d.querySelector(".result").textContent = parsed ? JSON.stringify(parsed, null, 2) : ev.text;
  if (!parsed) return;
  if (d.dataset.name === "run_pipeline") {
    // A pipeline reports the viewer-side steps it ran, in order (even if a later step failed).
    for (const v of parsed.viewer || []) applyViewer(v.op, v.result);
  } else {
    applyViewer(d.dataset.name, parsed);
  }
}

// Apply the result of a viewer-side tool (called alone or as a pipeline step).
function applyViewer(name, parsed) {
  if (!parsed || parsed.error) return;
  // The server resolved which solids to hide/show.
  if (name === "set_visibility") {
    if (parsed.action === "show_all") showAll();
    else if (parsed.action === "hide") setSolidsHidden(parsed.solid_ids, true);
    else if (parsed.action === "show") setSolidsHidden(parsed.solid_ids, false);
    else if (parsed.action === "isolate") isolate(parsed.solid_ids);
  }
  // Generic highlight: the server resolved the refs (solids, faces, features) to face ids.
  if (name === "highlight") {
    // Keep old highlights until this answer highlights something new.
    if (!turnHasHighlighted) clearHighlights();
    turnHasHighlighted = true;
    highlightFaces(parsed.face_ids || [], parsed.label, { count: parsed.count, unit: "items" });
  }
  // Zoom the camera onto the box the server computed.
  if (name === "focus") focusOn(parsed.center, parsed.radius, parsed.padding, parsed.face_ids, parsed.axis);
  // Similar parts: matches in a palette color, near misses in a lighter shade of it.
  if (name === "find_similar") {
    if (!turnHasHighlighted) clearHighlights();
    turnHasHighlighted = true;
    const facesOf = (ids) => ids.flatMap((id) => solidById(id)?.faceIds || []);
    const color = PALETTE[highlightCount % PALETTE.length];
    highlightFaces(facesOf(parsed.match_ids), `Like ${parsed.anchor.name}`, { count: parsed.count, unit: "parts" });
    const near = parsed.near_misses.map((r) => r.solid_id);
    if (near.length) {
      const light = "#" + new THREE.Color(color).lerp(new THREE.Color("#ffffff"), 0.6).getHexString();
      highlightFaces(facesOf(near), "Near misses", { color: light, count: near.length, unit: "parts" });
    }
  }
}

function handleEvent(turn, ev) {
  const thinking = turn.querySelector(".thinking");
  if (ev.type === "tool") {
    addToolCall(turn, ev);
  }
  else if (ev.type === "tool_result") setToolResult(turn, ev);
  else if (ev.type === "text") {
    const el = document.createElement("div");
    el.className = "msg bot md";
    el.innerHTML = md(ev.text);
    turn.insertBefore(el, thinking);
  } else if (ev.type === "error") {
    const el = document.createElement("div");
    el.className = "msg sys";
    el.textContent = ev.text;
    turn.insertBefore(el, thinking);
  } else if (ev.type === "done") {
    thinking.remove();
    // Earlier text blocks were interim narration; keep only the last one prominent.
    const texts = turn.querySelectorAll(".msg.bot");
    texts.forEach((t, i) => i < texts.length - 1 && t.classList.add("interim"));
    if (ev.durationMs) {
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = `${(ev.durationMs / 1000).toFixed(1)}s` + (ev.costUsd ? ` · $${ev.costUsd.toFixed(3)}` : "");
      turn.appendChild(meta);
    }
  }
  messages.scrollTop = messages.scrollHeight;
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("input").value.trim();
  if (!text || busy) return;
  $("input").value = "";
  addMsg(text, "user");
  const faces = [...selection.keys()];
  const solids = [...selectedSolids];
  const about = [...solids.slice(0, 6).map(describeSolid), ...faces.map((id) => describeFace(id, selection.get(id)))];
  if (solids.length > 6) about.unshift(`${solids.length} solids`);
  if (about.length) addMsg(`about ${about.join(", ")}`, "user-ctx");
  setBusy(true);
  turnHasHighlighted = false;
  const turn = addTurn();
  messages.scrollTop = messages.scrollHeight;
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, selection: faces, solids }),
    });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        if (chunk.startsWith("data: ")) handleEvent(turn, JSON.parse(chunk.slice(6)));
      }
    }
  } catch (err) {
    handleEvent(turn, { type: "error", text: `Connection error: ${err.message}` });
  } finally {
    turn.querySelector(".thinking")?.remove();
    setBusy(false);
  }
});

let busy = false;
function setBusy(b) {
  busy = b;
  $("composer").querySelector("button").disabled = b;
}
