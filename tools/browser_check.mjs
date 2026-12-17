// End-to-end smoke test of browser editing through Chrome DevTools Protocol.
// Usage: node tools/browser_check.mjs URL OUT_PNG [PART] [PIN]
//   PART: a part to drag, rotate and comment on; PIN (INST.TERM): where a test wire starts.
// Drives a real headless Chrome: drag-move, rotate, undo/redo, draw a wire,
// marquee-select and delete, comment on a part, step through history, follow a
// reference netlist line, then saves a screenshot. Exits non-zero on failure.
import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const [url, outPng, PART = "R1", PIN = "C1.MINUS"] = process.argv.slice(2);
const [PIN_INST, PIN_TERM] = PIN.split(".");
const port = 9300 + Math.floor(Math.random() * 500);
const chrome = spawn("google-chrome", ["--headless=new", "--disable-gpu", "--no-first-run", `--remote-debugging-port=${port}`,
  `--user-data-dir=${mkdtempSync(join(tmpdir(), "cdp-"))}`, "--window-size=1600,1000", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws, seq = 0;
const pending = new Map();
const results = [];
function send(method, params = {}) {
  const id = ++seq;
  ws.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}
async function evaluate(expr) {
  const r = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
  return r.result.value;
}
async function mouse(type, x, y, extra = {}) {
  await send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: 1, ...extra });
}
async function click(x, y, extra = {}) { await mouse("mousePressed", x, y, extra); await mouse("mouseReleased", x, y, extra); await sleep(60); }
async function drag(x0, y0, x1, y1) {
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x0, y: y0, buttons: 0 });
  await mouse("mousePressed", x0, y0);
  for (let i = 1; i <= 8; i++) { await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x0 + (x1 - x0) * i / 8, y: y0 + (y1 - y0) * i / 8, buttons: 1, button: "left" }); await sleep(40); }
  await sleep(300);
  await mouse("mouseReleased", x1, y1);
}
async function key(k, code, modifiers = 0, text) {
  await send("Input.dispatchKeyEvent", { type: "keyDown", key: k, code, modifiers, text, windowsVirtualKeyCode: k.length === 1 ? k.toUpperCase().charCodeAt(0) : (k === "Enter" ? 13 : k === "Delete" ? 46 : 27) });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key: k, code, modifiers });
}
async function idle() { for (let i = 0; i < 100; i++) { if (!(await evaluate("window.__canvas.busy"))) break; await sleep(50); } await sleep(250); }
const st = () => evaluate("window.__canvas.state");
function check(name, ok, detail = "") { results.push({ name, ok, detail }); console.log(`${ok ? "PASS" : "FAIL"} ${name} ${detail}`); }
async function screenOf(selector) {
  return evaluate(`(() => { const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()`);
}
async function screenOfPoint(p) {
  return evaluate(`(() => { const svg = document.getElementById("svg"); const pt = svg.createSVGPoint(); pt.x = ${p[0]}; pt.y = ${-p[1]}; const s = pt.matrixTransform(svg.getScreenCTM()); return [s.x, s.y]; })()`);
}

try {
  let target;
  for (let i = 0; i < 50 && !target; i++) {
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === "page"); } catch { await sleep(200); }
  }
  ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener("open", r));
  ws.addEventListener("message", (m) => {
    const d = JSON.parse(m.data);
    if (d.id && pending.has(d.id)) { pending.get(d.id).resolve(d.result || {}); pending.delete(d.id); }
    // Answer prompt() dialogs (comment text, notes) like a reviewer typing.
    if (d.method === "Runtime.exceptionThrown") console.error("page error:", d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text);
    if (d.method === "Page.javascriptDialogOpening") send("Page.handleJavaScriptDialog", { accept: true, promptText: "please move this up" });
  });
  await send("Page.enable"); await send("Runtime.enable");
  await send("Page.navigate", { url });
  for (let i = 0; i < 100; i++) { if ((await evaluate("document.body.dataset.ready || ''")) === "1") break; await sleep(100); }

  // 1. Drag-move PART to the right.
  let s0 = await st();
  const before = s0.circuit.instances.find((i) => i.name === PART).placement.xy;
  const [x, y] = await screenOf(`[data-hit="instance"][data-id="${PART}"]`);
  await drag(x, y, x + 120, y); await idle();
  let s1 = await st();
  const after = s1.circuit.instances.find((i) => i.name === PART).placement.xy;
  check("drag moves the part on grid", after[0] > before[0] && after[1] === before[1] && Math.abs(after[0] / 0.0625 - Math.round(after[0] / 0.0625)) < 1e-9, `${before} -> ${after}`);
  check("netlist still matches after drag", s1.check.comparison.status === "pass");

  // 2. Rotate the selected part with R, then undo and redo (relative to its starting orientation).
  const startOrient = (await st()).circuit.instances.find((i) => i.name === PART).placement.orientation;
  await key("r", "KeyR", 0, "r"); await idle();
  let s2 = await st();
  const rotated = s2.circuit.instances.find((i) => i.name === PART).placement.orientation;
  check("R rotates the selected part", rotated !== startOrient, `${startOrient} -> ${rotated}`);
  check("netlist still matches after rotate", s2.check.comparison.status === "pass");
  await key("z", "KeyZ", 2); await idle();
  check("Ctrl+Z undoes the rotation", (await st()).circuit.instances.find((i) => i.name === PART).placement.orientation === startOrient);
  await key("y", "KeyY", 2); await idle();
  check("Ctrl+Y redoes it", (await st()).circuit.instances.find((i) => i.name === PART).placement.orientation === rotated);
  await key("z", "KeyZ", 2); await idle();

  // 3. Draw a wire from C_TERM_N.MINUS down-left to a free point (Enter finishes).
  await key("Escape", "Escape"); await key("w", "KeyW", 0, "w");
  const s3 = await st();
  const pin = s3.check.anchors.find((a) => a.instance === PIN_INST && a.terminal === PIN_TERM).point;
  const [px, py] = await screenOfPoint(pin);
  const [qx, qy] = await screenOfPoint([pin[0] - 0.5, pin[1] - 0.75]);
  const wiresBefore = s3.circuit.routing.wires.length;
  await click(px, py);
  await send("Input.dispatchMouseEvent", { type: "mouseMoved", x: qx, y: qy, buttons: 0 });
  await key("Enter", "Enter"); await idle();
  const s4 = await st();
  const added = s4.circuit.routing.wires.slice(-1)[0];
  check("wire tool adds a wire starting at the pin", s4.circuit.routing.wires.length === wiresBefore + 1 &&
    JSON.stringify(added.points[0]) === JSON.stringify({ instance: PIN_INST, terminal: PIN_TERM }), JSON.stringify(added.points));
  check("new wire is orthogonal", s4.check.wire_points.slice(-1)[0].every((p, i, a) => i === 0 || p[0] === a[i - 1][0] || p[1] === a[i - 1][1]));
  await key("Escape", "Escape"); await key("Escape", "Escape");

  // 4. Marquee-select around the new wire end (crossing, right to left) and delete.
  const end = s4.check.wire_points.slice(-1)[0].slice(-1)[0];
  const [ex, ey] = await screenOfPoint(end);
  await drag(ex + 15, ey - 15, ex - 15, ey + 15); await idle();
  const sel = await evaluate("window.__canvas.selection");
  check("crossing marquee selects the new wire", sel.some((s) => s.kind === "wire" && s.id === added.id), JSON.stringify(sel));
  await key("Delete", "Delete"); await idle();
  check("Delete removes it", !(await st()).circuit.routing.wires.some((w) => w.id === added.id));

  // 5. Comment on the part with C; a numbered marker appears and the comment is stored.
  await key("Escape", "Escape");
  const [cx, cy] = await screenOf(`[data-hit="instance"][data-id="${PART}"]`);
  await click(cx, cy); await idle();
  await key("c", "KeyC", 0, "c"); await idle(); await sleep(300); await idle();
  const s5 = await st();
  const comment = (s5.comments || []).find((c) => c.target.instance === PART && c.status === "open");
  check("C adds a review comment on the selection", !!comment && comment.text === "please move this up", JSON.stringify(s5.comments));
  check("the comment shows as a marker", await evaluate(`!!document.querySelector('[data-hit="comment"]')`));

  // 6. History: step back (read-only view), then forward to the current state.
  const steps = await evaluate("+document.getElementById('history-slider').max");
  check("history lists the saved states", steps >= 3, String(steps));
  await key(",", "Comma", 0, ","); await sleep(400);
  check(", shows an earlier state read-only", await evaluate("document.body.classList.contains('viewing-history')"));
  await evaluate("document.getElementById('history-back').click()"); await sleep(300);
  check("Back to current leaves the read-only view", !(await evaluate("document.body.classList.contains('viewing-history')")));

  // 7. Reference netlist: clicking a line selects that part.
  const refName = await evaluate(`(document.querySelector('.ref.ok') || {}).dataset?.name || ""`);
  if (refName) {
    await evaluate(`document.querySelector('.ref.ok').click()`); await sleep(200);
    const sel7 = await evaluate("window.__canvas.selection");
    check("a reference line selects its part", sel7.some((x) => x.kind === "instance" && x.id === refName), refName);
  }

  // 8. Symbol view (designs with pins): switch, move a pin to another side from the panel, switch back.
  if (Object.keys((await st()).circuit.ports || {}).length) {
    await evaluate("document.getElementById('toggle-symbol').click()"); await sleep(600);
    check("the Symbol button shows the symbol", await evaluate("document.body.classList.contains('symbol-mode')"));
    if (!(await evaluate("!!document.querySelector('#symbol-panel tr[data-pin]')"))) {
      await evaluate("document.getElementById('sym-create').click()"); await sleep(800);
    }
    const pin = await evaluate("document.querySelector('#symbol-panel tr[data-pin]').dataset.pin");
    await evaluate(`(() => { const s = document.querySelector('#symbol-panel tr[data-pin="${pin}"] select');
      s.value = s.value === "top" ? "bottom" : "top"; s.dispatchEvent(new Event("change")); })()`);
    await sleep(800);
    const sym = await evaluate(`fetch(location.pathname.replace(/[^/]*$/, "") + "api/symbol" + location.search).then((r) => r.json())`);
    check("a side chosen in the panel moves the pin", ["top", "bottom"].includes(sym.spec.pins[pin].side), JSON.stringify(sym.spec.pins[pin]));
    await evaluate("document.getElementById('toggle-symbol').click()"); await sleep(400);
    check("the button switches back to the schematic", !(await evaluate("document.body.classList.contains('symbol-mode')")));
  }

  const shot = await send("Page.captureScreenshot", { format: "png" });
  writeFileSync(outPng, Buffer.from(shot.data, "base64"));
} catch (error) {
  check("driver", false, String(error && error.stack || error));
} finally {
  try { ws && ws.close(); } catch {}
  chrome.kill();
  const failed = results.filter((r) => !r.ok).length;
  console.log(`${results.length - failed}/${results.length} checks passed`);
  process.exit(failed ? 1 : 0);
}
