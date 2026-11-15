// Model tree: assemblies -> solids -> faces (by type) / edges, plus loose geometry.
// Rows are rendered lazily when expanded, so large assemblies stay fast.
//
// api = {
//   onHover(target | null), onClick(target, event), onToggle(target),
//   hiddenState(solidIds) -> "visible" | "hidden" | "partial",
//   isSelected(target) -> bool,
//   fetchEdges(ids) -> Promise<[{edge_id, type, length, diameter?}]>,
// }
// target = { kind: "assembly" | "solid" | "face" | "edge" | "group", id?, solidIds: [], faceIds?: [], edgeIds?: [] }

const TYPE_LABELS = { plane: "Planes", cylinder: "Cylinders", cone: "Cones", sphere: "Spheres", torus: "Tori",
  bspline: "B-spline surfaces", bezier: "Bezier surfaces", revolution: "Revolved surfaces",
  extrusion: "Extruded surfaces", offset: "Offset surfaces", other: "Other surfaces" };

export function createTree(el, api) {
  let rows = new Map(); // node -> row element (rendered rows only)
  let solidRows = new Map(); // solid id -> node
  let root = null;
  const edgeInfo = new Map();

  function node(kind, label, extra = {}) {
    return { kind, label, children: null, build: null, expanded: false, ...extra };
  }

  function load(data) {
    rows = new Map();
    solidRows = new Map();
    edgeInfo.clear();
    root = node("assembly", data.name, { solidIds: data.solids.map((s) => s.id), children: [] });

    const asmByKey = new Map();
    for (const s of data.solids) {
      let parent = root;
      s.path.forEach((name, k) => {
        const key = s.pathKeys[k];
        let a = asmByKey.get(key);
        if (!a) {
          a = node("assembly", name, { solidIds: [], children: [] });
          asmByKey.set(key, a);
          parent.children.push(a);
        }
        a.solidIds.push(s.id);
        parent = a;
      });
      const sn = node("solid", s.name, { id: s.id, solidIds: [s.id], count: s.faceIds.length, countLabel: "faces" });
      sn.build = () => solidChildren(s, data.faceTypes);
      solidRows.set(s.id, sn);
      parent.children.push(sn);
    }
    // A single top-level assembly is the file itself: show its contents directly.
    if (root.children.length === 1 && root.children[0].kind === "assembly") {
      root.label = `${data.name} · ${root.children[0].label}`;
      root.children = root.children[0].children;
    }
    if (data.loose.faceIds.length || data.loose.edgeIds.length) {
      const g = node("group", "Loose geometry", { solidIds: [], children: [], loose: true });
      if (data.loose.faceIds.length) g.children.push(faceGroup("Free faces", data.loose.faceIds, data.faceTypes));
      if (data.loose.edgeIds.length) g.children.push(edgeGroup("Free edges", data.loose.edgeIds));
      root.children.push(g);
    }
    root.expanded = true;
    el.innerHTML = "";
    el.appendChild(render(root, 0));
  }

  function solidChildren(s, faceTypes) {
    return [faceGroup("Faces", s.faceIds, faceTypes, s.id), edgeGroup("Edges", s.edgeIds, s.id)];
  }

  function faceGroup(label, faceIds, faceTypes, solidId) {
    const n = node("group", label, { faceIds, solidIds: [], count: faceIds.length, solidId });
    n.build = () => {
      const byType = new Map();
      for (const id of faceIds) {
        const t = faceTypes[id - 1] || "other";
        if (!byType.has(t)) byType.set(t, []);
        byType.get(t).push(id);
      }
      return [...byType].map(([t, ids]) => {
        const g = node("group", TYPE_LABELS[t] || t, { faceIds: ids, solidIds: [], count: ids.length });
        g.build = () => ids.map((id) => node("face", `Face ${id}`, { id, faceIds: [id], solidIds: [] }));
        return g;
      });
    };
    return n;
  }

  function edgeGroup(label, edgeIds) {
    const n = node("group", label, { edgeIds, solidIds: [], count: edgeIds.length });
    n.build = () => {
      const missing = edgeIds.filter((id) => !edgeInfo.has(id));
      if (missing.length) {
        api.fetchEdges(missing).then((infos) => {
          for (const i of infos) edgeInfo.set(i.edge_id, i);
          for (const c of n.children || []) {
            const r = rows.get(c);
            if (r) r.querySelector(".label").textContent = edgeLabel(c.id);
          }
        });
      }
      return edgeIds.map((id) => node("edge", `Edge ${id}`, { id, edgeIds: [id], solidIds: [] }));
    };
    return n;
  }

  function edgeLabel(id) {
    const i = edgeInfo.get(id);
    if (!i) return `Edge ${id}`;
    let s = `Edge ${id} · ${i.type}`;
    if (i.diameter) s += ` Ø${+i.diameter.toFixed(2)}`;
    return `${s} · ${+i.length.toFixed(2)} mm`;
  }

  function canExpand(n) {
    return (n.children && n.children.length) || n.build;
  }

  function target(n) {
    return { kind: n.kind, id: n.id, solidIds: n.solidIds || [], faceIds: n.faceIds, edgeIds: n.edgeIds };
  }

  function render(n, depth) {
    const wrap = document.createElement("div");
    wrap.className = "tn";
    const row = document.createElement("div");
    row.className = `row ${n.kind}`;
    row.style.paddingLeft = `${4 + depth * 14}px`;
    const hasEye = n.kind === "assembly" || n.kind === "solid";
    row.innerHTML = `<span class="caret"></span>${hasEye ? '<button class="eye" title="Hide / show"></button>' : '<span class="eye-gap"></span>'}<span class="label"></span><span class="count"></span>`;
    row.querySelector(".label").textContent = n.kind === "edge" ? edgeLabel(n.id) : n.label;
    const count = n.count ?? (n.kind === "assembly" ? n.solidIds.length : null);
    if (count != null) row.querySelector(".count").textContent = count;
    if (canExpand(n)) row.querySelector(".caret").classList.add(n.expanded ? "open" : "closed");
    rows.set(n, row);
    n.wrap = wrap;
    wrap.appendChild(row);

    row.addEventListener("mouseenter", () => api.onHover(target(n)));
    row.addEventListener("mouseleave", () => api.onHover(null));
    row.querySelector(".caret").addEventListener("click", (e) => { e.stopPropagation(); toggleExpand(n, depth); });
    row.querySelector(".eye")?.addEventListener("click", (e) => { e.stopPropagation(); api.onToggle(target(n)); });
    row.addEventListener("click", (e) => api.onClick(target(n), e));
    row.addEventListener("dblclick", () => canExpand(n) && toggleExpand(n, depth));

    if (n.expanded) wrap.appendChild(renderChildren(n, depth));
    updateRow(n);
    return wrap;
  }

  function renderChildren(n, depth) {
    if (!n.children && n.build) n.children = n.build();
    const box = document.createElement("div");
    box.className = "children";
    for (const c of n.children || []) box.appendChild(render(c, depth + 1));
    n.childBox = box;
    return box;
  }

  function toggleExpand(n, depth) {
    n.expanded = !n.expanded;
    const caret = rows.get(n).querySelector(".caret");
    caret.classList.toggle("open", n.expanded);
    caret.classList.toggle("closed", !n.expanded);
    if (n.expanded) n.wrap.appendChild(renderChildren(n, depth));
    else if (n.childBox) {
      forgetRows(n);
      n.childBox.remove();
      n.childBox = null;
    }
  }

  function forgetRows(n) {
    for (const c of n.children || []) {
      rows.delete(c);
      if (c.expanded) forgetRows(c);
    }
  }

  function updateRow(n) {
    const row = rows.get(n);
    if (!row) return;
    const eye = row.querySelector(".eye");
    if (eye) {
      const state = api.hiddenState(n.solidIds);
      eye.dataset.state = state;
      row.classList.toggle("is-hidden", state === "hidden");
    }
    row.classList.toggle("selected", api.isSelected(target(n)));
  }

  function refresh() {
    for (const n of rows.keys()) updateRow(n);
  }

  // Expand down to a solid's row and scroll it into view.
  function reveal(solidId) {
    const goal = solidRows.get(solidId);
    if (!goal) return;
    const path = [];
    const find = (n, trail) => {
      if (n === goal) { path.push(...trail); return true; }
      return (n.children || []).some((c) => find(c, [...trail, n]));
    };
    find(root, []);
    path.forEach((n, depth) => { if (!n.expanded) toggleExpand(n, depth); });
    rows.get(goal)?.scrollIntoView({ block: "nearest" });
  }

  return { load, refresh, reveal };
}
