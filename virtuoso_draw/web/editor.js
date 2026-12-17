// Virtuoso Draw editor. All geometry is in Virtuoso schematic units;
// the SVG draws schematic (x, y) at screen (x, -y). Every edit goes through the
// server's action API (the same one an LLM uses); drags preview through
// /api/preview so the preview is exactly what will be committed.
(async function () {
  const G = window.CanvasGeometry;
  const NS = "http://www.w3.org/2000/svg";
  const GRID = 0.0625;
  const params = new URLSearchParams(location.search);
  const STATIC = params.get("static") === "1";
  let designBrowser = null;  // the design browser (browser.js), when the server offers several designs
  if (params.get("theme") === "light") document.body.classList.add("theme-light");
  if (params.get("clean") === "1") document.body.classList.add("clean");  // no file paths (screenshots)
  let DESIGN = params.get("design");
  // Every API call names the design being shown (the server may serve many).
  const api = (path) => DESIGN ? `${path}${path.includes("?") ? "&" : "?"}design=${encodeURIComponent(DESIGN)}` : path;
  if (params.get("panel") === "0") document.body.classList.add("no-panel");

  const svg = document.getElementById("svg");
  const view = { x: 0, y: 0, w: 10, h: 10 };
  let state = null;          // committed state from /api/state
  let shown = null;          // state being drawn (committed or preview)
  let fitted = false;
  const show = { anchors: true, labels: true };
  let mode = "select";
  let selection = [];        // [{kind: "instance"|"wire"|"label", id}]
  let hlNet = null;
  let hlNets = new Set();    // nets highlighted from the reference netlist
  let viewing = null;        // {index, revision} while an earlier state is shown read-only
  let historyList = [];
  let pageMode = params.get("view") === "symbol" ? "symbol" : "schematic";  // what the canvas shows
  let symbolState = null;    // /api/symbol: {status, spec, geometry, pins, notes}
  let gesture = null;        // current pointer gesture
  let draft = null;          // wire being drawn: {points, startPin, verticalFirst}
  let cursor = null;         // last schematic cursor point (snapped)
  let spaceDown = false;
  let busy = false;

  // ---------- helpers ----------
  function el(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
    if (parent) parent.appendChild(node);
    return node;
  }
  const S = (p) => `${p[0]},${-p[1]}`;
  const snap = (v) => Math.round(v / GRID) * GRID;
  const snapPt = (p) => [snap(p[0]), snap(p[1])];
  const same = (a, b) => Math.abs(a[0] - b[0]) < 1e-6 && Math.abs(a[1] - b[1]) < 1e-6;
  const key = (inst) => `${inst.lib}/${inst.cell}/${inst.view}`;
  const isSel = (kind, id) => selection.some((s) => s.kind === kind && s.id === id);

  function toSchematic(event) {
    const pt = svg.createSVGPoint();
    pt.x = event.clientX; pt.y = event.clientY;
    const p = pt.matrixTransform(svg.getScreenCTM().inverse());
    return [p.x, -p.y];
  }
  function pxToUnits(px) { return px * view.w / svg.getBoundingClientRect().width; }

  function setView() { svg.setAttribute("viewBox", `${view.x} ${view.y} ${view.w} ${view.h}`); }

  function fit(bounds, exact = false) {
    const rect = svg.getBoundingClientRect();
    const aspect = rect.width / Math.max(rect.height, 1);
    let [x0, y0, x1, y1] = bounds;
    const pad = exact ? 0 : Math.max(x1 - x0, y1 - y0) * 0.05 + 0.5;
    x0 -= pad; y0 -= pad; x1 += pad; y1 += pad;
    let w = x1 - x0, h = y1 - y0;
    if (w / h < aspect) { const nw = h * aspect; x0 -= (nw - w) / 2; w = nw; }
    else { const nh = w / aspect; y0 -= (nh - h) / 2; h = nh; }
    Object.assign(view, { x: x0, y: -(y0 + h), w, h });
    setView();
  }

  function toast(text, kind) {
    const box = document.getElementById("toast");
    box.textContent = text;
    box.className = kind || "";
    box.style.display = text ? "block" : "none";
    clearTimeout(toast.timer);
    if (text) toast.timer = setTimeout(() => { box.style.display = "none"; }, kind === "err" ? 7000 : 3000);
  }

  function setStatus() {
    const hints = {
      select: "Drag parts to move · box-select (→ whole, ← touching) · R rotate · M mirror · Del delete · W wire · L label · Space+drag pan",
      wire: draft ? "Click to add corners · click a pin or wire to finish · Enter/double-click finish here · Backspace undo corner · / flip corner · Esc cancel"
                  : "Click a pin or point to start the wire · Esc back to select",
      label: "Click a wire to label it, or a pin to add a labelled stub · Esc back to select",
      comment: "Click a part, wire, pin or empty spot to comment on it · Esc back to select",
      sketch: "Drag a guidance stroke, then attach an instruction · Esc back to select · not an electrical wire",
    };
    const at = cursor ? `  [${cursor[0].toFixed(4)}, ${cursor[1].toFixed(4)}]` : "";
    if (pageMode === "symbol") {
      document.getElementById("statusbar").textContent =
        "SYMBOL — change sides, order, style and label in the panel · F fit · Space+drag pan · Symbol button back to the schematic";
      return;
    }
    document.getElementById("statusbar").textContent = `${mode.toUpperCase()} — ${hints[mode]}${at}`;
  }

  // Text that stays readable like Virtuoso: rotated by 0 or 90 degrees only.
  function placeText(parent, text, pointSch, height, justify, labelOrient, instOrient, cls) {
    const axisLocal = { R0: [1, 0], R90: [0, 1], R180: [-1, 0], R270: [0, -1] }[labelOrient || "R0"] || [1, 0];
    const upLocal = [-axisLocal[1], axisLocal[0]];
    const axis = G.applyVector(axisLocal, instOrient);
    const up = G.applyVector(upLocal, instOrient);
    const horizontal = axis[0] !== 0;
    const j = justify || "lowerLeft";
    let h = j.endsWith("Left") ? "start" : j.endsWith("Right") ? "end" : "middle";
    let v = j.startsWith("lower") ? "lower" : j.startsWith("upper") ? "upper" : "center";
    const forward = horizontal ? axis[0] > 0 : axis[1] > 0;
    if (!forward && h !== "middle") h = h === "start" ? "end" : "start";
    const upright = horizontal ? up[1] > 0 : up[0] < 0;
    if (!upright && v !== "center") v = v === "lower" ? "upper" : "lower";
    const t = el("text", {
      x: pointSch[0], y: -pointSch[1], class: cls, "font-size": height * 1.25,
      "text-anchor": h,
      "dominant-baseline": v === "lower" ? "alphabetic" : v === "upper" ? "hanging" : "central",
      "font-family": "ui-monospace, Menlo, Consolas, monospace",
    }, parent);
    if (!horizontal) t.setAttribute("transform", `rotate(-90 ${pointSch[0]} ${-pointSch[1]})`);
    t.textContent = text;
    return t;
  }

  function labelText(label, instance) {
    const raw = label.text;
    if (raw === "cdsName()" || raw === "[@instanceName]") return instance.name;
    if (raw === "[@cellName]" || raw === "[@partName]") return instance.cell;
    if (raw === "[@libName]") return instance.lib;
    if (/^cdsParam\(|^cdsTerm\(|^\[@/.test(raw)) return null;
    if (label.label_type === "ILLabel" || /^[A-Za-z_]\w*\(.*\)$/.test(raw)) return null; // evaluated at run time in Virtuoso
    return raw;
  }

  const layerClass = (layer) => layer === "device" ? "layer-device" : layer === "pin" ? "layer-pin" : "layer-other";

  function selectionBox(symbol) {
    const rect = symbol.shapes.find((s) => s.layer === "instance" && s.type === "rect" && s.bbox);
    return rect ? rect.bbox : symbol.bbox;
  }

  function placedBox(instance, symbols) {
    const [[a, b], [c, d]] = selectionBox(symbols[key(instance)]);
    const pts = [[a, b], [a, d], [c, b], [c, d]].map((p) => G.transformPoint(p, instance.placement.xy, instance.placement.orientation));
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  }

  // ---------- drawing ----------
  function drawSymbol(parent, instance, symbol) {
    const { xy, orientation } = instance.placement;
    const g = el("g", { class: "inst" + (isSel("instance", instance.name) ? " sel" : "") }, parent);
    const body = el("g", { transform: G.svgMatrix(xy, orientation) }, g);
    for (const shape of symbol.shapes) {
      if (shape.layer === "instance") continue; // selection box, not drawn by Virtuoso
      const cls = `shape ${layerClass(shape.layer)}`;
      if (shape.points) {
        el(shape.type === "polygon" ? "polygon" : "polyline", { points: shape.points.map(S).join(" "), class: cls }, body);
      } else if (shape.type === "rect" && shape.bbox) {
        const [[x0, y0], [x1, y1]] = shape.bbox;
        el("rect", { x: x0, y: -y1, width: x1 - x0, height: y1 - y0, class: cls }, body);
      } else if (shape.type === "ellipse" && shape.bbox) {
        const [[x0, y0], [x1, y1]] = shape.bbox;
        el("ellipse", { cx: (x0 + x1) / 2, cy: -(y0 + y1) / 2, rx: (x1 - x0) / 2, ry: (y1 - y0) / 2, class: cls }, body);
      } else if (shape.type === "arc") {
        const [[x0, y0], [x1, y1]] = shape.ellipse_bbox;
        const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, rx = (x1 - x0) / 2, ry = (y1 - y0) / 2;
        const s = shape.start_angle, e = shape.stop_angle;
        let span = (e - s) % (2 * Math.PI); if (span < 0) span += 2 * Math.PI;
        const p0 = [cx + rx * Math.cos(s), cy + ry * Math.sin(s)];
        const p1 = [cx + rx * Math.cos(e), cy + ry * Math.sin(e)];
        el("path", { d: `M ${S(p0)} A ${rx} ${ry} 0 ${span > Math.PI ? 1 : 0} 0 ${S(p1)}`, class: cls }, body);
      }
    }
    const [[bx0, by0], [bx1, by1]] = selectionBox(symbol);
    el("rect", { x: bx0, y: -by1, width: bx1 - bx0, height: by1 - by0, class: "hit", "data-hit": "instance", "data-id": instance.name }, body);
    if (show.labels) {
      for (const label of symbol.labels) {
        const text = labelText(label, instance);
        if (!text) continue;
        const p = G.transformPoint(label.xy, xy, orientation);
        const cls = label.layer === "pin" ? "t-pin" : (label.text === "cdsName()" ? "t-inst" : "t-annot");
        placeText(g, text, p, label.height, label.justify, label.orientation, orientation, cls);
      }
    }
  }

  const PIN_CELLS = { input: "ipin", output: "opin", inputOutput: "iopin" };
  // Where a pin's name sits, in the pin symbol's own coordinates.
  const PIN_TEXT = { ipin: [[-0.42, 0], "centerRight"], opin: [[0.42, 0], "centerLeft"], iopin: [[0.16, 0], "centerLeft"] };

  function drawPort(parent, name, port, symbols) {
    const cell = PIN_CELLS[port.direction || "inputOutput"];
    const symbol = symbols[`basic/${cell}/symbol`];
    if (!symbol) return;
    const { xy, orientation } = port.placement;
    const g = el("g", { class: "inst port" + (isSel("port", name) ? " sel" : "") }, parent);
    const body = el("g", { transform: G.svgMatrix(xy, orientation) }, g);
    for (const shape of symbol.shapes) {
      if (shape.layer === "instance" || !shape.points) continue;
      el(shape.type === "polygon" ? "polygon" : "polyline",
        { points: shape.points.map(S).join(" "), class: "shape layer-pin" }, body);
    }
    const [[bx0, by0], [bx1, by1]] = selectionBox(symbol);
    el("rect", { x: bx0, y: -by1, width: bx1 - bx0, height: by1 - by0, class: "hit", "data-hit": "port", "data-id": name }, body);
    if (show.labels) {
      // Horizontal name just beyond the far end of the pin body.
      const [local] = PIN_TEXT[cell];
      const at = G.transformPoint(local, xy, orientation);
      const body = G.applyVector([Math.sign(local[0]), Math.sign(local[1])], orientation);
      const justify = body[0] < 0 ? "centerRight" : body[0] > 0 ? "centerLeft" : body[1] > 0 ? "lowerCenter" : "upperCenter";
      placeText(g, name, at, 0.0625, justify, "R0", "R0", "t-pin");
    }
  }

  // ---------- the cell's symbol ----------
  function drawSymbolPage() {
    const root = el("g", {}, svg);
    if (!symbolState || !symbolState.geometry) {
      const t = el("text", { x: 0, y: 0, "font-size": 0.12, class: "t-annot" }, root);
      t.textContent = symbolState ? symbolState.notes : "Loading symbol…";
      return;
    }
    const cell = symbolState.cell || "";
    drawSymbol(root, { name: cell, lib: symbolState.library, cell, view: "symbol", terms: {}, params: {},
                       placement: { xy: [0, 0], orientation: "R0" } }, symbolState.geometry);
  }

  function symbolBounds() {
    if (!symbolState || !symbolState.geometry) return [-1, -1, 1, 1];
    const [[x0, y0], [x1, y1]] = symbolState.geometry.bbox;
    return [x0, y0, x1, y1];
  }

  async function loadSymbol() {
    try { symbolState = await (await fetch(api("/api/symbol"), { cache: "no-store" })).json(); }
    catch (error) { symbolState = { status: "none", notes: String(error), pins: [] }; }
    renderSymbolPanel();
  }

  async function symbolEdit(body, okText) {
    const r = await post(api("/api/symbol"), body);
    if (!r.ok) { toast(r.error.message, "err"); return; }
    symbolState = r.symbol;
    const report = r.report || {};
    toast(`${okText || "Symbol updated"} · ${report.symbol || ""}${report.next ? " · " + report.next : ""}`, "ok");
    renderSymbolPanel(); draw();
  }

  async function setPageMode(next) {
    pageMode = next;
    document.body.classList.toggle("symbol-mode", pageMode === "symbol");
    document.getElementById("toggle-symbol").textContent = pageMode === "symbol" ? "Schematic" : "Symbol";
    document.getElementById("toggle-symbol").setAttribute("aria-pressed", String(pageMode === "symbol"));
    if (pageMode === "symbol") { await loadSymbol(); fit(symbolBounds()); }
    else if (shown) fit(bounds());
    setStatus(); draw();
  }

  function renderSymbolPanel() {
    const box = document.getElementById("symbol-panel");
    if (!box || !symbolState) return;
    const st = symbolState;
    const head = `<div class="muted">${esc(st.cell)} · <b>${esc(st.status)}</b> — ${esc(st.notes || "")}</div>`;
    if (!st.spec) {
      box.innerHTML = head + (st.pins.length
        ? `<div class="row"><select id="sym-new-style"><option value="">style: automatic</option><option>block</option><option>amplifier</option></select>
           <button type="button" id="sym-create">Create symbol</button></div>`
        : "<div class='muted'>This design has no pins; add pins to make a symbol.</div>");
      const create = document.getElementById("sym-create");
      if (create) create.addEventListener("click", () =>
        symbolEdit({ create: true, style: document.getElementById("sym-new-style").value || undefined }, "Symbol created"));
      return;
    }
    const spec = st.spec;
    const sides = ["left", "right", "top", "bottom"];
    const rows = Object.entries(spec.pins).sort((a, b) => sides.indexOf(a[1].side) - sides.indexOf(b[1].side) || a[1].slot - b[1].slot)
      .map(([name, p]) => `<tr data-pin="${esc(name)}"><td>${esc(name)}</td>
        <td><select data-act="side">${sides.map((s) => `<option${s === p.side ? " selected" : ""}>${s}</option>`).join("")}</select></td>
        <td>${p.slot}</td><td><button type="button" data-act="up" title="Earlier on this side">↑</button>
        <button type="button" data-act="down" title="Later on this side">↓</button></td></tr>`).join("");
    box.innerHTML = head +
      `<div class="row"><label>Style <select id="sym-style"><option${spec.style === "block" ? " selected" : ""}>block</option>
         <option${spec.style === "amplifier" ? " selected" : ""}>amplifier</option></select></label>
       <label>Label <input id="sym-label" size="10" value="${esc(spec.label || "")}"></label></div>
       <table class="sym-pins"><tr><th>pin</th><th>side</th><th>slot</th><th></th></tr>${rows}</table>
       <div class="row"><button type="button" id="sym-compact" title="Close gaps left by removed pins (moves pins)">Compact</button></div>`;
    document.getElementById("sym-style").addEventListener("change", (e) => symbolEdit({ actions: [{ op: "set_style", style: e.target.value }] }));
    document.getElementById("sym-label").addEventListener("change", (e) => symbolEdit({ actions: [{ op: "set_label", text: e.target.value }] }));
    document.getElementById("sym-compact").addEventListener("click", () => symbolEdit({ actions: [{ op: "compact" }] }, "Compacted"));
    box.querySelectorAll("tr[data-pin]").forEach((row) => {
      const pin = row.dataset.pin;
      row.querySelector("select").addEventListener("change", (e) =>
        symbolEdit({ actions: [{ op: "move_pin", pin, side: e.target.value }] }, `${pin} moved to the ${e.target.value}`));
      row.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
        const me = spec.pins[pin];
        const want = me.slot + (b.dataset.act === "up" ? -1 : 1);
        if (want < 0) return;
        const other = Object.entries(spec.pins).find(([n, p]) => p.side === me.side && p.slot === want);
        symbolEdit({ actions: [other ? { op: "swap_pins", a: pin, b: other[0] } : { op: "move_pin", pin, side: me.side, slot: want }] });
      }));
    });
  }

  // ---------- review comments ----------
  function commentAnchor(c) {
    const k = Object.keys(c.target)[0], v = c.target[k];
    if (k === "point") return v;
    if (k === "instance") {
      const inst = shown.circuit.instances.find((i) => i.name === v);
      if (!inst) return null;
      const b = placedBox(inst, shown.symbols);
      return [b[2], b[3]];
    }
    if (k === "port") { const p = (shown.circuit.ports || {})[v]; return p ? p.placement.xy : null; }
    if (k === "pin") {
      const [i, t] = v.split(".");
      const a = shown.check.anchors.find((x) => x.instance === i && x.terminal === t);
      return a ? a.point : null;
    }
    const index = k === "wire" ? shown.circuit.routing.wires.findIndex((w) => w.id === v)
      : shown.check.wire_nets.findIndex((n) => n === v);
    if (index < 0) return null;
    const pts = shown.check.wire_points[index];
    return [(pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2];
  }

  function drawComments(layer) {
    if (STATIC && params.get("comments") !== "1") return;
    const r = pxToUnits(10);
    for (const c of (shown.comments || [])) {
      if (c.status !== "open") continue;
      const at = commentAnchor(c);
      if (!at) continue;
      const g = el("g", { class: "comment-marker", "data-hit": "comment", "data-id": c.id }, layer);
      for (const stroke of (c.sketch && c.sketch.strokes) || []) {
        el("polyline", { points: stroke.map(S).join(" "), fill: "none", stroke: "var(--highlight)",
          "stroke-width": 3, "stroke-dasharray": "5 3", "vector-effect": "non-scaling-stroke" }, g);
      }
      el("circle", { cx: at[0] + r, cy: -at[1] - r, r }, g);
      const t = el("text", { x: at[0] + r, y: -at[1] - r + r * 0.4, "font-size": r * 1.1, "text-anchor": "middle" }, g);
      t.textContent = c.id.slice(1);
    }
  }

  function targetOf(item) {
    if (item.kind === "label") {
      const label = shown.circuit.routing.labels.find((l) => l.id === item.id);
      return label ? { net: label.net } : null;
    }
    return { [item.kind]: item.id };
  }

  async function addComment(target, sketch = null) {
    const text = window.prompt("Comment for the drawer (person or agent):", "");
    if (!text) return;
    const r = await post(api("/api/comments"), { target, text, author: "reviewer", ...(sketch ? { sketch } : {}) });
    if (!r.ok) toast(r.error.message, "err"); else toast(`Comment ${r.comment.id} added`, "ok");
    await load();
  }

  function draw() {
    svg.textContent = "";
    if (pageMode === "symbol") { drawSymbolPage(); return; }
    if (!shown) return;
    const { circuit, symbols, check } = shown;
    const root = el("g", { class: shown.preview ? "preview" : "" }, svg);
    const wiresLayer = el("g", {}, root);
    const instLayer = el("g", {}, root);
    const topLayer = el("g", {}, root);
    const routing = circuit.routing || { wires: [], labels: [] };

    routing.wires.forEach((wire, index) => {
      const net = check.wire_nets[index];
      const pts = check.wire_points[index].map(S).join(" ");
      const sel = isSel("wire", wire.id);
      el("polyline", { points: pts, class: "wire" + (sel ? " sel" : net === hlNet || hlNets.has(net) ? " hl" : "") }, wiresLayer);
      el("polyline", { points: pts, stroke: "transparent", "stroke-width": 10, fill: "none",
        "vector-effect": "non-scaling-stroke", style: "cursor:pointer", "data-hit": "wire", "data-id": wire.id || "" }, wiresLayer);
    });
    for (const instance of circuit.instances) drawSymbol(instLayer, instance, symbols[key(instance)]);
    for (const [name, port] of Object.entries(circuit.ports || {})) drawPort(instLayer, name, port, symbols);
    if (show.labels) {
      // Vertical wire segments by grid column, so each label checks only the segments in its column.
      const columns = new Map();
      for (const pts of check.wire_points) for (let i = 0; i + 1 < pts.length; i++) {
        const [a, b] = [pts[i], pts[i + 1]];
        if (Math.abs(a[0] - b[0]) >= 1e-9) continue;
        const k = Math.round(a[0] / GRID);
        (columns.get(k) || columns.set(k, []).get(k)).push([a[0], Math.min(a[1], b[1]), Math.max(a[1], b[1])]);
      }
      for (const label of routing.labels) {
        // Like Virtuoso, a label on a vertical wire reads vertically.
        const k = Math.round(label.xy[0] / GRID);
        const vertical = [k - 1, k, k + 1].some((c) => (columns.get(c) || []).some(([x, y0, y1]) =>
          Math.abs(x - label.xy[0]) < 1e-9 && label.xy[1] >= y0 - 1e-9 && label.xy[1] <= y1 + 1e-9));
        const t = placeText(topLayer, label.net, label.xy, label.height || 0.0625, "lowerCenter", vertical ? "R90" : "R0", "R0",
          "t-wire" + (isSel("label", label.id) ? " sel" : label.net === hlNet ? " hl" : ""));
        t.setAttribute("data-hit", "label"); t.setAttribute("data-id", label.id || "");
      }
    }
    for (const point of check.junctions) el("circle", { cx: point[0], cy: -point[1], r: 0.03, class: "junction" }, topLayer);
    drawComments(topLayer);
    if (show.anchors) {
      const open = new Set(check.issues.filter((i) => i.kind === "unconnected_terminal").map((i) => i.pin));
      for (const a of check.anchors) {
        const r = 0.025;
        el("rect", { x: a.point[0] - r, y: -a.point[1] - r, width: 2 * r, height: 2 * r,
          class: "anchor" + (open.has(`${a.instance}.${a.terminal}`) ? " open" : "") }, topLayer);
      }
    }
    overlayLayer = el("g", {}, root);  // previews and the cursor: redrawn alone while the pointer moves
    drawOverlay(overlayLayer);
    if (!fitted) {
      const region = (params.get("region") || "").split(",").map(Number);
      const given = region.length === 4 && region.every(Number.isFinite);
      fit(given ? region : bounds(), given);  // an explicit region is framed exactly
      fitted = true;
    }
  }

  let overlayLayer = null;
  function redrawOverlay() {
    if (!overlayLayer || !overlayLayer.isConnected) { draw(); return; }
    overlayLayer.textContent = "";
    drawOverlay(overlayLayer);
  }

  function drawOverlay(layer) {
    if (gesture && gesture.kind === "marquee" && gesture.current) {
      const [x0, y0] = gesture.start, [x1, y1] = gesture.current;
      el("rect", { x: Math.min(x0, x1), y: -Math.max(y0, y1), width: Math.abs(x1 - x0), height: Math.abs(y1 - y0),
        class: "marquee" + (x1 < x0 ? " crossing" : "") }, layer);
    }
    if (mode === "wire" && draft && cursor) {
      const end = snapTarget(cursor).at;
      const pts = draft.points.concat(draftTail(draft.points[draft.points.length - 1], end));
      el("polyline", { points: pts.map(S).join(" "), class: "draft" }, layer);
    }
    if ((mode === "wire" || mode === "label") && cursor) {
      const target = snapTarget(cursor);
      if (target.kind !== "point") el("circle", { cx: target.at[0], cy: -target.at[1], r: pxToUnits(7), class: "snap-ring" }, layer);
      el("circle", { cx: target.at[0], cy: -target.at[1], r: pxToUnits(2.5), class: "cursor-dot" }, layer);
    }
  }

  function bounds() {
    const { circuit, symbols, check } = shown;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const add = (p) => { x0 = Math.min(x0, p[0]); y0 = Math.min(y0, p[1]); x1 = Math.max(x1, p[0]); y1 = Math.max(y1, p[1]); };
    for (const instance of circuit.instances) { const b = placedBox(instance, symbols); add([b[0], b[1]]); add([b[2], b[3]]); }
    for (const points of check.wire_points) points.forEach(add);
    if (!Number.isFinite(x0)) return [-5, -5, 5, 5];
    return [x0, y0, x1, y1];
  }

  // ---------- snapping targets for the wire and label tools ----------
  function snapTarget(point) {
    const radius = pxToUnits(10);
    const { check } = shown;
    let best = null;
    for (const a of check.anchors) {
      const d = Math.hypot(a.point[0] - point[0], a.point[1] - point[1]);
      if (d <= radius && (!best || d < best.d)) best = { kind: "pin", at: a.point, pin: `${a.instance}.${a.terminal}`, d };
    }
    for (const a of check.port_anchors || []) {
      const d = Math.hypot(a.point[0] - point[0], a.point[1] - point[1]);
      if (d <= radius && (!best || d < best.d)) best = { kind: "pin", at: a.point, pin: `port:${a.port}`, d };
    }
    if (best) return best;
    check.wire_points.forEach((pts, index) => {
      for (let i = 0; i + 1 < pts.length; i++) {
        const [a, b] = [pts[i], pts[i + 1]];
        const foot = Math.abs(a[1] - b[1]) < 1e-9
          ? [snap(Math.min(Math.max(point[0], Math.min(a[0], b[0])), Math.max(a[0], b[0]))), a[1]]
          : [a[0], snap(Math.min(Math.max(point[1], Math.min(a[1], b[1])), Math.max(a[1], b[1])))];
        const d = Math.hypot(foot[0] - point[0], foot[1] - point[1]);
        if (d <= radius && (!best || d < best.d)) best = { kind: "wire", at: foot, index, d };
      }
    });
    return best || { kind: "point", at: snapPt(point) };
  }

  // Orthogonal tail from the last draft point to a target (one elbow).
  function draftTail(last, to) {
    if (same(last, to)) return [];
    if (Math.abs(last[0] - to[0]) < 1e-9 || Math.abs(last[1] - to[1]) < 1e-9) return [to];
    return draft.verticalFirst ? [[last[0], to[1]], to] : [[to[0], last[1]], to];
  }

  // ---------- server calls ----------
  async function post(url, body) {
    const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
    return response.json();
  }

  async function commit(actions, okText) {
    if (viewing) { toast("Showing an earlier state: Back to current, or Restore it first", "err"); return null; }
    if (!actions.length || busy) return null;
    busy = true;
    try {
      const receipt = await post(api("/api/actions"), { actions, expected_revision: (state.circuit.revision || 0) });
      if (receipt.error && receipt.error.code === "stale_revision") {
        toast("The design was changed elsewhere (another editor or the LLM); reloaded — please redo your edit", "err");
      } else if (receipt.error) {
        toast(`${receipt.error.message}${receipt.error.hint ? " — " + receipt.error.hint : ""}`, "err");
      } else {
        const notes = (receipt.notes || []).join(" ");
        const cmp = receipt.comparison;
        toast(`${okText || "Applied"} · ${cmp.status === "pass" ? "netlist matches" : `mismatch ${cmp.matched}/${cmp.total}`}${notes ? " · " + notes : ""}`,
          cmp.status === "pass" ? "ok" : "err");
      }
      busy = false;
      await load();
      return receipt;
    } finally { busy = false; }
  }

  let previewSeq = 0;
  async function preview(actions) {
    const seq = ++previewSeq;
    const result = await post(api("/api/preview"), { actions });
    if (seq !== previewSeq || !gesture) return;
    if (result.error) { shown = state; toast(result.error.message, "err"); }
    else shown = result;
    draw();
  }

  // ---------- commands ----------
  const selected = (kind) => selection.filter((s) => s.kind === kind).map((s) => s.id);

  async function run(cmd, shift) {
    if (cmd === "undo" || cmd === "redo") {
      const r = await post(api(`/api/${cmd}`));
      if (r.error) toast(r.error.message, "err"); else toast(cmd === "undo" ? "Undone" : "Redone", "ok");
      await load();
      return;
    }
    if (cmd === "comment") {
      if (selection.length === 1) { const target = targetOf(selection[0]); if (target) { addComment(target); return; } }
      setMode("comment");
      toast("Click a part, wire, pin or empty spot to comment on", "ok");
      return;
    }
    const insts = selected("instance");
    if ((cmd === "rotate" || cmd === "mirror") && !insts.length) { toast("Select a part first", "err"); return; }
    if (cmd === "rotate") await commit(insts.map((i) => ({ op: "rotate", instance: i, angle: shift ? 270 : 90 })), "Rotated");
    if (cmd === "mirror") await commit(insts.map((i) => ({ op: "mirror", instance: i, axis: shift ? "x" : "y" })), "Mirrored");
    if (cmd === "delete") {
      const actions = insts.map((i) => ({ op: "delete", instance: i }))
        .concat(selected("wire").map((w) => ({ op: "delete", wire: w })))
        .concat(selected("label").map((l) => ({ op: "delete", label: l })))
        .concat(selected("port").map((p) => ({ op: "delete", port: p })));
      if (!actions.length) { toast("Nothing selected", "err"); return; }
      const r = await commit(actions, "Deleted");
      if (r && !r.error) { selection = []; updateHighlight(); renderSelection(); draw(); }
    }
  }

  function setMode(next) {
    if (next === "sketch") {
      if (STATIC || viewing || pageMode !== "schematic") { toast("Open the current schematic before sketching", "err"); return; }
      setMode("select");
      window.SketchCanvas({host:document.getElementById("stage"),toPoint:toSchematic,
        save:async ({text,strokes})=>{
          const result=await post(api("/api/comments"),{target:{point:strokes[0][0]},text,author:"reviewer",sketch:{units:"schematic",strokes}});
          if(!result.ok)throw new Error(result.error?.message || "Comment save failed");
        },onClose:saved=>{if(saved)load();}
      });
      return;
    }
    if (gesture && gesture.kind === "sketch") gesture = null;
    mode = next;
    draft = null;
    svg.classList.toggle("mode-wire", mode === "wire");
    svg.classList.toggle("mode-label", mode === "label" || mode === "comment" || mode === "sketch");
    document.querySelectorAll("[data-mode]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
    setStatus();
    draw();
  }

  async function finishWire(endTarget) {
    if (!draft) return;
    const points = draft.points.slice();
    for (const p of draftTail(points[points.length - 1], endTarget.at)) points.push(p);
    const out = points.map((p, i) => {
      if (i === 0 && draft.startPin) return draft.startPin;
      if (i === points.length - 1 && endTarget.kind === "pin") return endTarget.pin;
      return [+p[0].toFixed(6), +p[1].toFixed(6)];
    });
    draft = null;
    if (out.length >= 2) await commit([{ op: "add_wire", points: out }], "Wire added");
    setStatus();
    draw();
  }

  async function placeLabel(point) {
    const target = snapTarget(point);
    if (target.kind === "point") { toast("Click on a wire or a pin", "err"); return; }
    let suggested = "";
    if (target.kind === "wire") suggested = shown.check.wire_nets[target.index];
    else { const [i, t] = target.pin.split("."); suggested = (shown.check.terminals[i] || {})[t] || ""; }
    const net = window.prompt("Net name", suggested && !suggested.startsWith("net_auto_") ? suggested : "");
    if (!net) return;
    if (target.kind === "pin") await commit([{ op: "label", net, pin: target.pin }], `Labelled ${net}`);
    else await commit([{ op: "label", net, at: target.at }], `Labelled ${net}`);
  }

  // ---------- selection ----------
  function select(items, additive) {
    if (!additive) selection = [];
    hlNets = new Set();
    for (const item of items) {
      const i = selection.findIndex((s) => s.kind === item.kind && s.id === item.id);
      if (i >= 0 && additive) selection.splice(i, 1); else if (i < 0) selection.push(item);
    }
    updateHighlight();
    renderSelection();
    if (state) renderReference();
    draw();
  }

  function updateHighlight() {
    const wire = selection.find((s) => s.kind === "wire");
    const index = wire ? shown.circuit.routing.wires.findIndex((w) => w.id === wire.id) : -1;
    hlNet = index >= 0 ? shown.check.wire_nets[index] : null;
  }

  function marqueeSelect(a, b, additive) {
    const [x0, x1] = [Math.min(a[0], b[0]), Math.max(a[0], b[0])];
    const [y0, y1] = [Math.min(a[1], b[1]), Math.max(a[1], b[1])];
    const crossing = b[0] < a[0];
    const inside = (p) => p[0] >= x0 && p[0] <= x1 && p[1] >= y0 && p[1] <= y1;
    const overlaps = (bx) => bx[0] <= x1 && bx[2] >= x0 && bx[1] <= y1 && bx[3] >= y0;
    const items = [];
    for (const inst of shown.circuit.instances) {
      const bx = placedBox(inst, shown.symbols);
      if (crossing ? overlaps(bx) : inside([bx[0], bx[1]]) && inside([bx[2], bx[3]])) items.push({ kind: "instance", id: inst.name });
    }
    shown.circuit.routing.wires.forEach((wire, index) => {
      const pts = shown.check.wire_points[index];
      const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
      const bx = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
      if (crossing ? overlaps(bx) : pts.every(inside)) items.push({ kind: "wire", id: wire.id });
    });
    for (const label of shown.circuit.routing.labels) if (inside(label.xy)) items.push({ kind: "label", id: label.id });
    select(items, additive);
  }

  // ---------- pointer handling ----------
  function hitOf(event) {
    const target = event.target.closest ? event.target.closest("[data-hit]") : null;
    return target ? { kind: target.dataset.hit, id: target.dataset.id } : null;
  }

  svg.addEventListener("pointerdown", (event) => {
    if (STATIC || !shown || busy) return;
    const p = toSchematic(event);
    if (pageMode === "symbol" && !(event.button === 1 || (event.button === 0 && spaceDown))) return;  // view only
    if (event.button === 1 || (event.button === 0 && spaceDown)) {
      event.preventDefault();
      svg.setPointerCapture(event.pointerId);
      gesture = { kind: "pan", x: event.clientX, y: event.clientY, vx: view.x, vy: view.y };
      svg.classList.add("panning");
      return;
    }
    if (event.button !== 0) return;
    if (mode === "sketch") {
      if (viewing) { toast("Return to the current revision before sketching", "err"); return; }
      svg.setPointerCapture(event.pointerId);
      gesture = { kind: "sketch", points: [p] };
      return;
    }
    if (mode === "wire") {
      const target = snapTarget(p);
      if (!draft) {
        draft = { points: [target.at], startPin: target.kind === "pin" ? target.pin : null, verticalFirst: false };
      } else if (target.kind === "pin" || target.kind === "wire") {
        finishWire(target);
      } else {
        for (const q of draftTail(draft.points[draft.points.length - 1], target.at)) draft.points.push(q);
      }
      draw(); setStatus();
      return;
    }
    if (mode === "label") { placeLabel(p); return; }
    const hit = hitOf(event);
    if (mode === "comment") {
      setMode("select");
      addComment(hit && hit.kind !== "comment" ? targetOf(hit) : { point: snapPt(p) });
      return;
    }
    if (hit && hit.kind === "comment") { focusComment(hit.id); return; }
    if (viewing) {  // an earlier state is read-only: select and look, no moves
      if (hit) select([hit], event.shiftKey);
      return;
    }
    svg.setPointerCapture(event.pointerId);
    if (hit && hit.kind === "instance") {
      if (!isSel("instance", hit.id)) select([hit], event.shiftKey);
      gesture = { kind: "move", start: snapPt(p), delta: [0, 0], instances: selected("instance") };
      return;
    }
    if (hit && (hit.kind === "wire" || hit.kind === "label" || hit.kind === "port")) { select([hit], event.shiftKey); return; }
    gesture = { kind: "marquee", start: p, current: null, screen: [event.clientX, event.clientY], additive: event.shiftKey };
  });

  svg.addEventListener("pointermove", (event) => {
    if (!shown) return;
    const p = toSchematic(event);
    cursor = snapPt(p);
    if (!gesture) {
      if (mode !== "select") redrawOverlay();
      setStatus();
      return;
    }
    if (gesture.kind === "sketch") {
      gesture.points.push(p);
      redrawOverlay();
      el("polyline", { points: gesture.points.map(S).join(" "), fill: "none", stroke: "var(--highlight)",
        "stroke-width": 3, "vector-effect": "non-scaling-stroke", "pointer-events": "none" }, overlayLayer);
    } else if (gesture.kind === "pan") {
      const rect = svg.getBoundingClientRect();
      view.x = gesture.vx - (event.clientX - gesture.x) * view.w / rect.width;
      view.y = gesture.vy - (event.clientY - gesture.y) * view.h / rect.height;
      setView();
    } else if (gesture.kind === "marquee") {
      if (Math.hypot(event.clientX - gesture.screen[0], event.clientY - gesture.screen[1]) > 4) { gesture.current = p; redrawOverlay(); }
    } else if (gesture.kind === "move") {
      const delta = [snap(p[0] - gesture.start[0]), snap(p[1] - gesture.start[1])];
      if (!same(delta, gesture.delta)) {
        gesture.delta = delta;
        if (delta[0] || delta[1]) preview(gesture.instances.map((i) => ({ op: "move", instance: i, by: delta })));
        else { previewSeq++; shown = state; draw(); }
      }
    }
    setStatus();
  });

  svg.addEventListener("pointerup", async () => {
    const g = gesture;
    gesture = null;
    svg.classList.remove("panning");
    if (!g) return;
    if (g.kind === "sketch") {
      if (g.points.length > 1) await addComment({ point: g.points[0] }, { units: "schematic", strokes: [g.points] });
      draw();
      return;
    }
    if (g.kind === "marquee") {
      if (g.current) marqueeSelect(g.start, g.current, g.additive);
      else select([], false);
    } else if (g.kind === "move") {
      previewSeq++;
      if (g.delta[0] || g.delta[1]) await commit(g.instances.map((i) => ({ op: "move", instance: i, by: g.delta })), "Moved");
      else { shown = state; draw(); }
    }
  });

  svg.addEventListener("pointercancel", () => {
    if (gesture && gesture.kind === "sketch") { gesture = null; draw(); }
  });

  svg.addEventListener("dblclick", (event) => {
    if (mode === "wire" && draft) { event.preventDefault(); finishWire({ kind: "point", at: draft.points[draft.points.length - 1] }); }
  });

  svg.addEventListener("wheel", (event) => {
    event.preventDefault();
    const rect = svg.getBoundingClientRect();
    const fx = (event.clientX - rect.left) / rect.width, fy = (event.clientY - rect.top) / rect.height;
    const k = Math.exp(event.deltaY * 0.0015);
    const px = view.x + fx * view.w, py = view.y + fy * view.h;
    view.w *= k; view.h *= k; view.x = px - fx * view.w; view.y = py - fy * view.h;
    setView();
    if (mode !== "select") redrawOverlay();
  }, { passive: false });

  window.addEventListener("keydown", (event) => {
    if (STATIC || (event.target.closest && event.target.closest("input, textarea"))) return;
    const ctrl = event.ctrlKey || event.metaKey;
    const k = event.key;
    if (k === " ") { spaceDown = true; event.preventDefault(); return; }
    if (ctrl && (k === "z" || k === "Z")) { event.preventDefault(); run(event.shiftKey ? "redo" : "undo"); return; }
    if (ctrl && (k === "y" || k === "Y")) { event.preventDefault(); run("redo"); return; }
    if (ctrl || event.altKey) return;
    if (designBrowser && designBrowser.isOpen()) { if (k === "Escape") designBrowser.close(); return; }
    if (designBrowser && (k === "o" || k === "O")) { designBrowser.open(); return; }
    if (designBrowser && (k === "[" || k === "]")) { designBrowser.step(k === "[" ? -1 : 1); return; }
    if (pageMode === "symbol") { if (k === "f" || k === "F") fit(symbolBounds()); return; }
    if (k === "Escape") {
      if (draft) { draft = null; draw(); setStatus(); }
      else if (mode !== "select") setMode("select");
      else select([], false);
    } else if (k === "w" || k === "W") setMode("wire");
    else if (k === "l" || k === "L") setMode("label");
    else if (k === "s" || k === "S") setMode("select");
    else if (k === "r" || k === "R") run("rotate", event.shiftKey);
    else if (k === "m" || k === "M") run("mirror", event.shiftKey);
    else if (k === "Delete" || k === "Backspace") {
      event.preventDefault();
      if (mode === "wire" && draft) { if (draft.points.length > 1) draft.points.pop(); else draft = null; draw(); }
      else run("delete");
    } else if (k === "Enter" && mode === "wire" && draft && cursor) finishWire(snapTarget(cursor));
    else if (k === "/" && draft) { draft.verticalFirst = !draft.verticalFirst; draw(); }
    else if (k === "f" || k === "F") fit(bounds());
    else if (k === "y" || k === "Y") setPageMode("symbol");
    else if (k === "c" || k === "C") run("comment");
    else if (k === ",") stepHistory(-1);
    else if (k === ".") stepHistory(1);
  });
  window.addEventListener("keyup", (event) => { if (event.key === " ") spaceDown = false; });

  // ---------- panel ----------
  function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]); }

  function renderPanel() {
    const { circuit, check, file } = state;
    document.getElementById("title").textContent = `${circuit.library || ""} / ${circuit.cell || ""}`;
    document.getElementById("file").textContent = file;
    const cmp = check.comparison;
    document.getElementById("status").innerHTML =
      `<span class="badge ${cmp.status}">${cmp.status === "pass" ? "Matches declared terms" : "Mismatch"}</span> ` +
      `<span class="muted">${cmp.matched} / ${cmp.total} terminals</span>` +
      (cmp.mismatches.length ? "<div style='margin-top:6px'>" + cmp.mismatches.map((m) =>
        `<div class="issue error"><span class="sev">${esc(m.status)}</span>${esc(m.instance)}.${esc(m.terminal)}: declared ${esc(m.declared)}, drawn ${esc(m.derived)}${(m.missing || []).length ? ` · missing ${esc(m.missing.join(", "))}` : ""}${(m.extra || []).length ? ` · extra ${esc(m.extra.join(", "))}` : ""}</div>`).join("") + "</div>" : "");
    const issuesBox = document.getElementById("issues");
    if (!check.issues.length) issuesBox.innerHTML = "<span class='muted'>None</span>";
    else {
      issuesBox.innerHTML = "";
      check.issues.forEach((issue) => {
        const div = document.createElement("div");
        div.className = `issue ${issue.severity}`;
        const where = issue.pin || issue.instance || issue.text || (issue.instances || []).join(" / ") ||
          (issue.nets || []).join(" / ") || issue.id || (issue.wire !== undefined ? `wire ${issue.wire}` : "");
        div.innerHTML = `<span class="sev">${esc(issue.kind)}</span>${esc(where)}`;
        div.addEventListener("click", () => {
          const point = issue.point || (issue.label !== undefined ? circuit.routing.labels[issue.label].xy : null);
          if (point) zoomTo(point, 4);
        });
        issuesBox.appendChild(div);
      });
    }
    document.getElementById("netlist").textContent = check.netlist_text;
    renderSelection();
    renderComments();
    renderReference();
  }

  function renderComments() {
    const box = document.getElementById("comments");
    const list = (state.comments || []).slice().sort((a, b) => (a.status === "open" ? 0 : 1) - (b.status === "open" ? 0 : 1));
    const open = list.filter((c) => c.status === "open").length;
    document.getElementById("comments-count").textContent = open ? `${open} open` : "";
    if (!list.length) { box.innerHTML = "<span class='muted'>None. Select something and press C (or the Comment button) to ask for a change.</span>"; return; }
    box.innerHTML = "";
    for (const c of list) {
      const div = document.createElement("div");
      div.className = `comment ${c.status}`;
      div.id = `comment-${c.id}`;
      const k = Object.keys(c.target)[0];
      const where = k === "point" ? `point ${c.target.point.join(", ")}` : `${k} ${c.target[k]}`;
      div.innerHTML = `<div><b>${esc(c.id)}</b> <span class="muted">${esc(where)} · ${esc(c.author || "")}</span></div>` +
        `<div>${esc(c.text)}</div>` +
        (c.status === "resolved" ? `<div class="muted">✓ ${esc(c.resolution || "")} <span>(${esc(c.resolved_by || "")})</span></div>` : "") +
        `<div class="row"><button type="button" data-act="${c.status === "open" ? "resolve" : "reopen"}">${c.status === "open" ? "Resolve" : "Reopen"}</button></div>`;
      div.addEventListener("click", (event) => {
        const act = event.target.dataset && event.target.dataset.act;
        if (act === "resolve") {
          const note = window.prompt("What was done?", ""); if (note === null) return;
          post(api("/api/comments/resolve"), { id: c.id, note, author: "reviewer" }).then(load);
        } else if (act === "reopen") {
          const text = window.prompt("Why reopen?", "") || "";
          post(api("/api/comments/reopen"), { id: c.id, text }).then(load);
        } else {
          const at = commentAnchor(c); if (at) zoomTo(at, 5);
        }
      });
      box.appendChild(div);
    }
  }

  function focusComment(id) {
    const node = document.getElementById(`comment-${id}`);
    if (node) { node.scrollIntoView({ block: "center" }); node.classList.add("flash"); setTimeout(() => node.classList.remove("flash"), 1200); }
  }

  function renderReference() {
    const box = document.getElementById("reference");
    const ref = state.reference;
    if (!ref) { box.innerHTML = "<span class='muted'>No reference netlist.</span>"; return; }
    if (ref.error) { box.innerHTML = `<span class='muted'>${esc(ref.error)}</span>`; return; }
    const placed = new Set(shown.circuit.instances.map((i) => i.name));
    const wrong = new Set(shown.check.comparison.mismatches.map((m) => m.instance));
    const chosen = new Set(selected("instance"));
    box.innerHTML = ref.devices.map((d) => {
      const cls = !placed.has(d.name) ? "missing" : wrong.has(d.name) ? "wrong" : "ok";
      return `<div class="ref ${cls}${chosen.has(d.name) ? " chosen" : ""}" data-name="${esc(d.name)}" title="${cls === "missing" ? "not placed yet" : cls === "wrong" ? "placed, connections not complete" : "placed and connected as declared"}">${esc(d.line)}</div>`;
    }).join("");
    box.querySelectorAll(".ref").forEach((row) => row.addEventListener("click", () => {
      const name = row.dataset.name;
      const inst = shown.circuit.instances.find((i) => i.name === name);
      if (!inst) { toast(`${name} is not placed yet`, "err"); return; }
      select([{ kind: "instance", id: name }], false);
      hlNets = new Set(Object.values(shown.check.terminals[name] || {}));
      draw();
      const b = placedBox(inst, shown.symbols);
      zoomTo([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2], 6);
    }));
  }

  // ---------- history ----------
  async function loadHistory() {
    try { historyList = (await (await fetch(api("/api/history"), { cache: "no-store" })).json()).states || []; } catch { historyList = []; }
    const slider = document.getElementById("history-slider");
    slider.max = Math.max(historyList.length - 1, 0);
    if (!viewing) slider.value = slider.max;
    renderHistoryLabel();
  }

  function renderHistoryLabel() {
    const slider = document.getElementById("history-slider");
    const item = historyList[+slider.value];
    document.getElementById("history-label").textContent = item
      ? `${+slider.value + 1} / ${historyList.length} · revision ${item.revision} · ${item.parts} parts, ${item.wires} wires${item.current ? " (current)" : " (read-only)"}`
      : "–";
    document.getElementById("history-restore").disabled = !viewing;
    document.getElementById("history-back").disabled = !viewing;
  }

  async function showHistory(index) {
    const last = historyList.length - 1;
    if (index >= last || index < 0) { viewing = null; shown = state; }
    else {
      const snap = await (await fetch(api(`/api/history?index=${index}`), { cache: "no-store" })).json();
      if (snap.error) { toast(snap.error, "err"); return; }
      viewing = { index }; shown = snap;
    }
    document.getElementById("history-slider").value = viewing ? index : last;
    document.body.classList.toggle("viewing-history", !!viewing);
    renderHistoryLabel(); setStatus(); draw();
  }

  function stepHistory(delta) {
    const slider = document.getElementById("history-slider");
    showHistory(Math.min(Math.max(+slider.value + delta, 0), historyList.length - 1));
  }

  document.getElementById("history-slider").addEventListener("input", (e) => showHistory(+e.target.value));
  document.getElementById("history-back").addEventListener("click", () => showHistory(historyList.length - 1));
  document.getElementById("history-restore").addEventListener("click", async () => {
    if (!viewing) return;
    const r = await post(api("/api/restore"), { index: viewing.index });
    if (r.error) { toast(r.error.message, "err"); return; }
    toast(`Restored state ${viewing.index + 1} as revision ${r.revision} (undo reverts it)`, "ok");
    viewing = null; document.body.classList.remove("viewing-history");
    await load();
  });

  function renderSelection() {
    const box = document.getElementById("selection");
    if (!shown || !selection.length) { box.innerHTML = "<span class='muted'>Click a part, wire or label.</span>"; return; }
    if (selection.length > 1) { box.innerHTML = `<span class="muted">${selection.length} objects selected</span>`; return; }
    const item = selection[0];
    if (item.kind === "instance") {
      const inst = shown.circuit.instances.find((i) => i.name === item.id);
      if (!inst) { box.innerHTML = ""; return; }
      const drawn = shown.check.terminals[inst.name] || {};
      const rows = Object.entries(drawn).map(([t, n]) => {
        const declared = (inst.terms || {})[t];
        const ok = declared === n || (n.startsWith("net_auto_") && declared);
        return `<dt>${esc(t)}</dt><dd>${esc(n)}${ok ? "" : ` <span style="color:var(--err)">(declared ${esc(declared)})</span>`}</dd>`;
      }).join("");
      box.innerHTML = `<dl class="kv"><dt>instance</dt><dd>${esc(inst.name)}</dd><dt>master</dt><dd>${esc(key(inst))}</dd>` +
        `<dt>xy</dt><dd>${esc(inst.placement.xy.join(", "))}</dd><dt>orient</dt><dd>${esc(inst.placement.orientation)}</dd>${rows}</dl>`;
    } else if (item.kind === "wire") {
      const index = shown.circuit.routing.wires.findIndex((w) => w.id === item.id);
      const net = shown.check.wire_nets[index];
      box.innerHTML = `<dl class="kv"><dt>wire</dt><dd>${esc(item.id)}</dd><dt>net</dt><dd>${esc(net)}</dd>` +
        `<dt>pins</dt><dd>${(shown.check.nets[net] || []).map(esc).join("<br>") || "–"}</dd></dl>`;
    } else if (item.kind === "port") {
      const port = (shown.circuit.ports || {})[item.id];
      box.innerHTML = port ? `<dl class="kv"><dt>pin</dt><dd>${esc(item.id)}</dd><dt>direction</dt><dd>${esc(port.direction)}</dd>` +
        `<dt>xy</dt><dd>${esc(port.placement.xy.join(", "))}</dd><dt>pins on net</dt><dd>${(shown.check.nets[item.id] || []).map(esc).join("<br>") || "–"}</dd></dl>` : "";
    } else {
      const label = shown.circuit.routing.labels.find((l) => l.id === item.id);
      box.innerHTML = `<dl class="kv"><dt>label</dt><dd>${esc(item.id)}</dd><dt>net</dt><dd>${esc(label ? label.net : "")}</dd></dl>`;
    }
  }

  function zoomTo(point, size) {
    const aspect = view.w / view.h;
    Object.assign(view, { w: size * aspect, h: size, x: point[0] - size * aspect / 2, y: -point[1] - size / 2 });
    setView();
  }

  // ---------- toolbar ----------
  document.querySelectorAll("[data-mode]").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
  document.querySelectorAll("[data-cmd]").forEach((b) => b.addEventListener("click", (e) => run(b.dataset.cmd, e.shiftKey)));
  document.getElementById("fit").addEventListener("click", () => fit(pageMode === "symbol" ? symbolBounds() : bounds()));
  document.getElementById("toggle-symbol").addEventListener("click", () => setPageMode(pageMode === "symbol" ? "schematic" : "symbol"));
  for (const [id, k] of [["toggle-anchors", "anchors"], ["toggle-labels", "labels"]]) {
    const button = document.getElementById(id);
    button.addEventListener("click", () => { show[k] = !show[k]; button.setAttribute("aria-pressed", String(show[k])); draw(); });
  }
  window.addEventListener("resize", () => shown && fit(bounds()));

  // ---------- loading ----------
  async function load() {
    const errorBox = document.getElementById("error");
    try {
      const response = await fetch(api("/api/state"), { cache: "no-store" });
      const payload = await response.json();
      if (payload.error) throw new Error(payload.error);
      state = payload;
      if (!gesture && !viewing) shown = state;
      const ids = new Set([...state.circuit.instances.map((i) => "instance:" + i.name),
        ...state.circuit.routing.wires.map((w) => "wire:" + w.id), ...state.circuit.routing.labels.map((l) => "label:" + l.id),
        ...Object.keys(state.circuit.ports || {}).map((p) => "port:" + p)]);
      selection = selection.filter((s) => ids.has(`${s.kind}:${s.id}`));
      updateHighlight();
      errorBox.style.display = "none";
      draw();
      renderPanel();
      if (!STATIC) loadHistory();
      if (pageMode === "symbol") { await loadSymbol(); if (!fitted || STATIC) { fit(symbolBounds()); fitted = true; } draw(); }
      document.body.dataset.ready = "1";
    } catch (error) {
      errorBox.textContent = "Cannot load circuit: " + error.message;
      errorBox.style.display = "block";
      document.body.dataset.ready = "error";
    }
  }

  // Read-only hook for the browser smoke test (tools/browser_check.mjs).
  window.__canvas = { get selection() { return selection.slice(); }, get mode() { return mode; },
    get state() { return state; }, get busy() { return busy; }, redraw: () => draw() };

  // Design browser: one server, many designs; the choice lives in the URL (?design=NAME).
  async function initDesigns() {
    let names = [];
    try { names = (await (await fetch("/api/designs", { cache: "no-store" })).json()).designs || []; } catch { names = []; }
    if (!DESIGN && names.length > 1) {
      DESIGN = names[0];
      const url = new URL(location.href); url.searchParams.set("design", DESIGN); history.replaceState(null, "", url);
    }
    const nav = document.getElementById("design-nav");
    if (names.length > 1 && nav && (!STATIC || params.get("browse") === "1")) {
      const go = (name) => {
        if (!name || name === DESIGN) return;
        const url = new URL(location.href); url.searchParams.set("design", name); url.searchParams.delete("browse");
        location.href = url.toString();
      };
      designBrowser = window.DesignBrowser({
        container: document.getElementById("stage"), indexUrl: "/api/design-index", current: () => DESIGN, go,
        describe(c) {
          const state = c.check !== "pass" || c.errors || c.build === "failed" ? "problem"
            : c.build === "verified" ? "verified" : "ok";
          const when = c.built_at ? ` ${c.built_at.slice(4, 8).replace(/(..)(..)/, "$1-$2")}` : "";
          const status = c.check === "unreadable" ? "unreadable" : c.check !== "pass" || c.errors ? "check fails"
            : c.build ? `${c.build}${when}` : "not built";
          return { state, tags: c.devices || [], meta: `${c.instances} parts · ${c.wires} wires`, status };
        },
        thumbnail(svgEl, c) {
          const mk = (tag, attrs) => { const e = document.createElementNS(NS, tag);
            for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); svgEl.appendChild(e); return e; };
          if (!c.bbox) { mk("text", { x: 80, y: 52, fill: "#9aa1ad", "font-size": 11, "text-anchor": "middle" }).textContent =
            c.check === "unreadable" ? "unreadable" : "empty"; return; }
          const f = window.DesignBrowser.frame(c.bbox), css = getComputedStyle(document.body);  // SVG attributes take no var()
          const wire = css.getPropertyValue("--wire").trim(), device = css.getPropertyValue("--device").trim();
          for (const pts of c.paths) mk("polyline", { points: pts.map((p) => `${f.x(p[0])},${f.y(p[1])}`).join(" "),
            fill: "none", stroke: wire, "stroke-width": 0.8 });
          for (const [x0, y0, x1, y1] of c.boxes) mk("rect", { x: f.x(x0), y: f.y(y1), width: Math.max((x1 - x0) * f.k, 0.8),
            height: Math.max((y1 - y0) * f.k, 0.8), fill: "none", stroke: device, "stroke-width": 0.9 });
        },
      });
      nav.style.display = "";
      const button = document.getElementById("design-button");
      button.textContent = `${window.DesignBrowser.shortName(DESIGN, 34)} ▾`;
      button.title = `${DESIGN}: browse designs (O)`;
      button.addEventListener("click", () => designBrowser.toggle());
      document.getElementById("design-prev").addEventListener("click", () => designBrowser.step(-1));
      document.getElementById("design-next").addEventListener("click", () => designBrowser.step(1));
      if (params.get("browse") === "1") {  // open once; the URL loses ?browse so a reload or pick does not reopen it
        designBrowser.open();
        const url = new URL(location.href); url.searchParams.delete("browse"); history.replaceState(null, "", url);
      }
    }
    if (DESIGN) document.title = `${DESIGN} — Virtuoso Draw`;
  }

  setMode("select");
  await initDesigns();
  if (pageMode === "symbol") { document.body.classList.add("symbol-mode"); }
  await load();
  if (pageMode === "symbol") await setPageMode("symbol");
  if (!STATIC) {
    const events = new EventSource(api("/api/events"));
    let first = true;
    events.onmessage = () => { if (first) { first = false; return; } if (!gesture && !busy) load(); };
  }
})();
