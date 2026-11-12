import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { marked } from "marked";
import DOMPurify from "dompurify";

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

let model = null;
let baseMaterial = null;
const faceMeshes = new Map(); // face ID -> mesh

// ---------- Highlighting (driven by Claude's highlight_faces tool calls) ----------
const PALETTE = ["#e8772e", "#2f7fd8", "#3aa35b", "#9b59d0", "#e0b52a"];
let highlightCount = 0;
let turnHasHighlighted = false;

// A face's look: selected > highlighted by Claude > plain.
const selectMaterial = new THREE.MeshStandardMaterial({
  color: "#ffd21f", emissive: "#ffd21f", emissiveIntensity: 0.55, metalness: 0, roughness: 0.4, side: THREE.DoubleSide,
});
function applyMaterial(mesh) {
  mesh.material = selection.has(mesh.userData.faceId) ? selectMaterial : mesh.userData.hl || baseMaterial;
}

function clearHighlights() {
  for (const m of faceMeshes.values()) { m.userData.hl = null; applyMaterial(m); }
  highlightCount = 0;
  $("legend").innerHTML = "";
  $("legend").hidden = true;
}

function highlightFaces(faceIds, label) {
  const color = PALETTE[highlightCount++ % PALETTE.length];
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
  row.querySelector(".label").textContent = `${label || "Highlighted"} (${found})`;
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

// ---------- Selection: click a face, shift-click to add, Esc / empty click to clear ----------
const selection = new Map(); // face ID -> info from /api/faces (or null while loading)
const raycaster = new THREE.Raycaster();
let downAt = null;

renderer.domElement.addEventListener("pointerdown", (e) => { downAt = [e.clientX, e.clientY]; });
renderer.domElement.addEventListener("pointerup", (e) => {
  if (!downAt || e.button !== 0) return;
  const moved = Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]);
  downAt = null;
  if (moved > 4 || !model) return; // a drag is a rotate, not a pick
  const r = renderer.domElement.getBoundingClientRect();
  const ndc = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  raycaster.setFromCamera(ndc, camera);
  const hit = raycaster.intersectObjects([...faceMeshes.values()], false)[0];
  const id = hit?.object.userData.faceId;
  if (!e.shiftKey) {
    const keepOnly = id && selection.size === 1 && selection.has(id) ? null : id; // click again to deselect
    setSelection(keepOnly ? [keepOnly] : []);
  } else if (id) {
    setSelection(selection.has(id) ? [...selection.keys()].filter((x) => x !== id) : [...selection.keys(), id]);
  }
});
window.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && selection.size) setSelection([]);
});

function setSelection(ids) {
  const before = [...selection.keys()];
  const next = new Map(ids.map((id) => [id, selection.get(id) ?? null]));
  selection.clear();
  for (const [k, v] of next) selection.set(k, v);
  for (const id of new Set([...before, ...ids])) {
    const m = faceMeshes.get(id);
    if (m) applyMaterial(m);
  }
  renderChips();
  const missing = ids.filter((id) => !selection.get(id));
  if (missing.length) {
    fetch(`/api/faces?ids=${missing.join(",")}`).then((r) => r.json()).then((infos) => {
      for (const info of infos) if (selection.has(info.face_id)) selection.set(info.face_id, info);
      renderChips();
    });
  }
}

function describeFace(id, info) {
  if (!info) return `Face ${id}`;
  let s = `Face ${id} · ${info.type}`;
  if (info.diameter) s += ` Ø${+info.diameter.toFixed(2)}`;
  return s;
}

function renderChips() {
  const box = $("chips");
  box.innerHTML = "";
  for (const [id, info] of selection) {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.title = info ? `area ${info.area} mm²` : "";
    chip.innerHTML = `<span class="t"></span><button aria-label="Remove">×</button>`;
    chip.querySelector(".t").textContent = describeFace(id, info);
    chip.querySelector("button").onclick = () => setSelection([...selection.keys()].filter((x) => x !== id));
    box.appendChild(chip);
  }
  box.hidden = selection.size === 0;
  $("input").placeholder = selection.size ? `Ask about the selected face${selection.size > 1 ? "s" : ""}…` : "Ask about the part…";
}

function resize() {
  const { clientWidth: w, clientHeight: h } = viewerEl;
  renderer.setSize(w, h);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(viewerEl);

(function loop() {
  requestAnimationFrame(loop);
  controls.update();
  sun.position.copy(camera.position);
  renderer.render(scene, camera);
})();

function showModel(data) {
  if (model) {
    model.traverse((o) => o.geometry?.dispose());
    scene.remove(model);
  }
  model = new THREE.Group();
  faceMeshes.clear();
  selection.clear();
  renderChips();
  const material = baseMaterial = new THREE.MeshStandardMaterial({ color: 0xb8bcc4, metalness: 0.2, roughness: 0.55, side: THREE.DoubleSide });
  clearHighlights();
  const edgeMat = new THREE.LineBasicMaterial({ color: 0x333333, transparent: true, opacity: 0.35 });

  for (const f of data.faces) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(f.positions, 3));
    g.setIndex(f.indices);
    g.computeVertexNormals();
    const mesh = new THREE.Mesh(g, material);
    mesh.name = `face-${f.id}`; // stable face ID shared with backend tools
    mesh.userData.faceId = f.id;
    faceMeshes.set(f.id, mesh);
    model.add(mesh);
    model.add(new THREE.LineSegments(new THREE.EdgesGeometry(g, 30), edgeMat));
  }
  scene.add(model);

  // Frame the camera on the part.
  const box = new THREE.Box3().setFromObject(model);
  const center = box.getCenter(new THREE.Vector3());
  const radius = box.getSize(new THREE.Vector3()).length() / 2 || 1;
  controls.target.copy(center);
  camera.near = radius / 100;
  camera.far = radius * 100;
  camera.position.copy(center).add(new THREE.Vector3(1, -1.2, 0.9).normalize().multiplyScalar(radius * 2.6));
  camera.updateProjectionMatrix();

  $("viewerEmpty").hidden = true;
  const s = $("stats");
  const sz = data.bbox.max.map((v, i) => (v - data.bbox.min[i]).toFixed(2));
  s.textContent = `${data.solids} solid(s) · ${data.faceCount} faces · ${sz.join(" × ")}`;
  s.hidden = false;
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
    addMsg(`Loaded ${data.name}: ${data.solids} solid(s), ${data.faceCount} faces. Ask me anything about it.`, "bot");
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
  let text = ev.text;
  try { text = JSON.stringify(JSON.parse(text), null, 2); } catch {}
  d.querySelector(".result").textContent = text;
}

function handleEvent(turn, ev) {
  const thinking = turn.querySelector(".thinking");
  if (ev.type === "tool") {
    addToolCall(turn, ev);
    if (ev.name === "highlight_faces") {
      // Keep old highlights until this answer highlights something new.
      if (!turnHasHighlighted) clearHighlights();
      turnHasHighlighted = true;
      highlightFaces(ev.input.face_ids || [], ev.input.label);
    }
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
  const selected = [...selection.keys()];
  if (selected.length) {
    addMsg(`about ${selected.map((id) => describeFace(id, selection.get(id))).join(", ")}`, "user-ctx");
  }
  setBusy(true);
  turnHasHighlighted = false;
  const turn = addTurn();
  messages.scrollTop = messages.scrollHeight;
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, selection: selected }),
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
