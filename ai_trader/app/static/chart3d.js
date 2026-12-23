/* 3D charts for the whole app, built with three.js.
   - Chart3D.candles(box, readout, ind): 5-minute candlesticks as lit 3D bars with volume,
     VWAP/EMA tubes, entry/stop/target planes and trade markers.
   - Chart3D.line(box, series, opts): line charts (equity, backtests, housing) as glowing
     3D ribbons with a shaded wall underneath; several series sit side by side in depth.
   Text (prices, dates, tooltips) is real HTML laid over the scene, so it stays sharp and
   readable at any angle. One switch (the "3D" button in the top bar) turns every chart
   between the angled 3D view and a straight-on flat view; the choice is remembered.
   Rendering only happens when something changes or the camera is moving, and charts off
   screen don't render at all. Without WebGL the 2D charts are used instead. */

import * as T from "./vendor/three.js";

const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim() || "#888";
const color = (n) => new T.Color(css(n));
const W = 100;                       // world width of every chart
const VIEW_3D = { yaw: -0.3, pitch: 0.2 };
const VIEW_FLAT = { yaw: 0, pitch: 0 };

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const rad = (d) => d * Math.PI / 180;

// Many boxes merged into one mesh with per-box colours (one draw call for hundreds of candles).
// boxes: [{x, y, z, w, h, d, c: Color}]
function mergedBoxes(boxes, material) {
  const tpl = new T.BoxGeometry(1, 1, 1), tp = tpl.attributes.position.array, tn = tpl.attributes.normal.array, ti = tpl.index.array, nv = tp.length / 3;
  const pos = new Float32Array(boxes.length * tp.length), nor = new Float32Array(boxes.length * tn.length), col = new Float32Array(boxes.length * nv * 3);
  const idx = new (boxes.length * nv > 65535 ? Uint32Array : Uint16Array)(boxes.length * ti.length);
  boxes.forEach((b, k) => {
    const o = k * tp.length;
    for (let v = 0; v < nv; v++) {
      pos[o + v * 3] = tp[v * 3] * b.w + b.x; pos[o + v * 3 + 1] = tp[v * 3 + 1] * b.h + b.y; pos[o + v * 3 + 2] = tp[v * 3 + 2] * b.d + b.z;
      nor[o + v * 3] = tn[v * 3]; nor[o + v * 3 + 1] = tn[v * 3 + 1]; nor[o + v * 3 + 2] = tn[v * 3 + 2];
      col[o + v * 3] = b.c.r; col[o + v * 3 + 1] = b.c.g; col[o + v * 3 + 2] = b.c.b;
    }
    for (let i = 0; i < ti.length; i++) idx[k * ti.length + i] = ti[i] + k * nv;
  });
  tpl.dispose();
  const g = new T.BufferGeometry();
  g.setAttribute("position", new T.BufferAttribute(pos, 3)); g.setAttribute("normal", new T.BufferAttribute(nor, 3));
  g.setAttribute("color", new T.BufferAttribute(col, 3)); g.setIndex(new T.BufferAttribute(idx, 1));
  material.vertexColors = true;
  return new T.Mesh(g, material);
}

// A round tube through a list of points (the lines mostly run left to right, so the
// ring around each point lies across the x axis).
function tubeGeometry(points, r, sides = 6) {
  const pos = [], idx = [];
  for (const p of points) for (let a = 0; a < sides; a++) { const t = a / sides * Math.PI * 2; pos.push(p.x, p.y + r * Math.cos(t), p.z + r * Math.sin(t)); }
  for (let i = 1; i < points.length; i++) for (let a = 0; a < sides; a++) {
    const b = (a + 1) % sides, p0 = (i - 1) * sides, p1 = i * sides;
    idx.push(p0 + a, p1 + a, p0 + b, p0 + b, p1 + a, p1 + b);
  }
  const g = new T.BufferGeometry(); g.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); g.setIndex(idx); g.computeVertexNormals();
  return g;
}

function webgl() {
  try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); } catch { return false; }
}
const mode3d = () => localStorage.getItem("view3d") !== "0";

function niceTicks(lo, hi, n) {
  const span = hi - lo || 1, raw = span / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || raw;
  const out = []; for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(10));
  return out;
}
const parseT = (t) => new Date(String(t).replace(" ", "T"));

// ---------------------------------------------------------------------------
// Shared view: renderer, camera, lights, HTML label layer, tooltip, on-demand rendering.
// ---------------------------------------------------------------------------
class View {
  constructor(box, { height = 40, depth = 10 } = {}) {
    this.box = box; this.H = height; this.D = depth;
    box.replaceChildren();
    box.classList.add("c3d");
    this.renderer = new T.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    this.renderer.setPixelRatio(Math.min(2, devicePixelRatio || 1));
    this.renderer.outputColorSpace = T.SRGBColorSpace;
    this.canvas = this.renderer.domElement; this.canvas.className = "c3d-canvas";
    this.labels = document.createElement("div"); this.labels.className = "c3d-labels";
    this.tip = document.createElement("div"); this.tip.className = "c3d-tip"; this.tip.hidden = true;
    box.append(this.canvas, this.labels, this.tip);
    this.scene = new T.Scene();
    this.camera = new T.PerspectiveCamera(28, 2, 1, 2000);
    this.scene.add(new T.HemisphereLight(0xffffff, 0x223344, 1.1));
    const key = new T.DirectionalLight(0xffffff, 1.6); key.position.set(-40, 80, 90); this.scene.add(key);
    const rim = new T.DirectionalLight(0x88aaff, 0.6); rim.position.set(60, 20, -80); this.scene.add(rim);
    this.root = new T.Group(); this.scene.add(this.root);
    const v = mode3d() ? VIEW_3D : VIEW_FLAT;
    this.view = { ...v }; this.goal = { ...v };
    this.ray = new T.Raycaster();
    this.visible = true; this.pending = false; this.labelPool = []; this.labelUsed = 0;
    new ResizeObserver(() => this.resize()).observe(box);
    new IntersectionObserver((e) => { this.visible = e[0].isIntersecting; if (this.visible) this.dirty(); }).observe(box);
    this.onMode = () => { const m = mode3d() ? VIEW_3D : VIEW_FLAT; this.goal = { ...m }; this.dirty(); };
    addEventListener("view3d-change", this.onMode);
    addEventListener("theme-change", () => { this.rebuild(); });
    this.resize();
  }
  resize() {
    const w = this.box.clientWidth, h = this.box.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false); this.canvas.style.width = w + "px"; this.canvas.style.height = h + "px";
    this.camera.aspect = w / h; this.camera.updateProjectionMatrix(); this.dirty();
  }
  // fit the chart's bounding box (x -W/2..W/2, y 0..H) into the view, leaving room for labels
  place() {
    const { yaw, pitch } = this.view, cam = this.camera, f = Math.tan(rad(cam.fov / 2));
    const padL = this.padLeft || 0.06, padR = this.padRight || 0.1;
    const needW = (W / 2) * (1 + padL + padR) / (f * cam.aspect), needH = (this.H / 2) * 1.32 / f;
    const dist = Math.max(needW, needH) + this.D * 0.5;
    const target = new T.Vector3((padR - padL) * W / 2 * 0.9, this.H / 2, 0);
    cam.position.set(target.x + dist * Math.sin(yaw) * Math.cos(pitch), target.y + dist * Math.sin(pitch), dist * Math.cos(yaw) * Math.cos(pitch));
    cam.lookAt(target);
  }
  dirty() { if (!this.pending) { this.pending = true; requestAnimationFrame(() => this.frame()); } }
  frame() {
    this.pending = false;
    if (!this.visible || !this.box.isConnected) return;
    let moving = false;
    for (const k of ["yaw", "pitch"]) {
      const d = this.goal[k] - this.view[k];
      if (Math.abs(d) > 1e-4) { this.view[k] += REDUCED ? d : d * 0.16; moving = true; } else this.view[k] = this.goal[k];
    }
    this.place();
    this.renderer.render(this.scene, this.camera);
    this.labelUsed = 0; this.drawLabels(); this.hideUnusedLabels();
    if (moving) this.dirty();
  }
  // screen position of a world point, in CSS pixels
  screen(x, y, z = 0) {
    const v = new T.Vector3(x, y, z).project(this.camera);
    return { x: (v.x + 1) / 2 * this.box.clientWidth, y: (1 - v.y) / 2 * this.box.clientHeight };
  }
  label(text, x, y, z, cls = "", align = "left", dy = 0) {
    let n = this.labelPool[this.labelUsed];
    if (!n) { n = document.createElement("span"); this.labels.append(n); this.labelPool.push(n); }
    this.labelUsed++;
    const p = this.screen(x, y, z);
    if (n.textContent !== text) n.textContent = text;
    n.className = "c3d-l " + cls + " a-" + align; n.hidden = false;
    n.style.transform = `translate(${Math.round(p.x)}px, ${Math.round(p.y + dy)}px)`;
    return n;
  }
  hideUnusedLabels() { for (let i = this.labelUsed; i < this.labelPool.length; i++) this.labelPool[i].hidden = true; }
  // world point under the pointer on the z=0 plane
  pick(e) {
    const r = this.canvas.getBoundingClientRect();
    const ndc = new T.Vector2((e.clientX - r.left) / r.width * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    this.ray.setFromCamera(ndc, this.camera);
    const { origin: o, direction: d } = this.ray.ray;   // meet the z = 0 plane
    if (Math.abs(d.z) < 1e-6) return null;
    const t = -o.z / d.z;
    return t > 0 ? new T.Vector3(o.x + d.x * t, o.y + d.y * t, 0) : null;
  }
  clear() {
    for (const o of [...this.root.children]) {
      this.root.remove(o);
      o.traverse((m) => { if (m.geometry) m.geometry.dispose(); if (m.material) [].concat(m.material).forEach((x) => x.dispose()); });
    }
  }
  add(o) { this.root.add(o); return o; }
  // grid on the back wall and the floor
  grid(ticksY, toY, x0 = -W / 2, x1 = W / 2) {
    const pts = [], z = -this.D;
    for (const t of ticksY) { const y = toY(t); pts.push(x0, y, z, x1, y, z); }
    for (let i = 0; i <= 10; i++) { const x = x0 + (x1 - x0) * i / 10; pts.push(x, 0, z, x, 0, this.D * 0.6); }
    pts.push(x0, 0, z, x1, 0, z, x0, 0, this.D * 0.6, x1, 0, this.D * 0.6);
    const g = new T.BufferGeometry(); g.setAttribute("position", new T.Float32BufferAttribute(pts, 3));
    this.add(new T.LineSegments(g, new T.LineBasicMaterial({ color: color("--grid"), transparent: true, opacity: 0.9 })));
    const wall = new T.Mesh(new T.PlaneGeometry(x1 - x0, this.H * 1.08), new T.MeshBasicMaterial({ color: color("--card"), transparent: true, opacity: 0.35 }));
    wall.position.set((x0 + x1) / 2, this.H * 0.54, z - 0.05); this.add(wall);
  }
  tube(points, col, r = 0.32, opacity = 1) {
    if (points.length < 2) return null;
    const g = tubeGeometry(points, r);
    return this.add(new T.Mesh(g, new T.MeshStandardMaterial({ color: col, emissive: col, emissiveIntensity: 0.35, roughness: 0.4, metalness: 0.1, transparent: opacity < 1, opacity })));
  }
  showTip(html, x, y) {
    this.tip.replaceChildren(...html); this.tip.hidden = false;
    const bw = this.box.clientWidth, tw = this.tip.offsetWidth || 160;
    this.tip.style.left = Math.max(4, Math.min(bw - tw - 4, x + 14)) + "px"; this.tip.style.top = Math.max(4, y - 10) + "px";
  }
  rebuild() {}
  drawLabels() {}
}
function span(text, cls) { const s = document.createElement("span"); if (cls) s.className = cls; s.textContent = text; return s; }
function div(...kids) { const d = document.createElement("div"); d.append(...kids); return d; }

// common pointer handling: drag = action (pan or nothing), right-drag/shift-drag = rotate
function rotateDrag(view, e, start) {
  const dx = e.clientX - start.x, dy = e.clientY - start.y;
  view.goal.yaw = view.view.yaw = clamp(start.yaw - dx * 0.006, -1.2, 1.2);
  view.goal.pitch = view.view.pitch = clamp(start.pitch + dy * 0.004, -0.1, 0.9);
  view.dirty();
}

// ---------------------------------------------------------------------------
// Candlesticks
// ---------------------------------------------------------------------------
const PRICE0 = 11;  // price area starts above the volume band
class Candles3D extends View {
  constructor(box, readout, ind) {
    super(box, { height: 52, depth: 9 });
    this.readout = readout; this.ind = ind; this.data = null; this.count = 90; this.offset = 0; this.hoverI = null; this.hoverY = null;
    this.padLeft = 0.03; this.padRight = 0.13;
    const cv = this.canvas; cv.setAttribute("role", "img");
    cv.addEventListener("contextmenu", (e) => e.preventDefault());
    cv.addEventListener("wheel", (e) => { e.preventDefault(); this.zoom(e.deltaY > 0 ? 1.15 : 1 / 1.15); }, { passive: false });
    let drag = null, pinch = null; const pts = new Map();
    cv.addEventListener("pointerdown", (e) => {
      cv.setPointerCapture(e.pointerId); pts.set(e.pointerId, e.clientX);
      drag = { x: e.clientX, y: e.clientY, off: this.offset, yaw: this.view.yaw, pitch: this.view.pitch, rotate: e.button === 2 || e.shiftKey };
      Chart3D.busy = true;
    });
    cv.addEventListener("pointermove", (e) => {
      if (pts.has(e.pointerId)) pts.set(e.pointerId, e.clientX);
      if (pts.size === 2) { const [a, b] = [...pts.values()], d = Math.abs(a - b); if (pinch) this.zoom(pinch / Math.max(d, 1)); pinch = d; return; }
      if (drag && e.buttons) {
        if (drag.rotate) return rotateDrag(this, e, drag);
        const per = this.box.clientWidth * 0.85 / this.count;
        const off = Math.max(0, Math.min(this.maxOffset(), drag.off + Math.round((e.clientX - drag.x) / per)));
        if (off !== this.offset) { this.offset = off; this.rebuild(); }
      }
      this.hover(e);
    });
    const end = (e) => {
      pts.delete(e.pointerId); if (pts.size < 2) pinch = null; drag = null; Chart3D.busy = false;
      if (e.type === "pointerleave" && e.pointerType === "mouse") { this.hoverI = null; this.rebuild(); }
    };
    for (const ev of ["pointerup", "pointercancel", "pointerleave"]) cv.addEventListener(ev, end);
    cv.addEventListener("dblclick", () => { this.count = 90; this.offset = 0; const m = mode3d() ? VIEW_3D : VIEW_FLAT; this.goal = { ...m }; this.rebuild(); });
  }
  zoom(f) { const n = this.data ? this.data.bars.length : 400; this.count = Math.round(Math.max(20, Math.min(n, this.count * f))); this.offset = Math.min(this.offset, this.maxOffset()); this.rebuild(); }
  maxOffset() { return this.data ? Math.max(0, this.data.bars.length - this.count) : 0; }
  set(data) { this.data = data; this.offset = Math.min(this.offset, this.maxOffset()); this.rebuild(); }
  draw() { this.rebuild(); }
  on(k) { return this.ind[{ 6: "vwap", 7: "ema_fast", 8: "ema_slow" }[k]]; }
  visibleBars() { const all = this.data.bars, end = all.length - this.offset; return all.slice(Math.max(0, end - this.count), end); }
  hover(e) {
    if (!this.data || !this.lay) return;
    const p = this.pick(e); if (!p) return;
    const { n, step } = this.lay;
    const i = Math.floor((p.x + W / 2) / step);
    this.hoverI = i >= 0 && i < n ? i : null;
    this.hoverY = p.y >= PRICE0 && p.y <= this.H + 2 ? p.y : null;
    this.rebuild();
  }
  rebuild() {
    this.clear();
    if (!this.data || !this.data.bars.length) { this.lay = null; this.dirty(); return; }
    const bars = this.visibleBars(), n = bars.length, step = W / n;
    let lo = Infinity, hi = -Infinity, vmax = 0;
    for (const b of bars) { lo = Math.min(lo, b[3]); hi = Math.max(hi, b[2]); vmax = Math.max(vmax, b[5] || 0); for (const k of [6, 7, 8]) if (b[k] != null && this.on(k)) { lo = Math.min(lo, b[k]); hi = Math.max(hi, b[k]); } }
    const pos = this.data.position;
    if (pos) for (const v of [pos.stop, pos.target, pos.entry]) if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
    const pad = (hi - lo) * 0.05 || 0.5; lo -= pad; hi += pad;
    const PH = this.H - PRICE0, y = (p) => PRICE0 + (p - lo) / (hi - lo) * PH, x = (i) => -W / 2 + (i + 0.5) * step;
    this.lay = { n, step, lo, hi, y, x, bars, PH };
    const up = color("--candle-up"), dn = color("--candle-down");
    const ticks = niceTicks(lo, hi, 6);
    this.grid(ticks, y);

    // candles: bodies and wicks as instanced boxes
    const bw = Math.max(0.25, step * 0.68), depth = Math.min(3.2, Math.max(1.2, step * 1.6)), ww = clamp(step * 0.12, 0.08, 0.35);
    const B = [], Wk = [];
    bars.forEach((b, i) => {
      const [, o, h, l, c] = b, top = y(Math.max(o, c)), bot = y(Math.min(o, c)), bh = Math.max(0.12, top - bot);
      const col = c >= o ? up : dn, hl = this.hoverI === i;
      B.push({ x: x(i), y: bot + bh / 2, z: 0, w: bw, h: bh, d: depth, c: hl ? col.clone().offsetHSL(0, 0, 0.15) : col });
      Wk.push({ x: x(i), y: (y(h) + y(l)) / 2, z: 0, w: ww, h: Math.max(0.05, y(h) - y(l)), d: ww, c: col });
    });
    this.add(mergedBoxes(B, new T.MeshStandardMaterial({ roughness: 0.35, metalness: 0.15 })));
    this.add(mergedBoxes(Wk, new T.MeshStandardMaterial({ roughness: 0.6 })));

    // volume: translucent blocks in the band under the prices
    if (this.ind.volume && vmax > 0) {
      const V = bars.map((b, i) => { const h = Math.max(0.05, (b[5] || 0) / vmax * (PRICE0 - 2)); return { x: x(i), y: h / 2, z: -depth * 0.4, w: bw, h, d: depth * 0.8, c: b[4] >= b[1] ? up : dn }; });
      this.add(mergedBoxes(V, new T.MeshStandardMaterial({ transparent: true, opacity: 0.55, roughness: 0.8 })));
    }
    // indicator tubes
    for (const [k, v, name] of [[6, "--ind-vwap", "vwap"], [7, "--ind-fast", "ema_fast"], [8, "--ind-slow", "ema_slow"]]) {
      if (!this.ind[name]) continue;
      let run = [];
      const flush = () => { if (run.length > 1) this.tube(run, color(v), Math.max(0.16, Math.min(0.32, step * 0.2))); run = []; };
      bars.forEach((b, i) => { if (b[k] == null) flush(); else run.push(new T.Vector3(x(i), y(b[k]), depth * 0.55)); });
      flush();
    }
    // entry / stop / target as glass planes across the chart
    this.priceLines = [];
    if (pos) for (const [v, name, lbl] of [[pos.entry, "--series-1", "Entry"], [pos.stop, "--candle-down", "Stop"], [pos.target, "--candle-up", "Target"]]) {
      if (v == null) continue;
      const pl = new T.Mesh(new T.BoxGeometry(W, 0.12, 0.5), new T.MeshBasicMaterial({ color: color(name), transparent: true, opacity: 0.85 }));
      pl.position.set(0, y(v), 0); this.add(pl); this.priceLines.push([v, lbl, name]);
    }
    // trade markers: cones under entries, over exits
    const idx = new Map(bars.map((b, i) => [b[0], i]));
    const cone = new T.ConeGeometry(Math.max(0.7, Math.min(1.4, step * 0.9)), 2.2, 16);
    for (const mk of this.data.markers || []) {
      const i = idx.get(mk.time); if (i == null || mk.price == null) continue;
      const entry = mk.event.includes("ENTRY"), paper = mk.event.includes("SHADOW");
      const col = entry ? color("--series-1") : (mk.pnl > 0 ? up : dn);
      const c = new T.Mesh(cone, new T.MeshStandardMaterial({ color: col, emissive: col, emissiveIntensity: 0.4, transparent: paper, opacity: paper ? 0.5 : 1 }));
      c.position.set(x(i), y(mk.price) + (entry ? -2.6 : 2.6), depth * 0.6); if (!entry) c.rotation.z = Math.PI; this.add(c);
    }
    // hover column + price plane
    if (this.hoverI != null) {
      const col = new T.Mesh(new T.BoxGeometry(step, this.H, depth * 2.4), new T.MeshBasicMaterial({ color: color("--text-secondary"), transparent: true, opacity: 0.1, depthWrite: false }));
      col.position.set(x(this.hoverI), this.H / 2, 0); this.add(col);
      if (this.hoverY != null) {
        const hp = new T.Mesh(new T.BoxGeometry(W, 0.06, 0.4), new T.MeshBasicMaterial({ color: color("--text-secondary"), transparent: true, opacity: 0.5, depthWrite: false }));
        hp.position.set(0, this.hoverY, 0); this.add(hp);
      }
    }
    this.renderReadout();
    this.dirty();
  }
  drawLabels() {
    if (!this.lay) { this.label("Waiting for bars…", 0, this.H / 2, 0, "c3d-empty", "center"); return; }
    const { lo, hi, y, x, bars, n } = this.lay, R = W / 2 + 1.5;
    // price tags on the right (last price, entry/stop/target, crosshair), pushed apart so none overlap
    const lb = bars[n - 1], tags = [[lb[4].toFixed(2), y(lb[4]), "c3d-tag " + (lb[4] >= lb[1] ? "candle-up" : "candle-down")]];
    for (const [v, lbl, name] of this.priceLines || []) tags.push([`${lbl} ${v.toFixed(2)}`, y(v), "c3d-tag " + name.slice(2)]);
    if (this.hoverY != null && this.hoverI != null) tags.push([(lo + (this.hoverY - PRICE0) / this.lay.PH * (hi - lo)).toFixed(2), this.hoverY, "c3d-tag hover"]);
    const placed = tags.map(([t, wy, c]) => ({ t, wy, c, sy: this.screen(R, wy, 0).y })).sort((a, b) => a.sy - b.sy);
    for (let i = 1; i < placed.length; i++) placed[i].sy = Math.max(placed[i].sy, placed[i - 1].sy + 21);
    const taken = placed.map((p) => p.sy);
    for (const t of niceTicks(lo, hi, 6)) { const sy = this.screen(R, y(t), 0).y; if (taken.every((ty) => Math.abs(ty - sy) > 14)) this.label(t.toFixed(2), R, y(t), 0, "c3d-axis"); }
    for (const p of placed) this.label(p.t, R, p.wy, 0, p.c, "left", p.sy - this.screen(R, p.wy, 0).y);
    // time labels, spaced by the room on screen
    let last = -99; const gap = Math.max(6, Math.round(n / Math.max(3, Math.floor(this.box.clientWidth / 95))));
    bars.forEach((b, i) => {
      const d = parseT(b[0]), prev = bars[i - 1] && parseT(bars[i - 1][0]), newDay = !prev || prev.toDateString() !== d.toDateString();
      const sx = this.screen(x(i), -1.2, 3).x;
      if ((newDay ? i - last >= gap / 2 : i - last >= gap) && i > 1 && i < n - 2 && sx > 34 && sx < this.box.clientWidth - 70) {
        this.label(newDay ? d.toLocaleDateString("en-US", { month: "short", day: "numeric" }) : d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }), x(i), -1.2, 3, "c3d-axis", "center");
        last = i;
      }
    });
  }
  renderReadout() {
    const { bars } = this.lay, rb = this.hoverI != null ? bars[this.hoverI] : bars[bars.length - 1], chg = rb[4] - rb[1];
    if (typeof fill === "function") {
      fill(this.readout, el("b", {}, this.data.symbol), " ", el("span", { class: "muted" }, when(rb[0], true)), " ",
        ...[["O", rb[1]], ["H", rb[2]], ["L", rb[3]], ["C", rb[4]]].map(([k, v]) => el("span", { class: "ohlc" }, el("span", { class: "muted" }, k + " "), num(v))),
        el("span", { class: "ohlc " + tone(chg) }, arrow(chg) + num(Math.abs(chg))),
        el("span", { class: "ohlc" }, el("span", { class: "muted" }, "Vol "), Math.round(rb[5] || 0).toLocaleString()));
    }
    this.canvas.setAttribute("aria-label", `${this.data.symbol} 5-minute candlestick chart in 3D, last ${bars[bars.length - 1][4].toFixed(2)}`);
  }
}

// ---------------------------------------------------------------------------
// Line charts: one or more series as 3D ribbons
// ---------------------------------------------------------------------------
class Lines3D extends View {
  constructor(box) {
    super(box, { height: 34, depth: 8 });
    this.padLeft = 0.2; this.padRight = 0.05;
    const cv = this.canvas; cv.setAttribute("role", "img");
    cv.addEventListener("contextmenu", (e) => e.preventDefault());
    let drag = null;
    cv.addEventListener("pointerdown", (e) => { if (e.button === 2 || e.shiftKey) { cv.setPointerCapture(e.pointerId); drag = { x: e.clientX, y: e.clientY, yaw: this.view.yaw, pitch: this.view.pitch }; } });
    cv.addEventListener("pointermove", (e) => { if (drag && e.buttons) return rotateDrag(this, e, drag); this.hover(e); });
    const end = (e) => { drag = null; if (e.type === "pointerleave") { this.hi = null; this.tip.hidden = true; this.rebuild(); } };
    for (const ev of ["pointerup", "pointercancel", "pointerleave"]) cv.addEventListener(ev, end);
    cv.addEventListener("dblclick", () => { const m = mode3d() ? VIEW_3D : VIEW_FLAT; this.goal = { ...m }; this.dirty(); });
  }
  set(series, opts) { this.series = series; this.opts = opts || {}; this.rebuild(); }
  rebuild() {
    this.clear();
    const S = (this.series || []).map((s) => ({ ...s, pts: (s.pts || []).filter((p) => p[1] != null && (!this.opts.log || p[1] > 0)) })).filter((s) => s.pts.length);
    if (!S.length) { this.lay = null; this.dirty(); return; }
    const o = this.opts, f = o.log ? Math.log : (v) => v;
    const vals = S.flatMap((s) => s.pts.map((p) => p[1]));
    let lo = Math.min(...vals, o.baseline ?? Infinity), hi = Math.max(...vals, o.baseline ?? -Infinity);
    if (hi - lo < Math.abs(hi) * 1e-4 + 1e-9) { const m = Math.abs(hi) * 0.005 || 1; lo -= m; hi += m; }  // flat line: give it room
    const ticks = o.log ? [100, 250, 500, 1000, 2000, 4000, 8000, 16000, 32000, 64000].filter((v) => v >= lo && v <= hi) : niceTicks(lo, hi, 4);
    if (!o.log) { lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks.at(-1)); }
    const flo = f(lo), fhi = f(hi), y = (v) => 1 + (f(v) - flo) / (fhi - flo || 1) * (this.H - 2);
    // x: by time when series have different lengths, otherwise by index
    const byTime = S.length > 1, t0 = byTime ? parseT(S[0].pts[0][0]).getTime() : 0, t1 = byTime ? parseT(S[0].pts.at(-1)[0]).getTime() : 0;
    const xOf = (s, i) => byTime ? -W / 2 + (parseT(s.pts[i][0]).getTime() - t0) / (t1 - t0 || 1) * W : -W / 2 + (s.pts.length === 1 ? 0.5 : i / (s.pts.length - 1)) * W;
    this.lay = { S, y, xOf, ticks, lo, hi };
    this.grid(ticks, y);
    const lane = S.length > 1 ? Math.min(3, (this.D * 1.2) / S.length) : 0;
    S.forEach((s, k) => {
      const z = S.length > 1 ? (k - (S.length - 1) / 2) * lane : 0, col = color(s.color || "--series-1");
      const P = s.pts.map((p, i) => new T.Vector3(xOf(s, i), y(p[1]), z));
      this.tube(P, col, 0.3);
      // shaded wall from the line down to the floor, fading out
      const pos = [], cols = [], idx = [];
      P.forEach((p, i) => { pos.push(p.x, p.y, z, p.x, 0, z); cols.push(1, 1, 1, 0.42, 1, 1, 1, 0.0); if (i) { const a = 2 * i; idx.push(a - 2, a - 1, a, a - 1, a + 1, a); } });
      const g = new T.BufferGeometry(); g.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); g.setAttribute("color", new T.Float32BufferAttribute(cols, 4)); g.setIndex(idx);
      this.add(new T.Mesh(g, new T.MeshBasicMaterial({ color: col, vertexColors: true, transparent: true, side: T.DoubleSide, depthWrite: false })));
      // glowing end point
      const end = new T.Mesh(new T.SphereGeometry(0.9, 20, 14), new T.MeshStandardMaterial({ color: col, emissive: col, emissiveIntensity: 0.6 }));
      end.position.copy(P.at(-1)); this.add(end);
      if (this.hi && this.hi.k === k) { const h = end.clone(); h.position.copy(P[this.hi.i]); this.add(h); }
    });
    if (o.baseline != null) {
      const b = new T.Mesh(new T.BoxGeometry(W, 0.1, 0.5), new T.MeshBasicMaterial({ color: color("--text-secondary"), transparent: true, opacity: 0.6 }));
      b.position.set(0, y(o.baseline), 0); this.add(b);
    }
    if (this.hi) {
      const col = new T.Mesh(new T.BoxGeometry(0.15, this.H, 0.15), new T.MeshBasicMaterial({ color: color("--text-secondary"), transparent: true, opacity: 0.6 }));
      col.position.set(this.hi.x, this.H / 2, 0); this.add(col);
    }
    const first = S[0].pts, fmt = o.fmt || ((v) => "$" + Math.round(v).toLocaleString());
    this.canvas.setAttribute("aria-label", (o.label || "Equity") + ` from ${fmt(first[0][1])} to ${fmt(first.at(-1)[1])}, 3D chart`);
    this.dirty();
  }
  hover(e) {
    if (!this.lay) return;
    const p = this.pick(e); if (!p) return;
    const { S, xOf } = this.lay, s = S[0];
    let best = 0, bd = Infinity;
    for (let i = 0; i < s.pts.length; i++) { const d = Math.abs(xOf(s, i) - p.x); if (d < bd) { bd = d; best = i; } }
    const x = xOf(s, best), t = s.pts[best][0], fmt = this.opts.fmt || ((v) => "$" + v.toLocaleString(undefined, { maximumFractionDigits: 2 }));
    const xf = this.opts.xfmt || ((d) => parseT(d).toLocaleDateString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }));
    const rows = S.map((ss) => {
      let j = 0, jd = Infinity; for (let i = 0; i < ss.pts.length; i++) { const d = Math.abs(xOf(ss, i) - x); if (d < jd) { jd = d; j = i; } }
      const sw = span("", "c3d-sw"); sw.style.background = css(ss.color || "--series-1");
      return div(sw, span((ss.name ? ss.name + " " : "")), span(fmt(ss.pts[j][1]), "num"));
    });
    this.hi = { k: 0, i: best, x };
    const r = this.canvas.getBoundingClientRect();
    this.showTip([span(xf(t), "muted"), ...rows], e.clientX - r.left, e.clientY - r.top);
    this.rebuild();
  }
  drawLabels() {
    if (!this.lay) { this.label(this.opts && this.opts.empty || "Waiting for the first bars…", 0, this.H / 2, 0, "c3d-empty", "center"); return; }
    const { S, y, xOf, ticks } = this.lay, o = this.opts, fmt = o.fmt || ((v) => "$" + (Math.abs(v) >= 1e4 ? (v / 1e3).toFixed(1) + "k" : Math.round(v).toLocaleString()));
    let lastY = Infinity;
    for (const t of ticks) { const yy = this.screen(-W / 2, y(t), -this.D).y; if (lastY - yy < 18) continue; lastY = yy; this.label(o.log ? "$" + t.toLocaleString() : fmt(t), -W / 2 - 1.5, y(t), -this.D, "c3d-axis", "right"); }
    const s = S[0], n = s.pts.length, xf = o.xfmt || ((d) => parseT(d).toLocaleDateString("en-US", { month: "short", day: "numeric" }));
    const idxs = n > 2 ? [0, Math.floor((n - 1) / 2), n - 1] : [0, n - 1];
    idxs.forEach((i, k) => this.label(xf(s.pts[i][0]), xOf(s, i), -1.2, this.D * 0.6, "c3d-axis", k === 0 ? "left" : k === idxs.length - 1 ? "right" : "center"));
    if (o.baseline != null && o.baselineLabel) this.label(o.baselineLabel, -W / 2 + 1, y(o.baseline) + 1.6, 0, "c3d-base");
    if (S.length > 1) S.forEach((ss, k) => { if (ss.name) { const n2 = this.label(ss.name, xOf(ss, ss.pts.length - 1), y(ss.pts.at(-1)[1]) + 2, 0, "c3d-name", "right"); n2.style.color = css(ss.color); } });
  }
}

// ---------------------------------------------------------------------------
const ok = webgl();
const Chart3D = {
  ok, busy: false,
  is3d: mode3d,
  candles(box, readout, ind) { return new Candles3D(box, readout, ind); },
  // reuses the chart already in `box`, so repeated updates don't create new WebGL contexts
  line(box, series, opts) {
    if (!box._c3d || !box.contains(box._c3d.canvas)) box._c3d = new Lines3D(box);
    box._c3d.set(series, opts); return box._c3d;
  },
  setMode(on) { localStorage.setItem("view3d", on ? "1" : "0"); dispatchEvent(new Event("view3d-change")); },
};
window.Chart3D = Chart3D;
dispatchEvent(new Event("chart3d-ready"));
