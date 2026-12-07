import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { marked } from "marked";
import DOMPurify from "dompurify";
import { createTree } from "./tree.js?v=25";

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
  else if (heat && heat.solidId === sid) mesh.material = hiddenMaterial;   // heat map drawn instead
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

// ---------- Thickness heat map (from the wall_thickness tool) ----------
// The solid's faces stay in place but invisible (so clicks still select them); a finer mesh
// with a value per vertex is drawn on top. Values map to u in a 1-pixel-high band texture with
// nearest filtering, so the bands have crisp contour lines like a CAE plot.
const HEAT_STOPS = ["#2c3fd1", "#1f8ff0", "#1cc8d8", "#2fc46e", "#a6d630", "#f4d21f", "#f5911e", "#e0362c"];
const hiddenMaterial = new THREE.MeshBasicMaterial({ colorWrite: false, depthWrite: false });
let heat = null;
const IN_RANGE_COLOR = "#d6352a";    // a highlighted thickness range: inside it
const OUT_RANGE_COLOR = "#c2c6cd";   // ... and everything else   // { solidId, group, min, max, edges }

function bandColors(n) {
  const out = [];
  for (let i = 0; i < n; i++) {
    const t = n === 1 ? 0.5 : (i / (n - 1)) * (HEAT_STOPS.length - 1);
    const k = Math.min(Math.floor(t), HEAT_STOPS.length - 2);
    out.push(new THREE.Color(HEAT_STOPS[k]).lerp(new THREE.Color(HEAT_STOPS[k + 1]), t - k));
  }
  return out;
}

function clearHeatMap() {
  if (heat) {
    heat.group.traverse((o) => o.geometry?.dispose());
    heat.group.parent?.remove(heat.group);
    heat = null;
    applyAll();
  }
  $("heatLegend").hidden = true;
  $("heatTip").hidden = true;
}

async function showHeatMap(parsed) {
  const data = await (await fetch(parsed.url)).json();
  clearHeatMap();
  if (!model) return;
  let n = data.edges.length - 1;
  let cols = bandColors(n);
  let px;
  if (data.range) {
    // A highlighted thickness range [lo, hi), either bound open: one texel per 1/256 of the
    // thickness span, red inside the range, grey outside. The texture lookup is per pixel, so
    // the red area ends exactly on the range's contours.
    const [lo, hi] = data.range;
    n = 256;
    const inside = new THREE.Color(IN_RANGE_COLOR).convertLinearToSRGB();
    const outside = new THREE.Color(OUT_RANGE_COLOR).convertLinearToSRGB();
    px = new Uint8Array(n * 4);
    for (let i = 0; i < n; i++) {
      const v = Math.round((data.min + (data.max - data.min) * (i + 0.5) / n) * 100) / 100;   // 0.01 mm, as the tool
      const c = (lo == null || v >= lo) && (hi == null || v < hi) ? inside : outside;
      px.set([c.r * 255, c.g * 255, c.b * 255, 255], i * 4);
    }
  } else {
    px = new Uint8Array(n * 4);
    cols.forEach((c, i) => {
      const s = c.clone().convertLinearToSRGB();
      px.set([s.r * 255, s.g * 255, s.b * 255, 255], i * 4);
    });
  }
  const tex = new THREE.DataTexture(px, n, 1);
  tex.magFilter = tex.minFilter = THREE.NearestFilter;
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  const mat = new THREE.MeshStandardMaterial({ map: tex, metalness: 0.05, roughness: 0.65, side: THREE.DoubleSide,
    polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
  const span = data.max - data.min || 1;
  const group = new THREE.Group();
  for (const f of data.faces) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(f.positions, 3));
    const uv = new Float32Array(f.values.length * 2);
    f.values.forEach((v, i) => { uv[2 * i] = Math.min(Math.max((v - data.min) / span, 0.0005), 0.9995); uv[2 * i + 1] = 0.5; });
    g.setAttribute("uv", new THREE.BufferAttribute(uv, 2));
    g.setIndex(f.indices);
    g.computeVertexNormals();
    group.add(new THREE.Mesh(g, mat));
  }
  model.add(group);
  heat = { solidId: data.solid_id, group, min: data.min, max: data.max, edges: data.edges,
           range: data.range, pct: data.pct };
  applyAll();
  applyVisibility();
  renderHeatLegend(cols);
}

function renderHeatLegend(cols) {
  const el = $("heatLegend");
  el.innerHTML = "";
  const head = document.createElement("div");
  head.className = "heat-head";
  head.innerHTML = `<span>${heat.range ? "Wall thickness: highlighted" : "Thickness (mm)"}</span>`;
  const x = document.createElement("button");
  x.className = "clear";
  x.textContent = "Clear";
  x.onclick = clearHeatMap;
  head.appendChild(x);
  el.appendChild(head);
  const name = solidById(heat.solidId)?.name;
  const sub = document.createElement("div");
  sub.className = "heat-sub";
  sub.textContent = name ? `${name} (solid:${heat.solidId})` : `solid:${heat.solidId}`;
  el.appendChild(sub);
  if (heat.range) {
    const [lo, hi] = heat.range;
    const label = lo == null ? `under ${hi} mm` : hi == null ? `${lo} mm or more` : `${lo}–${hi} mm`;
    const rows = [[IN_RANGE_COLOR, `${label}${heat.pct != null ? ` (${heat.pct}% of surface)` : ""}`],
                  [OUT_RANGE_COLOR, "outside the range"]];
    for (const [color, text] of rows) {
      const row = document.createElement("div");
      row.className = "legend-row";
      row.innerHTML = `<span class="swatch"></span><span></span>`;
      row.firstChild.style.background = color;
      row.lastChild.textContent = text;
      el.appendChild(row);
    }
    el.hidden = false;
    return;
  }
  for (let i = cols.length - 1; i >= 0; i--) {   // thickest on top
    const row = document.createElement("div");
    row.className = "legend-row";
    row.innerHTML = `<span class="swatch"></span><span></span>`;
    row.firstChild.style.background = "#" + cols[i].getHexString();
    row.lastChild.textContent = `${heat.edges[i].toFixed(2)} – ${heat.edges[i + 1].toFixed(2)}`;
    el.appendChild(row);
  }
  el.hidden = false;
}

// Hover readout: the value under the cursor, from the interpolated texture coordinate.
let heatHoverQueued = false;
renderer.domElement.addEventListener("pointermove", (e) => {
  if (!heat || heatHoverQueued) return;
  heatHoverQueued = true;
  requestAnimationFrame(() => {
    heatHoverQueued = false;
    if (!heat || !heat.group.visible) return;
    const r = renderer.domElement.getBoundingClientRect();
    raycaster.setFromCamera(new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1), camera);
    const hit = raycaster.intersectObjects(heat.group.children, false)[0];
    const tip = $("heatTip");
    if (!hit || !hit.uv) { tip.hidden = true; return; }
    tip.textContent = `${(heat.min + hit.uv.x * (heat.max - heat.min)).toFixed(2)} mm`;
    tip.style.left = `${e.clientX - r.left + 14}px`;
    tip.style.top = `${e.clientY - r.top + 10}px`;
    tip.hidden = false;
  });
});
renderer.domElement.addEventListener("pointerleave", () => { $("heatTip").hidden = true; });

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
  if (heat) heat.group.visible = !hiddenSolids.has(heat.solidId);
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
  fetchEdges: (ids) => fetch(api(`/edges?ids=${ids.join(",")}`)).then((r) => r.json()),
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
    fetch(api(`/faces?ids=${missing.join(",")}`)).then((r) => r.json()).then((infos) => {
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
  if (typeof refreshFormSelection === "function") refreshFormSelection();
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
  heat = null;
  $("heatLegend").hidden = true;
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
// The server's session for the loaded file: every API call after the upload names it.
let workspaceId = null;
const api = (path) => `/api/workspaces/${workspaceId}${path}`;

// Errors from the API come back as {detail}; show that instead of a blank answer.
async function errorText(res) {
  try { return (await res.json()).detail || res.statusText; } catch { return res.statusText; }
}

async function loadFile(file) {
  if (!/\.(step|stp)$/i.test(file.name)) {
    addMsg(`${file.name} isn't a STEP file (.step / .stp).`, "sys");
    return;
  }
  const status = addMsg(`Loading ${file.name}…`, "sys");
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await fetch("/api/workspaces", { method: "POST", body: form });
    if (!res.ok) throw new Error(await errorText(res));
    const data = await res.json();
    workspaceId = data.workspaceId;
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
// Strikethrough only for ~~double~~ tildes: answers use "~80 mm" to mean "about", and marked's
// GFM mode would strike out the text between two single tildes. (Returning undefined, not
// false, skips marked's own single-tilde rule.)
marked.use({
  tokenizer: {
    del(src) {
      const m = /^~~(?=\S)([\s\S]*?\S)~~(?!~)/.exec(src);
      if (m) return { type: "del", raw: m[0], text: m[1], tokens: this.lexer.inlineTokens(m[1]) };
      return undefined;
    },
  },
});
const md = (text) => DOMPurify.sanitize(marked.parse(text));

let activeTurn = null;   // the answer currently streaming (exports add their download link to it)

function addTurn() {
  const turn = document.createElement("div");
  activeTurn = turn;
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
  // An exported file: offer it as a download link in the current answer.
  if (name === "export" && parsed.url) {
    const el = document.createElement("div");
    el.className = "msg sys export-link";
    const a = document.createElement("a");
    a.href = parsed.url;
    a.download = parsed.filename;
    a.textContent = `Download ${parsed.filename}`;
    el.append(a, ` (${parsed.rows} rows: ${parsed.columns.join(", ")})`);
    (activeTurn?.querySelector(".thinking") ? activeTurn.querySelector(".thinking").before(el)
      : (activeTurn || messages).appendChild(el));
  }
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
  if (name === "wall_thickness" && parsed.url) showHeatMap(parsed);
  if (name === "focus" && parsed.center) focusOn(parsed.center, parsed.radius, parsed.padding, parsed.face_ids, parsed.axis);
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
  if (ev.type === "workflow_start") { renderWorkflowStart(turn, ev); messages.scrollTop = messages.scrollHeight; return; }
  if (ev.type === "workflow_result") { renderWorkflowResult(turn, ev); messages.scrollTop = messages.scrollHeight; return; }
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
      if (ev.usage) {
        // Which model answered, and where the input tokens came from (prompt cache vs new).
        const k = (n) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : `${n}`);
        const u = ev.usage;
        meta.textContent += ` · ${u.model.replace("claude-", "")} · cache read ${k(u.cacheRead)} / write ${k(u.cacheWrite)} · new ${k(u.input)} · out ${k(u.output)}`;
        meta.title = `input ${u.input} · cache read ${u.cacheRead} · cache write ${u.cacheWrite} (1h: ${u.cacheWrite1h}) · output ${u.output}`;
      }
      turn.appendChild(meta);
    }
  }
  messages.scrollTop = messages.scrollHeight;
}

// Read a server-sent-events response and hand each event to the turn.
async function streamInto(turn, res) {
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
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("input").value.trim();
  if (!text || busy) return;
  hideWorkflowMenu();
  if (!workspaceId) {
    addMsg("Drop a STEP file in first, then ask away.", "sys");
    return;
  }
  if (text.startsWith("/")) return startWorkflow(text);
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
    const res = await fetch(api("/chat"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, selection: faces, solids }),
    });
    if (!res.ok) handleEvent(turn, { type: "error", text: await errorText(res) });
    else await streamInto(turn, res);
  } catch (err) {
    handleEvent(turn, { type: "error", text: `Connection error: ${err.message}` });
  } finally {
    turn.querySelector(".thinking")?.remove();
    setBusy(false);
  }
});

// ---------- Saved workflows (macros): "/" menu, input form, deterministic run + summary ----------
let workflowList = [];
async function refreshWorkflows() {
  try { workflowList = await (await fetch("/api/workflows")).json(); } catch { workflowList = []; }
}
refreshWorkflows();

function hideWorkflowMenu() { $("workflowMenu").hidden = true; }

$("input").addEventListener("input", async () => {
  const v = $("input").value;
  const m = /^\/([\w-]*)$/.exec(v);
  if (!m) return hideWorkflowMenu();
  if (v === "/") await refreshWorkflows();   // workflows may have been saved since the page loaded
  if ($("input").value !== v) return;     // typed on while we were fetching
  const menu = $("workflowMenu");
  const hits = workflowList.filter((c) => c.name.startsWith(m[1]));
  menu.innerHTML = "";
  if (!hits.length) {
    menu.innerHTML = `<div class="wf-empty">${workflowList.length ? "No matching workflow" : "No saved workflows yet. After a multi-step result you like, Claude will offer to save it."}</div>`;
  }
  for (const c of hits) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "wf-item";
    row.innerHTML = `<b></b><span></span>`;
    row.querySelector("b").textContent = `/${c.name}`;
    row.querySelector("span").textContent = c.description;
    row.onclick = () => { $("input").value = `/${c.name} `; hideWorkflowMenu(); $("input").focus(); };
    menu.appendChild(row);
  }
  menu.hidden = false;
});
$("input").addEventListener("focus", refreshWorkflows);

// "/edge-margin min_ratio=1.5 note=hi" -> { name, inputs }
function parseCommand(text) {
  const [head, ...rest] = text.slice(1).trim().split(/\s+/);
  const inputs = {};
  for (const tok of rest) {
    const [k, ...v] = tok.split("=");
    if (k && v.length) inputs[k] = v.join("=");
  }
  return { name: head, inputs };
}

async function startWorkflow(text, extraInputs = {}) {
  const { name, inputs } = parseCommand(text);
  Object.assign(inputs, extraInputs);
  if (!workflowList.some((c) => c.name === name)) await refreshWorkflows();
  if (!workflowList.some((c) => c.name === name)) {
    addMsg(`No saved workflow named /${name}. Type / to see the saved workflows.`, "sys");
    return;
  }
  setBusy(true);
  try {
    const res = await fetch(api("/workflows/run"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, inputs, solids: selectedPartIds() }),
    });
    if (res.status === 422) {
      const { missing, workflow: check } = await res.json();
      showInputForm(check, inputs, missing);
      return;
    }
    if (!res.ok) {
      addMsg(await errorText(res), "sys");
      return;
    }
    $("input").value = "";
    $("workflowForm").hidden = true;
    openForm = null;
    addMsg(text, "user wf-cmd");
    turnHasHighlighted = false;
    const turn = addTurn();
    await streamInto(turn, res);
    turn.querySelector(".thinking")?.remove();
  } catch (err) {
    addMsg(`Connection error: ${err.message}`, "sys");
  } finally {
    setBusy(false);
  }
}

// Parts the user has picked: whole solids if any are selected, otherwise the parts that the
// selected faces belong to (clicking a face in the viewer picks its part for a workflow).
function selectedPartIds() {
  if (selectedSolids.size) return [...selectedSolids];
  return [...new Set([...selection.keys()].map((f) => faceSolid.get(f)).filter(Boolean))];
}

// A form for inputs the run is missing. Defaults only appear if the workflow saved one.
let openForm = null;   // { check, selRows: [{ inp, row }], runBtn }

function showInputForm(check, given, missing) {
  const form = $("workflowForm");
  form.innerHTML = "";
  const title = document.createElement("div");
  title.className = "wf-form-title";
  title.textContent = `/${check.name}: ${check.title || check.description}`;
  form.appendChild(title);
  const fields = {};
  const selRows = [];
  for (const inp of check.inputs) {
    const row = document.createElement("label");
    row.className = "wf-field";
    const miss = missing.find((m) => m.name === inp.name);
    if (inp.kind === "solid" || inp.kind === "solids") {
      row.innerHTML = `<span class="n"></span><span class="sel"></span>`;
      row.querySelector(".n").textContent = inp.name;
      selRows.push({ inp, row });
    } else {
      row.innerHTML = `<span class="n"></span><input>`;
      row.querySelector(".n").textContent = inp.name;
      const box = row.querySelector("input");
      box.placeholder = inp.description || inp.kind;
      box.value = given[inp.name] ?? ("default" in inp ? inp.default : "");
      if (inp.kind === "number") box.inputMode = "decimal";
      if (miss) row.classList.add("missing");
      box.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); run(); } });
      fields[inp.name] = box;
    }
    form.appendChild(row);
  }
  const actions = document.createElement("div");
  actions.className = "wf-form-actions";
  actions.innerHTML = `<button type="button" class="cancel">Cancel</button><button type="button" class="run">Run</button>`;
  const run = () => {
    if (actions.querySelector(".run").disabled) return;
    // Send only what the user typed or changed: an untouched pre-filled default stays a
    // default (and is reported as one), never an "entered" value.
    const vals = {};
    for (const [k, box] of Object.entries(fields)) {
      const v = box.value.trim();
      const inp = check.inputs.find((i) => i.name === k);
      if (v === "" || ("default" in inp && v === String(inp.default))) continue;
      vals[k] = v;
    }
    startWorkflow(`/${check.name}`, vals);
  };
  actions.querySelector(".cancel").onclick = () => { form.hidden = true; openForm = null; };
  actions.querySelector(".run").onclick = run;
  form.appendChild(actions);
  openForm = { check, selRows, runBtn: actions.querySelector(".run") };
  form.hidden = false;
  refreshFormSelection();
  Object.values(fields).find((b) => !b.value)?.focus();
}

// Keep the form's part inputs in step with what is selected, while it is open.
function refreshFormSelection() {
  if (!openForm || $("workflowForm").hidden) return;
  const parts = selectedPartIds();
  let ready = true;
  for (const { inp, row } of openForm.selRows) {
    const ok = inp.kind === "solid" ? parts.length === 1 : parts.length >= 1;
    const sel = row.querySelector(".sel");
    if (ok) {
      sel.textContent = parts.length === 1 ? describeSolid(parts[0]) : `${parts.length} parts selected`;
    } else if (inp.kind === "solid" && parts.length > 1) {
      sel.textContent = `${parts.length} parts selected: select just one (${inp.description})`;
    } else {
      sel.textContent = `click a part in the viewer or tree (${inp.description})`;
    }
    sel.classList.toggle("ok", ok);
    row.classList.toggle("missing", !ok);
    ready &&= ok;
  }
  openForm.runBtn.disabled = !ready;
}

function renderWorkflowStart(turn, ev) {
  const el = document.createElement("div");
  el.className = "wf-head";
  const inputs = ev.inputs.map((u) => `${u.name} = ${Array.isArray(u.value) ? u.value.length + " parts" : u.value} (${u.source})`).join(" · ");
  el.innerHTML = `<b></b><div class="wf-inputs"></div>`;
  el.querySelector("b").textContent = `Ran /${ev.name}${ev.title ? " · " + ev.title : ""}`;
  el.querySelector(".wf-inputs").textContent = inputs;
  turn.querySelector(".activity").before(el);
}

function renderWorkflowResult(turn, ev) {
  // The step log, one expandable row per step (same look as tool calls).
  for (const rec of ev.log) {
    const d = document.createElement("details");
    d.className = `tool ${rec.status === "error" ? "err" : "ok"}`;
    const what = rec.op === "for_each" ? `for_each × ${rec.iterations}` : rec.op;
    const warn = (rec.warnings || []).length ? ` ⚠ ${rec.warnings.join("; ")}` : "";
    d.innerHTML = `<summary><span class="dot"></span><code></code><span class="args"></span></summary><pre class="result"></pre>`;
    d.querySelector("code").textContent = `${rec.step}: ${what}`;
    d.querySelector(".args").textContent = (rec.notes || []).join("; ") + warn + (rec.error ? ` ${rec.error}` : "");
    d.querySelector(".result").textContent = JSON.stringify(rec, null, 2);
    turn.querySelector(".activity").appendChild(d);
  }
  for (const v of ev.viewer || []) applyViewer(v.op, v.result);
  // If the workflow highlighted something but did not move the camera, zoom to what it found.
  const ops = (ev.viewer || []).map((v) => v.op);
  if (!ops.includes("focus")) {
    const faces = (ev.viewer || []).filter((v) => v.op === "highlight").flatMap((v) => v.result.face_ids || []);
    if (faces.length) focusFaces(faces);
  }
  if (ev.table) turn.querySelector(".thinking").before(resultsTable(ev.table));
  if (ev.error) {
    const el = document.createElement("div");
    el.className = "msg sys";
    el.textContent = `Workflow stopped at step "${ev.failedStep}": ${ev.error}`;
    turn.querySelector(".thinking").before(el);
  }
}

// A viewing axis guessed from the mesh normals: a flat face's normals all agree (view along
// them); a hole or boss has normals perpendicular to its axis (their cross products give it).
function axisHint(faceIds) {
  const ns = [];
  for (const id of faceIds) {
    const n = faceMeshes.get(id)?.geometry.getAttribute("normal");
    if (!n) continue;
    const step = Math.max(1, Math.floor(n.count / 30));
    for (let i = 0; i < n.count; i += step) ns.push(new THREE.Vector3().fromBufferAttribute(n, i));
  }
  if (ns.length < 2) return null;
  const mean = ns.reduce((a, v) => a.add(v), new THREE.Vector3()).divideScalar(ns.length);
  if (mean.length() > 0.8) return mean.normalize().toArray();          // flat
  const acc = new THREE.Vector3();
  for (let i = 0; i < ns.length; i++) {
    const c = new THREE.Vector3().crossVectors(ns[i], ns[(i + Math.floor(ns.length / 3)) % ns.length]);
    if (acc.dot(c) < 0) c.negate();
    acc.add(c);
  }
  return acc.length() > 1e-6 ? acc.normalize().toArray() : null;       // round
}

// Frame a set of faces using the viewer's own meshes (no server round trip).
function focusFaces(faceIds) {
  const box = new THREE.Box3();
  for (const id of faceIds) {
    const m = faceMeshes.get(id);
    if (m) box.expandByObject(m);
  }
  if (box.isEmpty()) return;
  const c = box.getCenter(new THREE.Vector3());
  focusOn(c.toArray(), box.getSize(new THREE.Vector3()).length() / 2, 1.5, faceIds, axisHint(faceIds));
}

function resultsTable(rows) {
  const wrap = document.createElement("div");
  wrap.className = "wf-table";
  if (!rows.length) {
    wrap.textContent = "No items in the results.";
    return wrap;
  }
  const cols = [...new Set(rows.flatMap((r) => Object.keys(r)))].filter((c) => !Array.isArray(rows[0][c]) || rows[0][c].length !== 3);
  const t = document.createElement("table");
  const head = t.createTHead().insertRow();
  cols.forEach((c) => { const th = document.createElement("th"); th.textContent = c; head.appendChild(th); });
  const body = t.createTBody();
  for (const r of rows.slice(0, 50)) {
    const tr = body.insertRow();
    cols.forEach((c) => { tr.insertCell().textContent = typeof r[c] === "object" ? JSON.stringify(r[c]) : r[c] ?? ""; });
  }
  wrap.appendChild(t);
  if (rows.length > 50) wrap.append(`… ${rows.length - 50} more rows`);
  return wrap;
}

let busy = false;
function setBusy(b) {
  busy = b;
  $("composer").querySelector("button").disabled = b;
}
