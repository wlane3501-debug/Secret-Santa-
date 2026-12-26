/* The City: the desk as a low-poly night city, built with three.js. Every agent has a building.
   Everything that moves is driven by the desk snapshot:
   - a hero calling buy or sell sends a green or red beam from its roof;
   - a winning trade fires a gold ring, a loss a red ripple;
   - the desk tower's level bar shows equity against the starting money;
   - the watchdog tower sweeps a searchlight and holds one marker per hot ticker;
   - the Arbiter's columns light when real money is authorised, the Lantern when the reviewer is on duty.
   Drag to orbit, scroll or pinch to zoom, tap a building to open it, double tap to reset.
   All shapes are generated in code. Styles are a constructed stylesheet (the app's CSP blocks <style>). */

import * as T from "./vendor/three.js";

const motion = matchMedia("(prefers-reduced-motion: reduce)");
const REDUCED = motion.matches;
const UP = 0x2fd15a, DOWN = 0xf05a5b, GOLD = 0xf2b33d;
const BEAM_H = 6;

// [id, x, z, name, role, accent, height, footprint radius]  (clockwise from north, then the ring of heroes)
const SPOTS = [
  ["aegis", 0, 0, "Commander Aegis", "Strategist", "#008a17", 9.0, 2.0],
  ["forge", 0, 8.5, "Titan Forge", "Trend Analyst", "#257de0", 4.2, 1.6],
  ["mirror", 7.36, 4.25, "Mirror Sage", "Mean-Reversion", "#6a4ce2", 3.9, 1.5],
  ["skybreaker", 7.36, -4.25, "Skybreaker", "Breakout", "#f2a600", 4.8, 1.2],
  ["blur", 0, -8.5, "Blur", "Momentum", "#f47230", 2.6, 1.8],
  ["pulse", -7.36, -4.25, "Pulse", "Order-Flow", "#00b894", 2.6, 1.5],
  ["vane", -7.36, 4.25, "Weathervane", "Regime Detector", "#ee7fac", 4.4, 1.5],
  ["desk-stocks", 0, 17, "Stocks Desk", "Desk tower", "#4d8dff", 14.7, 2.3],
  ["analyst-trend", 7.9, 15.05, "Trend Desk", "Low-cost analyst", "#38bdf8", 4.4, 2.2],
  ["bulwark", 13.99, 9.66, "Bulwark", "Risk Manager", "#ec4647", 2.4, 1.8],
  ["kalshi", 16.89, 1.95, "Kalshi Hall", "Betting (paper)", "#e879f9", 3.9, 3.1],
  ["lantern", 15.9, -6.01, "Lantern", "Risk Reviewer", "#8f7bf5", 4.4, 1.1],
  ["arbiter", 11.27, -12.72, "The Arbiter", "Performance", "#5fd3e6", 3.6, 1.8],
  ["desk-crypto", 4.07, -16.51, "Crypto Desk", "Desk tower", "#22d3ee", 11.1, 2.0],
  ["academy", -4.07, -16.51, "Academy", "Test lab", "#94a3b8", 4.6, 2.3],
  ["longshot", -11.27, -12.72, "Longshot", "Execution", "#f47230", 4.4, 1.6],
  ["analyst-housing", -15.9, -6.01, "Housing Desk", "Low-cost analyst", "#d9a77a", 4.4, 2.2],
  ["watchdog", -16.89, 1.95, "Watchdog", "Crowd watch", "#f8fafc", 10.2, 1.5],
  ["analyst-market", -13.99, 9.66, "Market & Money", "Low-cost analyst", "#a3e635", 2.6, 1.9],
  ["analyst-invest", -7.9, 15.05, "Invest Desk", "Low-cost analyst", "#14b8a6", 5.2, 1.5],
];
const HERO_IDS = ["aegis", "forge", "mirror", "skybreaker", "blur", "pulse", "vane", "bulwark", "lantern", "arbiter", "longshot"];
const LANDMARKS = ["aegis", "desk-stocks", "desk-crypto"];

const CSS = `
.city-layer{position:absolute;inset:0;overflow:hidden;pointer-events:none;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.city-sky{background:linear-gradient(#04060b,#0b1424 45%,#1b2a44 80%,#0b1424)}
.city-canvas{display:block;position:absolute;left:0;top:0;width:100%;height:100%;touch-action:none;cursor:grab}
.city-l{position:absolute;left:0;top:0;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;gap:2px;
  min-width:44px;min-height:44px;margin:0;padding:0;border:0;background:none;color:#eceef1;font:inherit;cursor:pointer;pointer-events:auto}
.city-l.bare{opacity:0;pointer-events:none}
.city-l:focus-visible{opacity:1;outline:2px solid #eceef1;border-radius:10px}
.city-b{display:none;align-items:center;gap:5px;height:24px;min-width:24px;box-sizing:border-box;padding:0 8px;border-radius:12px;white-space:nowrap;
  background:rgba(17,22,30,.92);border:1px solid #262b33;font:700 13px/1 inherit;font-variant-numeric:tabular-nums}
.city-b i{width:8px;height:8px;border-radius:50%}
.city-b.on{display:inline-flex}
.city-l.win .city-b{border-color:#f2b33d;box-shadow:0 0 8px rgba(242,179,61,.7)}
.city-t{display:flex;flex-direction:column;align-items:center;max-width:132px;padding:3px 6px;border-radius:8px;background:rgba(11,13,16,.7);line-height:1.25}
.city-l.noname .city-t{display:none}
.city-l.short .city-t span{display:none}
.city-l:hover .city-t{background:rgba(31,42,58,.95)}
.city-t b,.city-t span{max-width:120px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.city-t b{font-size:13px;font-weight:700}
.city-t span{font-size:12px;color:#9aa1ab}
.city-toast{position:absolute;left:50%;bottom:10px;transform:translateX(-50%);max-width:90%;padding:6px 12px;border-radius:10px;
  background:rgba(17,22,30,.95);border:1px solid #1f2733;color:#eceef1;font:13px system-ui,sans-serif;text-align:center}
.city-toast[hidden]{display:none}
`;

let box, renderer, scene, camera, controls, layer, toast, sun, stars, onPick = () => {};
let LOW = false, running = false, visible = true, st = null, extras = {}, first = true, selected = null;
let lastT = 0, clockT = 0, idleAt = 0, flight = null, fitDist = 50, offX = 0, offY = 0, lastW = 0, lastH = 0, slowFor = 0;
let hoverBox, searchPivot, searchMat, markers = [], tickers = [], bars = {}, spin = {};
const B = {};            // id -> building state
const fx = [];           // gold rings and red ripples
const seen = new Set();
const ray = new T.Raycaster(), ndc = new T.Vector2(), v = new T.Vector3();

function supported() {
  try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); }
  catch { return false; }
}
const rnd = (() => { let s = 7; return () => (s = (s * 16807) % 2147483647) / 2147483647; })();

// ---------- geometry: everything static is merged into a few meshes ----------
function bin() { return { pos: [], col: [] }; }
function add(to, geo, color, x = 0, y = 0, z = 0, place = null) {
  const g = geo.index ? geo.toNonIndexed() : geo;
  g.translate(x, y, z);
  if (place) { g.rotateY(place.ry); g.translate(place.x, 0, place.z); }
  const p = g.attributes.position.array, c = new T.Color(color);
  for (let i = 0; i < p.length; i += 3) { to.pos.push(p[i], p[i + 1], p[i + 2]); to.col.push(c.r, c.g, c.b); }
  g.dispose(); if (g !== geo) geo.dispose();
}
function mesh(from, material) {
  const g = new T.BufferGeometry();
  g.setAttribute("position", new T.Float32BufferAttribute(from.pos, 3));
  g.setAttribute("color", new T.Float32BufferAttribute(from.col, 3));
  g.computeVertexNormals();
  return new T.Mesh(g, material);
}
const BoxG = (w, h, d) => new T.BoxGeometry(w, h, d);
const CylG = (rt, rb, h, n = 16, open = false) => new T.CylinderGeometry(rt, rb, h, n, 1, open);
const ConeG = (r, h, n = 8) => new T.ConeGeometry(r, h, n);
const DomeG = (r, n = 16) => new T.SphereGeometry(r, n, 6, 0, Math.PI * 2, 0, Math.PI / 2);
const glow = (color, opacity = 1, extra = {}) => new T.MeshBasicMaterial({ color, transparent: true, opacity, depthWrite: false, blending: T.AdditiveBlending, ...extra });

function glowTexture() {
  const c = document.createElement("canvas"); c.width = c.height = 64;
  const g = c.getContext("2d"), r = g.createRadialGradient(32, 32, 0, 32, 32, 32);
  r.addColorStop(0, "rgba(255,255,255,1)"); r.addColorStop(0.3, "rgba(255,255,255,.35)"); r.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = r; g.fillRect(0, 0, 64, 64);
  const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; return t;
}
function halo(tex, color, size, x, y, z, opacity = 0.8) {
  const s = new T.Sprite(new T.SpriteMaterial({ map: tex, color, transparent: true, opacity, depthWrite: false, blending: T.AdditiveBlending, fog: false }));
  s.position.set(x, y, z); s.scale.setScalar(size); return s;
}

// windows: small lit quads on the four faces of a box, or round a cylinder
function winBox(w, width, depth, y0, y1, place, cx = 0, cz = 0, sides = [0, 1, 2, 3]) {
  const sx = LOW ? 1.0 : 0.72, sy = LOW ? 1.1 : 0.82;
  for (const side of sides) {
    const along = side % 2 ? depth : width, out = (side % 2 ? width : depth) / 2 + 0.015;
    const cols = Math.max(1, Math.floor((along - 0.3) / sx)), rows = Math.max(1, Math.floor((y1 - y0) / sy));
    for (let i = 0; i < cols; i++) for (let j = 0; j < rows; j++) {
      const g = new T.PlaneGeometry(0.34, 0.42);
      g.translate((i - (cols - 1) / 2) * sx, y0 + (j + 0.5) * ((y1 - y0) / rows), out);
      g.rotateY(side * Math.PI / 2); g.translate(cx, 0, cz);
      add(w, g, warm(), 0, 0, 0, place);
    }
  }
}
function winRound(w, r, y0, y1, n, place) {
  const rows = Math.max(1, Math.floor((y1 - y0) / (LOW ? 1.3 : 0.9)));
  for (let i = 0; i < n; i++) for (let j = 0; j < rows; j++) {
    const g = new T.PlaneGeometry(0.34, 0.42);
    g.translate(0, y0 + (j + 0.5) * ((y1 - y0) / rows), r + 0.02); g.rotateY((i / n) * Math.PI * 2);
    add(w, g, warm(), 0, 0, 0, place);
  }
}
function warm() { return new T.Color(0xffd28a).multiplyScalar(0.35 + rnd() * rnd() * 2.2); }

// ---------- the buildings ----------
function shape(id, body, trim, win, P, accent, group) {
  const tone = new T.Color(0x34415a).lerp(new T.Color(accent), 0.22).getHex();
  const dark = new T.Color(tone).multiplyScalar(0.65).getHex();
  const S = (g, x, y, z, c = tone) => add(body, g, c, x, y, z, P);   // solid
  const A = (g, x, y, z, c = accent) => add(trim, g, c, x, y, z, P); // lit accent
  const extra = (geo, mat, x, y, z) => { const m = new T.Mesh(geo, mat); m.position.set(x, y, z); group.add(m); return m; };
  const solid = (c) => new T.MeshStandardMaterial({ color: c, flatShading: true, roughness: 0.8 });
  const lit = (c) => new T.MeshBasicMaterial({ color: c });

  if (id === "aegis") {
    S(CylG(1.9, 2.0, 3.0, 8), 0, 1.5, 0); A(CylG(2.0, 2.0, 0.18, 8), 0, 3.0, 0);
    S(CylG(0.7, 1.1, 2.6, 8), 0, 4.3, 0, dark); A(CylG(0.95, 0.95, 0.14, 8), 0, 5.6, 0);
    S(ConeG(0.75, 3.4, 8), 0, 7.3, 0);
    A(new T.SphereGeometry(0.24, 8, 6), 0, 9.0, 0, "#e8eef8");
    winRound(win, 1.86, 0.3, 2.7, 8, P); winRound(win, 0.98, 3.4, 5.2, 4, P);
  } else if (id === "forge") {
    S(BoxG(2.4, 2.0, 2.4), 0, 1.0, 0); S(BoxG(1.8, 1.2, 1.8), 0, 2.6, 0); S(BoxG(1.2, 0.6, 1.2), 0, 3.5, 0, dark);
    A(CylG(0.08, 0.08, 1.0, 6), 0, 4.2, 0); A(BoxG(2.46, 0.1, 2.46), 0, 2.0, 0); A(BoxG(1.1, 0.55, 0.06), 0, 0.45, 1.23);
    winBox(win, 2.4, 2.4, 0.8, 1.9, P); winBox(win, 1.8, 1.8, 2.15, 3.1, P);
  } else if (id === "mirror") {
    S(CylG(1.3, 1.3, 2.6), 0, 1.3, 0); A(CylG(1.36, 1.36, 0.14), 0, 2.6, 0);
    const d = DomeG(1.3); d.scale(1, 0.95, 1); S(d, 0, 2.66, 0, new T.Color(accent).multiplyScalar(0.7).getHex());
    winRound(win, 1.28, 0.3, 2.4, 10, P);
  } else if (id === "skybreaker") {
    S(BoxG(1.6, 3.6, 1.6), 0, 1.8, 0); A(ConeG(0.55, 1.2, 4), 0, 4.2, 0); A(BoxG(1.66, 0.12, 1.66), 0, 3.6, 0);
    winBox(win, 1.6, 1.6, 0.3, 3.4, P);
  } else if (id === "blur") {
    for (let i = 0; i < 3; i++) {
      S(BoxG(2.2, 0.82, 2.0), (i - 1) * 0.5, 0.41 + i * 0.87, 0, i % 2 ? dark : tone);
      A(BoxG(2.2, 0.07, 2.04), (i - 1) * 0.5, 0.86 + i * 0.87, 0);
      winBox(win, 2.2, 2.0, i * 0.87 + 0.1, i * 0.87 + 0.75, P, (i - 1) * 0.5);
    }
  } else if (id === "pulse") {
    S(CylG(1.2, 1.2, 2.0), 0, 1.0, 0); S(CylG(0.5, 0.7, 0.55), 0, 2.27, 0, dark); winRound(win, 1.18, 0.25, 1.85, 10, P);
    const g = new T.TorusGeometry(1.4, 0.1, 6, 32); g.rotateX(Math.PI / 2);
    spin.pulse = extra(g, lit(accent), 0, 2.45, 0);
  } else if (id === "vane") {
    S(BoxG(2.0, 2.2, 2.0), 0, 1.1, 0); A(BoxG(2.08, 0.14, 2.08), 0, 2.2, 0); S(CylG(0.07, 0.07, 1.9, 6), 0, 3.15, 0, 0x9aa6bb);
    winBox(win, 2.0, 2.0, 0.3, 2.0, P);
    const arrow = new T.Group(); arrow.position.set(0, 4.15, 0); group.add(arrow);
    const rod = new T.Mesh(BoxG(1.7, 0.1, 0.1), lit(accent)), head = new T.Mesh(ConeG(0.3, 0.6, 6), lit(accent)), tail = new T.Mesh(BoxG(0.4, 0.45, 0.06), lit(accent));
    head.rotation.z = -Math.PI / 2; head.position.x = 0.95; tail.position.x = -0.85; arrow.add(rod, head, tail);
    spin.vane = arrow;
  } else if (id === "bulwark") {
    S(BoxG(3.0, 2.4, 2.6), 0, 1.2, 0, 0x3a4356); S(BoxG(1.2, 1.6, 0.2), 0, 1.2, 1.4, 0x56617a);
    A(BoxG(0.16, 1.2, 0.04), 0, 1.2, 1.52); A(BoxG(0.8, 0.16, 0.04), 0, 1.4, 1.52); A(BoxG(3.08, 0.14, 2.68), 0, 2.42, 0);
    for (const x of [-1.2, 0, 1.2]) S(BoxG(0.55, 0.3, 2.6), x, 2.62, 0, dark);
    winBox(win, 3.0, 2.6, 0.5, 2.0, P, 0, 0, [1, 2, 3]);
  } else if (id === "lantern") {
    S(CylG(0.9, 1.0, 3.2, 10), 0, 1.6, 0); A(CylG(0.98, 0.98, 0.12, 10), 0, 3.2, 0);
    S(ConeG(0.95, 0.5, 4), 0, 4.55, 0, dark); winRound(win, 0.93, 0.4, 2.8, 4, P);
    spin.lantern = extra(BoxG(1.0, 1.0, 0.85), lit(0x3a3560), 0, 3.78, 0);
    spin.lanternGlow = halo(TEX, 0x8f7bf5, 3.6, 0, 3.8, 0, 0); group.add(spin.lanternGlow);
  } else if (id === "arbiter") {
    S(BoxG(3.2, 0.25, 2.9), 0, 0.12, 0, dark); S(BoxG(3.0, 2.0, 2.0), 0, 1.25, -0.2);
    S(BoxG(3.2, 0.22, 2.7), 0, 2.36, 0, 0x56617a);
    const roof = ConeG(2.2, 1.1, 4); roof.rotateY(Math.PI / 4); roof.scale(1.03, 1, 0.87); S(roof, 0, 3.02, 0);
    A(BoxG(3.22, 0.08, 2.72), 0, 2.49, 0);
    winBox(win, 3.0, 2.0, 0.5, 2.0, P, 0, -0.2, [1, 2, 3]);
    spin.columns = new T.MeshBasicMaterial({ color: 0x46566a });
    for (let i = 0; i < 4; i++) extra(CylG(0.12, 0.12, 2.0, 8), spin.columns, -1.2 + i * 0.8, 1.25, 1.1);
  } else if (id === "longshot") {
    S(BoxG(2.6, 0.6, 2.0), 0, 0.3, 0); S(CylG(0.22, 0.3, 4.4, 8), 0, 2.2, 0, 0x8a96ab); A(BoxG(2.66, 0.1, 2.06), 0, 0.6, 0);
    winBox(win, 2.6, 2.0, 0.08, 0.5, P);
    const disc = new T.Group(); disc.position.set(0, 4.4, 0); group.add(disc);
    [[0.7, accent], [0.46, "#f8fafc"], [0.22, accent]].forEach(([r, c], i) => {
      const g = CylG(r, r, 0.1 + i * 0.03, 24); g.rotateX(Math.PI / 2); disc.add(new T.Mesh(g, lit(c)));
    });
    spin.disc = disc;
  } else if (id === "desk-stocks") {
    S(BoxG(3.4, 10.0, 3.4), 0, 5.0, 0); S(BoxG(2.8, 2.2, 2.8), 0, 11.1, 0, dark); S(CylG(0.1, 0.1, 2.5, 6), 0, 13.45, 0, 0x9aa6bb);
    A(new T.SphereGeometry(0.2, 8, 6), 0, 14.7, 0); A(BoxG(3.48, 0.14, 3.48), 0, 10.0, 0); A(BoxG(2.86, 0.1, 2.86), 0, 12.2, 0);
    winBox(win, 3.4, 3.4, 0.4, 8.8, P); winBox(win, 2.8, 2.8, 10.2, 12.0, P);
    deskFittings(id, group, 3.4 / 2 + 0.05, 10.0, 9.45, 3.5);
  } else if (id === "desk-crypto") {
    S(CylG(1.8, 1.8, 10.5, 20), 0, 5.25, 0);
    const d = DomeG(1.8, 20); d.scale(1, 0.34, 1); S(d, 0, 10.5, 0, new T.Color(accent).multiplyScalar(0.55).getHex());
    for (const y of [3.0, 7.0, 10.5]) { const g = new T.TorusGeometry(1.85, 0.08, 6, 36); g.rotateX(Math.PI / 2); A(g, 0, y, 0); }
    winRound(win, 1.79, 0.4, 9.0, 12, P);
    deskFittings(id, group, 1.88, 10.5, 9.7, 2.0);
  } else if (id === "kalshi") {
    S(BoxG(6.0, 0.5, 4.0), 0, 0.25, 0, dark);
    const d = DomeG(2.8, 24); d.scale(1, 0.62, 0.72); S(d, 0, 0.5, 0);
    for (const s of [0.55, 1]) { const g = new T.TorusGeometry(2.8 * Math.cos(Math.asin(s === 1 ? 0 : s)), 0.06, 4, 40); g.rotateX(Math.PI / 2); g.scale(1, 1, 0.72); A(g, 0, 0.55 + (s === 1 ? 0 : 0.62 * 2.8 * s), 0); }
    A(new T.SphereGeometry(0.22, 8, 6), 0, 2.35, 0);
    S(BoxG(3.3, 1.05, 0.2), 0, 1.3, 2.05, 0x11161e);
    for (const x of [-2.5, -1.25, 1.25, 2.5]) S(CylG(0.14, 0.14, 1.2, 8), x, 1.0, 1.75, 0x56617a);
    winBox(win, 6.0, 4.0, 0.06, 0.46, P);
    ticker(group, 3.0, 0.8, 0, 1.3, 2.17, accent, 0);
  } else if (id === "academy") {
    S(BoxG(4.0, 2.2, 3.0), 0, 1.1, 0); S(BoxG(4.1, 0.16, 3.1), 0, 2.24, 0, dark);
    for (const x of [-1.5, 1.5]) { S(CylG(0.25, 0.25, 1.6, 10), x, 3.0, -0.9, 0x56617a); A(CylG(0.28, 0.28, 0.12, 10), x, 3.75, -0.9); }
    extra(DomeG(1.2, 20), new T.MeshStandardMaterial({ color: 0x9fc4ff, transparent: true, opacity: 0.35, roughness: 0.2, depthWrite: false }), 0, 2.3, 0);
    add(trim, ConeG(0.45, 0.8, 10), 0xfde047, 0, 2.72, 0, P);
    winBox(win, 4.0, 3.0, 0.4, 1.9, P);
  } else if (id === "watchdog") {
    for (const [x, z] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) S(CylG(0.08, 0.08, 9.0, 5), x * 0.42, 4.5, z * 0.42, 0xc6d0e0);
    for (let y = 1.2; y < 9; y += 1.5) S(BoxG(0.98, 0.07, 0.98), 0, y, 0, 0x8a96ab);
    S(CylG(0.16, 0.16, 9.0, 6), 0, 4.5, 0, dark); S(BoxG(1.8, 1.2, 1.8), 0, 9.6, 0, 0x56617a); A(BoxG(1.9, 0.1, 1.9), 0, 10.22, 0);
    winBox(win, 1.8, 1.8, 9.2, 10.0, P);
  } else if (id === "analyst-housing") {
    [[-1, 2.2], [1, 2.6]].forEach(([x, h]) => {
      S(BoxG(2.0, h, 2.4), x, h / 2, 0, x < 0 ? tone : dark);
      const roof = ConeG(1.55, 1.7, 4); roof.rotateY(Math.PI / 4); roof.scale(0.93, 1, 1.12); S(roof, x, h + 0.85, 0, 0x8a6246);
      A(BoxG(0.45, 0.85, 0.05), x, 0.43, 1.23);
      winBox(win, 2.0, 2.4, 0.9, h - 0.1, P, x, 0);
    });
  } else if (id === "analyst-trend") {
    [1.5, 2.5, 3.5].forEach((h, i) => { S(BoxG(1.4, h, 2.0), (i - 1) * 1.6, h / 2, 0); A(BoxG(1.46, 0.12, 2.06), (i - 1) * 1.6, h, 0); winBox(win, 1.4, 2.0, 0.3, h - 0.2, P, (i - 1) * 1.6); });
    A(ConeG(0.45, 0.85, 6), 1.6, 4.0, 0);
  } else if (id === "analyst-market") {
    S(BoxG(3.0, 2.0, 2.6), 0, 1.0, 0); S(CylG(1.2, 1.2, 0.5, 24), 0, 2.25, 0, 0x6b7a3a); A(CylG(1.24, 1.24, 0.08, 24), 0, 2.5, 0);
    const door = CylG(0.5, 0.5, 0.1, 24); door.rotateX(Math.PI / 2); S(door, 0, 1.0, 1.33, 0x8a96ab);
    A(new T.TorusGeometry(0.56, 0.06, 6, 28), 0, 1.0, 1.38); A(BoxG(0.6, 0.08, 0.04), 0, 1.0, 1.4);
    winBox(win, 3.0, 2.6, 0.5, 1.7, P, 0, 0, [1, 2, 3]);
  } else if (id === "analyst-invest") {
    S(BoxG(2.0, 0.6, 2.0), 0, 0.3, 0, dark); const o = ConeG(1.1, 4.2, 4); o.rotateY(Math.PI / 4); S(o, 0, 2.7, 0);
    A(BoxG(2.06, 0.1, 2.06), 0, 0.6, 0); S(CylG(0.03, 0.03, 0.7, 5), 0, 5.0, 0, 0xc6d0e0);
    const flag = ConeG(0.18, 0.6, 4); flag.rotateZ(-Math.PI / 2); A(flag, 0.32, 5.2, 0);
    for (let i = 0; i < 4; i++) { const g = new T.PlaneGeometry(0.22, 0.34); g.translate(0, 1.15 + i * 0.7, 0); g.translate(0, 0, 0.78 * (1 - (0.55 + i * 0.7) / 4.2) + 0.03); add(win, g, warm(), 0, 0, 0, P); }
  }
}
function ticker(group, w, h, x, y, z, color, ry) {
  const c = document.createElement("canvas"); c.width = 128; c.height = 16;
  const g = c.getContext("2d");
  g.fillStyle = "#1a2030"; g.fillRect(0, 0, 128, 16); g.fillStyle = color;
  for (let i = 0; i < 128; i += 8) g.fillRect(i, 3 + rnd() * 5, 5, 3 + rnd() * 6);
  const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; t.wrapS = 1000; // RepeatWrapping
  const m = new T.Mesh(new T.PlaneGeometry(w, h), new T.MeshBasicMaterial({ map: t }));
  m.position.set(x, y, z); m.rotation.y = ry; group.add(m);
  tickers.push({ t, group });
}
function deskFittings(id, group, out, height, bandY, bandW) {
  const list = [];
  for (const s of [1, -1]) {  // front and back, so the level shows from either side
    const track = new T.Mesh(new T.PlaneGeometry(0.5, height * 0.9), new T.MeshBasicMaterial({ color: 0x0b0f17 }));
    track.position.set(0, height * 0.45, s * out); track.rotation.y = s < 0 ? Math.PI : 0;
    const g = new T.PlaneGeometry(0.3, 1); g.translate(0, 0.5, 0);
    const bar = new T.Mesh(g, new T.MeshBasicMaterial({ color: UP }));
    bar.position.set(0, 0.1, s * (out + 0.02)); bar.rotation.y = track.rotation.y; bar.visible = false;
    track.visible = false; group.add(track, bar); list.push({ bar, track });
    ticker(group, bandW, 0.25, 0, bandY, s * (out + 0.04), id === "desk-stocks" ? "#4d8dff" : "#22d3ee", track.rotation.y);
  }
  bars[id] = { list, height };
}

// ---------- ground and sky ----------
function ground() {
  const disc = new T.RingGeometry(0.01, 23, 72, 23);
  const p = disc.attributes.position, col = new Float32Array(p.count * 4), c = new T.Color(0x0d1219);
  for (let i = 0; i < p.count; i++) col.set([c.r, c.g, c.b, Math.max(0, Math.min(1, (23 - Math.hypot(p.getX(i), p.getY(i))) / 3))], i * 4);
  disc.setAttribute("color", new T.BufferAttribute(col, 4)); disc.rotateX(-Math.PI / 2);
  const g = new T.Mesh(disc, new T.MeshStandardMaterial({ vertexColors: true, transparent: true, roughness: 1 }));
  g.receiveShadow = true; scene.add(g);
  const pts = [], step = LOW ? 8 : 4;
  for (let k = -20; k <= 20; k += step) {
    const h = Math.sqrt(21 * 21 - k * k);
    pts.push(k, 0.008, -h, k, 0.008, h, -h, 0.008, k, h, 0.008, k);
  }
  scene.add(new T.LineSegments(new T.BufferGeometry().setAttribute("position", new T.Float32BufferAttribute(pts, 3)),
    new T.LineBasicMaterial({ color: 0x26303f })));
  const road = bin(), ring = new T.RingGeometry(11.7, 13.3, 80); ring.rotateX(-Math.PI / 2);
  add(road, ring, 0x161d28, 0, 0.022, 0);
  for (let i = 0; i < 4; i++) { const s = BoxG(1.4, 0.02, 21); s.translate(0, 0, 10.5); s.rotateY(Math.PI / 4 + i * Math.PI / 2); add(road, s, 0x161d28, 0, 0.012, 0); }
  add(road, CylG(4.0, 4.0, 0.04, 48), 0x1f2a3a, 0, 0.03, 0);
  const m = mesh(road, new T.MeshStandardMaterial({ vertexColors: true, roughness: 0.95 })); m.receiveShadow = true; scene.add(m);
  // street lamps: warm dots along the ring road
  const lamps = [];
  for (let i = 0; i < 40; i++) { const a = (i / 40) * Math.PI * 2 + 0.08, r = i % 2 ? 11.6 : 13.4; lamps.push(Math.sin(a) * r, 0.55, Math.cos(a) * r); }
  scene.add(new T.Points(new T.BufferGeometry().setAttribute("position", new T.Float32BufferAttribute(lamps, 3)),
    new T.PointsMaterial({ map: TEX, color: 0xffd28a, size: 0.9, transparent: true, depthWrite: false, blending: T.AdditiveBlending })));
}
function sky() {
  const n = LOW ? 120 : 400, p = [];
  for (let i = 0; i < n; i++) {
    const th = rnd() * Math.PI * 2, y = -0.15 + rnd() * 0.95, r = 90, k = Math.sqrt(1 - y * y);
    p.push(Math.cos(th) * k * r, y * r, Math.sin(th) * k * r);
  }
  stars = new T.Points(new T.BufferGeometry().setAttribute("position", new T.Float32BufferAttribute(p, 3)),
    new T.PointsMaterial({ color: 0xcfe3ff, size: 1.6, sizeAttenuation: false, transparent: true, opacity: 0.75, fog: false, depthWrite: false }));
  scene.add(stars);
  const moon = new T.Mesh(new T.SphereGeometry(1.6, 20, 14), new T.MeshBasicMaterial({ color: 0xe8eef8, fog: false }));
  moon.position.set(-30, 13, -38); scene.add(moon, halo(TEX, 0x9fb8ee, 11, -30, 13, -38, 0.5));
}

let TEX;
function build() {
  scene = new T.Scene();
  scene.fog = new T.Fog(0x0b1424, 40, 110);
  TEX = glowTexture();
  scene.add(new T.HemisphereLight(0xa9bfee, 0x141a26, 1.9));
  sun = new T.DirectionalLight(0xc4d4ff, 1.6); sun.position.set(-14, 26, 12); scene.add(sun);
  if (!LOW) {
    sun.castShadow = true; sun.shadow.mapSize.set(1024, 1024);
    Object.assign(sun.shadow.camera, { left: -24, right: 24, top: 24, bottom: -24, near: 1, far: 70 });
    sun.shadow.bias = -0.002;
  }
  ground(); sky();

  const body = bin(), trim = bin();
  for (const [id, x, z, name, role, accent, height, foot] of SPOTS) {
    const P = { x, z, ry: id === "aegis" ? 0 : Math.atan2(-x, -z) };
    const group = new T.Group(); group.position.set(x, 0, z); group.rotation.y = P.ry; scene.add(group);
    const win = bin();
    shape(id, body, trim, win, P, accent, group);
    const winMat = new T.MeshBasicMaterial({ vertexColors: true, color: 0x777777 });
    if (win.pos.length) scene.add(mesh(win, winMat));
    const proxy = new T.Mesh(CylG(foot + 0.3, foot + 0.3, height + 1, 8), new T.MeshBasicMaterial());
    proxy.position.set(x, (height + 1) / 2, z); proxy.visible = false; proxy.userData.id = id; proxy.updateMatrixWorld(); scene.add(proxy);
    B[id] = { id, x, z, height, foot, accent, name, role, sub: role, winMat, proxy, group, dir: 0, energy: 0.2, count: 0, lit: false,
      winUntil: 0, rise: 0, beam: null, el: null };
  }
  const solid = mesh(body, new T.MeshStandardMaterial({ vertexColors: true, flatShading: true, roughness: 0.75, metalness: 0.1 }));
  solid.castShadow = solid.receiveShadow = true;
  scene.add(solid, mesh(trim, new T.MeshBasicMaterial({ vertexColors: true })));
  scene.add(halo(TEX, 0xe8eef8, 2.2, 0, 9.0, 0, 0.7));

  // the watchdog's searchlight and one marker per hot ticker
  const W = B.watchdog, cone = CylG(2.6, 0.2, 12, 24, true); cone.translate(0, 6, 0);
  const cp = cone.attributes.position, cc = new Float32Array(cp.count * 4);
  for (let i = 0; i < cp.count; i++) cc.set([0.97, 0.98, 1, 1 - cp.getY(i) / 12], i * 4);
  cone.setAttribute("color", new T.BufferAttribute(cc, 4));
  searchMat = glow(0xffffff, 0.3, { vertexColors: true, side: T.DoubleSide });
  const beam = new T.Mesh(cone, searchMat); beam.rotation.x = 55 * Math.PI / 180;
  searchPivot = new T.Group(); searchPivot.position.set(W.x, 10.5, W.z); searchPivot.rotation.y = -1.9; searchPivot.add(beam); scene.add(searchPivot);
  const ball = new T.SphereGeometry(0.22, 8, 6);
  markers = Array.from({ length: 8 }, (_, i) => {
    const m = new T.Mesh(ball, new T.MeshBasicMaterial({ color: 0x9aa1ab }));
    const a = (i / 8) * Math.PI * 2; m.position.set(W.x + Math.cos(a) * 1.7, 11.2, W.z + Math.sin(a) * 1.7); m.visible = false; scene.add(m); return m;
  });

  const e = [], c = (i) => [i & 1 ? 0.5 : -0.5, i & 2 ? 1 : 0, i & 4 ? 0.5 : -0.5];
  for (let a = 0; a < 8; a++) for (const bit of [1, 2, 4]) if (!(a & bit)) e.push(...c(a), ...c(a | bit));
  hoverBox = new T.LineSegments(new T.BufferGeometry().setAttribute("position", new T.Float32BufferAttribute(e, 3)),
    new T.LineBasicMaterial({ color: 0xeceef1, transparent: true, opacity: 0.4 }));
  hoverBox.visible = false; scene.add(hoverBox);
}

// ---------- DOM labels ----------
function node(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function makeLabels() {
  for (const [id] of SPOTS) {
    const b = B[id], el = node("button", "city-l"); el.type = "button";
    const badge = node("span", "city-b"), dot = node("i"), val = node("span"); dot.style.background = b.accent; badge.append(dot, val);
    const tag = node("span", "city-t"), n = node("b"), r = node("span"); tag.append(n, r);
    el.append(tag, badge);  // name above, badge next to the roof
    el.addEventListener("click", () => pick(id));
    el.addEventListener("focus", () => kick());
    layer.appendChild(el);
    b.el = el; b.ui = { badge, tag, val, n, r };
    paint(b);
  }
}
function paint(b) {
  const arrow = b.dir > 0 ? "↑" : b.dir < 0 ? "↓" : "", star = b.winUntil > performance.now() ? "★" : "";
  const text = [star + arrow, b.count > 99 ? "99+" : b.count > 0 ? String(b.count) : ""].filter(Boolean).join(" ");
  b.ui.val.textContent = text; b.ui.badge.classList.toggle("on", !!text);
  b.ui.n.textContent = b.name; b.ui.r.textContent = b.sub;
  b.el.classList.toggle("win", !!star); b.badged = !!text; b.size = null; b.bw = 0;
  b.el.setAttribute("aria-label", `${b.name}, ${b.sub}${b.dir > 0 ? ", buying" : b.dir < 0 ? ", selling" : ""}${b.count ? ", " + b.count + " open items" : ""}${star ? ", just won" : ""}`);
}
// screen height of a building's highest visible point: the spire tip, or the far edge of a roof
function roof(b, w, h) {
  const k = b.id === "aegis" ? 0 : b.foot * 0.75;
  let top = 1e9;
  for (const [dx, dz] of [[0, 0], [-1, 0], [1, 0], [0, -1], [0, 1]]) {
    v.set(b.x + dx * k, b.height + 0.25, b.z + dz * k).project(camera);
    top = Math.min(top, (-v.y * 0.5 + 0.5) * h);
  }
  v.set(b.x, b.height, b.z).project(camera);
  return { x: (v.x * 0.5 + 0.5) * w, y: top - 4, z: v.z };
}
// label size with and without its role line
function measure(b) {
  const el = b.el, size = () => [b.ui.tag.offsetWidth || 80, b.ui.tag.offsetHeight || 20];
  el.style.width = el.style.height = "";
  el.classList.remove("noname", "bare", "short");
  const full = size();
  el.classList.add("short");
  b.size = [full, size()];
}
function place() {
  const w = box.clientWidth, h = box.clientHeight, phone = w < 700, narrow = w < 600, used = [];
  const hit = (r) => used.some((o) => r[0] < o[2] && r[2] > o[0] && r[1] < o[3] && r[3] > o[1]);
  const items = Object.values(B).map((b) => {
    const rank = b.id === selected ? 0 : b.id === "aegis" ? 0.5 : LANDMARKS.includes(b.id) ? 1 : b.winUntil > performance.now() ? 2 : b.badged ? 3 : 4;
    return { b, ...roof(b, w, h), rank };
  });
  // the central spire stays clear of other buildings' labels
  const a = items.find((it) => it.b.id === "aegis");
  v.set(0, 3.2, 0).project(camera);
  used.push([a.x - 12, a.y + 4, a.x + 12, (-v.y * 0.5 + 0.5) * h]);
  // in order of importance: each building claims room for its badge, then its name and role, then just its name
  items.sort((a, b) => a.rank - b.rank || a.z - b.z);
  for (const it of items) {
    const { b } = it, el = b.el;
    if (!b.size) measure(b);
    if (b.badged) {
      const half = (b.bw ||= b.ui.badge.offsetWidth || 44) / 2;
      const side = 2 * half + 2;  // try above or below first, then to either side
      const [dx, dy] = [[0, 0], [0, -26], [0, 26], [-side, 0], [side, 0], [0, -52], [0, 52], [-side, -26], [side, -26], [-side, 26], [side, 26]]
        .find(([ox, oy]) => !hit([it.x + ox - half, it.y + oy - 26, it.x + ox + half, it.y + oy])) || [0, 0];
      it.x += dx; it.y += dy; used.push([it.x - half, it.y - 26, it.x + half, it.y]);
    }
    const base = b.badged ? it.y - 26 : it.y;
    const rect = ([tw, th]) => { const x = Math.max(tw / 2 + 4, Math.min(w - tw / 2 - 4, it.x)); return [x - tw / 2, base - th, x + tw / 2, base]; };
    // on a narrow screen only the desks keep their second line (it is their money)
    const forceShort = phone && !(b.id.startsWith("desk-") && /\d/.test(b.sub)) && (narrow || b.id !== selected);
    let r = null, short = forceShort;
    if (!phone || it.rank < 4) {
      for (const s of forceShort ? [true] : [false, true]) {
        const c = rect(b.size[+s]);
        if (!hit(c) && c[1] >= 2) { r = c; short = s; break; }
      }
    }
    if (r) used.push(r);
    el.classList.toggle("short", short);
    el.classList.toggle("noname", !r);
    el.classList.toggle("bare", !r && !b.badged);
    el.style.zIndex = String(10 - Math.floor(it.rank));
    const [tw, th] = r ? b.size[+short] : [0, 0];
    const ew = Math.max(44, b.badged ? b.bw : 0, tw), eh = Math.max(44, th + (b.badged ? 26 : 0));
    const cx = r ? (r[0] + r[2]) / 2 : it.x, bottom = it.y + (r || b.badged ? 0 : 22);
    el.style.transform = it.z > 1 ? "translate(-999px,0)" : `translate(${(cx - ew / 2).toFixed(1)}px,${(bottom - eh).toFixed(1)}px)`;
    el.style.width = ew + "px"; el.style.height = eh + "px";
  }
}

// ---------- data ----------
const num = (x) => (typeof x === "number" && isFinite(x) ? x : null);
const money = (x) => (x < 0 ? "-$" : "$") + Math.abs(Math.round(x)).toLocaleString("en-US");
function update(snapshot) {
  if (!snapshot || !scene) return;
  st = snapshot;
  apply();
  const fresh = [];
  for (const c of st.comms || []) { const k = `${c.time}|${c.text}`; if (!seen.has(k)) { seen.add(k); fresh.push(c); } }
  if (!first) for (const c of fresh.slice(0, 4)) react(c);
  first = false;
  kick();
}
function setExtras(x) {
  if (!x || !scene) return;
  Object.assign(extras, x);
  apply(); kick();
}
function apply() {
  const s = st || {}, heroes = (s.team && s.team.heroes) || [];
  for (const h of heroes) {
    const b = B[h.id]; if (!b || !HERO_IDS.includes(h.id)) continue;
    b.name = h.name || b.name; b.sub = h.title || b.role; b.mood = h.mood || "";
    b.energy = num(h.energy) ?? 0.2;
    b.dir = h.id === "arbiter" ? 0 : Math.sign(h.direction || 0);  // the Arbiter's direction means "live", not buy
    b.lit = !!b.dir;
  }
  const scn = s.team && s.team.scene;
  const lantern = B.lantern.mood === "on duty" || !!(s.reviewer && s.reviewer.enabled && !s.zero_cost);
  B.lantern.lit = lantern;
  if (spin.lantern) { spin.lantern.material.color.set(lantern ? 0xfff0b8 : 0x3a3560); spin.lanternGlow.material.opacity = lantern ? 0.8 : 0; }
  const live = !!(s.status && s.status.capital === "live");
  spin.columns.color.set(live ? 0x9ff4ff : 0x46566a);
  if (spin.vane && scn) spin.vane.userData.goal = { trending: 0.7, ranging: Math.PI / 2, volatile: -2.3 }[scn.regime] ?? 0;

  // the two desks
  const here = s.crypto ? "desk-crypto" : "desk-stocks", there = s.crypto ? "desk-stocks" : "desk-crypto";
  const equity = num(s.equity), start = num(s.start_equity), pos = s.positions || [];
  const b = B[here];
  b.count = pos.length;
  b.dir = pos.length ? (pos[0].side === "short" ? -1 : 1) : 0;
  b.lit = pos.length > 0; b.energy = Math.min(1, 0.4 + pos.length * 0.12);
  if (equity != null && start) {
    const ret = 100 * (equity / start - 1);
    b.sub = `${money(equity)} · ${ret >= 0 ? "+" : ""}${ret.toFixed(1)}%`;
    const t = bars[here], level = Math.max(0.02, Math.min(1, (equity / start) * 0.6));
    for (const { bar, track } of t.list) { bar.visible = track.visible = true; bar.scale.y = level * t.height * 0.9; bar.material.color.setHex(equity >= start ? UP : DOWN); }
  }
  const o = B[there], res = extras.peer && extras.peer.result, today = res && num(res.today);
  o.count = 0; o.dir = 0; o.lit = !!(res && res.trades_today);
  o.sub = today != null ? `today ${today >= 0 ? "+" : ""}${money(today)}` : "Desk tower";
  for (const { bar, track } of bars[there].list) bar.visible = track.visible = false;

  const k = extras.kalshi;
  if (k) {
    const n = (k.open_bets || []).length, eq = k.bankroll && num(k.bankroll.equity);
    B.kalshi.count = n; B.kalshi.lit = n > 0; B.kalshi.sub = k.enabled === false ? "Off" : eq != null ? `${money(eq)} paper` : B.kalshi.role;
  }
  const c = extras.crowd;
  if (c) {
    const hot = c.on_your_watchlist || [];
    B.watchdog.count = hot.length; B.watchdog.lit = !!c.ok;
    B.watchdog.sub = hot.length ? hot.slice(0, 3).join(" ") : B.watchdog.role;
    const list = [...(c.stocktwits || []), ...(c.reddit || [])];
    const byName = new Map(list.map((t) => [t.symbol, t]).reverse());
    const watched = (hot.length ? hot.map((s2) => byName.get(s2) || { symbol: s2 }) : list).slice(0, 8);
    markers.forEach((m, i) => {
      const t = watched[i]; m.visible = !!t;
      if (t) m.material.color.setHex(t.bullish_pct == null ? 0x9aa1ab : t.bullish_pct > 55 ? UP : t.bullish_pct < 45 ? DOWN : 0x9aa1ab);
    });
  }
  const a = extras.advisors, reads = a && (a.reads || (a.advisors && a.advisors.reads));
  if (reads) for (const kind of ["trend", "market", "invest"]) {
    const r = reads[kind], t = B["analyst-" + kind]; if (!r) continue;
    t.lit = true; t.sub = r.source === "claude" ? "Claude Haiku" : "Rules (free)";
    t.count = ((r.read && r.read.ideas) || []).filter((i) => i.horizon !== "avoid").length;
  }
  for (const x of Object.values(B)) paint(x);
  if (renderer) box.setAttribute("aria-label", describe());
}
function describe() {
  const names = (d) => Object.values(B).filter((b) => b.dir === d).map((b) => b.name).join(", ") || "none";
  return `Night city of the trading team. Buying: ${names(1)}. Selling: ${names(-1)}.`;
}
function react(c) {
  if (!c || (c.kind !== "win" && c.kind !== "loss") || c.hero === "arbiter") return;
  const win = c.kind === "win", desk = st && st.crypto ? "desk-crypto" : "desk-stocks";
  for (const id of [desk, c.hero]) {
    const b = B[id]; if (!b) continue;
    if (win) { b.winUntil = performance.now() + 10000; paint(b); setTimeout(() => { paint(b); kick(); }, 10100); }
    if (REDUCED) continue;
    const g = new T.TorusGeometry(1.5, win ? 0.14 : 0.09, 6, 40); g.rotateX(Math.PI / 2);
    const m = new T.Mesh(g, glow(win ? GOLD : DOWN, 1));
    m.position.set(b.x, Math.min(b.height, 5), b.z); scene.add(m);
    fx.push({ m, t: 0, life: win ? 1.2 : 0.8, grow: win ? 3 : 1.6 });
  }
  if (REDUCED) {
    toast.textContent = c.text || ""; toast.hidden = false;
    clearTimeout(toast.timer); toast.timer = setTimeout(() => { toast.hidden = true; }, 5000);
  }
}

// ---------- camera ----------
function direction() {
  const portrait = camera.aspect < 0.9, el = (portrait ? 58 : 43) * Math.PI / 180, az = (portrait ? 14 : 15) * Math.PI / 180;
  return new T.Vector3(Math.sin(az) * Math.cos(el), Math.sin(el), Math.cos(az) * Math.cos(el));
}
// the closest distance at which every building (and its label) fits, plus the offset that centres them
function fit() {
  const w = box.clientWidth || 300, h = box.clientHeight || 300, dir = direction(), portrait = camera.aspect < 0.9;
  camera.clearViewOffset();
  let lo = 15, hi = 260, bb;
  for (let i = 0; i < 24; i++) {
    const d = (lo + hi) / 2;
    camera.position.copy(dir).multiplyScalar(d); camera.position.y += 3; camera.lookAt(0, 3, 0); camera.updateMatrixWorld();
    bb = [1e9, 1e9, -1e9, -1e9];
    const room = 2 * (portrait ? 40 : 48) / h;  // headroom for a label above each roof, in screen units
    for (const b of Object.values(B)) for (const [dx, y, dz] of [[-1, 0, 0], [1, 0, 0], [0, 0, 1], [0, 0, -1], [0, 1, 0]]) {
      v.set(b.x + dx * b.foot * 0.8, y * b.height, b.z + dz * b.foot * 0.8).project(camera);
      bb = [Math.min(bb[0], v.x), Math.min(bb[1], v.y), Math.max(bb[2], v.x), Math.max(bb[3], v.y + y * room)];
    }
    if (bb[2] - bb[0] > 1.93 || bb[3] - bb[1] > 1.94) lo = d; else hi = d;
  }
  fitDist = hi;
  offX = ((bb[0] + bb[2]) / 2) * (w / 2); offY = -((bb[1] + bb[3]) / 2) * (h / 2);
  camera.setViewOffset(w, h, offX, offY, w, h);
}
function resetView() {
  if (!controls) return;
  selected = null; flight = null;
  fit();
  controls.target.set(0, 3, 0);
  camera.position.copy(direction()).multiplyScalar(fitDist).add(controls.target);
  controls.minDistance = fitDist * 0.45; controls.maxDistance = Math.max(60, fitDist * 1.35);
  scene.fog.near = fitDist; scene.fog.far = fitDist + 60;
  controls.update(); idleAt = performance.now() + 10000; kick();
}
function pick(id) {
  selected = id; idleAt = performance.now() + 30000;
  const b = B[id];
  if (box.clientWidth < 700) {
    const target = new T.Vector3(b.x, 3, b.z);
    const to = camera.position.clone().sub(controls.target).setLength(fitDist * 0.6).add(target);
    if (REDUCED) { controls.target.copy(target); camera.position.copy(to); }
    else flight = { t: 0, p0: camera.position.clone(), p1: to, q0: controls.target.clone(), q1: target };
  }
  kick();
  onPick(id);
}
function rayId(ev) {
  const r = renderer.domElement.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  const hit = ray.intersectObjects(Object.values(B).map((b) => b.proxy), false)[0];
  return hit ? hit.object.userData.id : null;
}

// ---------- loop ----------
function kick() { if (!running && renderer) { running = true; lastT = performance.now(); requestAnimationFrame(loop); } }
function loop() {
  if (!visible || document.hidden) { running = false; return; }
  const now = performance.now(), raw = (now - lastT) / 1000, dt = Math.min(0.05, raw); lastT = now; clockT += dt;
  let moving = animate(dt, clockT, now);
  if (flight) {
    flight.t = Math.min(1, flight.t + dt / 0.6);
    const k = flight.t * flight.t * (3 - 2 * flight.t);
    camera.position.lerpVectors(flight.p0, flight.p1, k); controls.target.lerpVectors(flight.q0, flight.q1, k);
    if (flight.t >= 1) flight = null;
    moving = true;
  }
  controls.autoRotate = !REDUCED && !flight && now > idleAt;
  const changed = controls.update(dt);
  renderer.render(scene, camera);
  place();
  // a slow device sheds stars and shadows
  slowFor = raw > 0.024 && raw < 0.5 ? slowFor + raw : 0;
  if (slowFor > 3 && stars.visible) { stars.visible = false; sun.castShadow = false; }
  if (REDUCED && !moving && !changed) { running = false; return; }
  requestAnimationFrame(loop);
}
function animate(dt, t, now) {
  const wave = REDUCED ? 0.5 : 0.5 + 0.5 * Math.sin(t * Math.PI * 2 * 1.2);
  for (const b of Object.values(B)) {
    b.winMat.color.setScalar(b.lit ? (REDUCED ? 0.85 : 0.6 + 0.7 * wave * (0.4 + 0.6 * b.energy)) : 0.55);
    if (b.dir) {
      if (!b.beam) {
        const g = CylG(0.9, 0.5, 1, 14, true); g.translate(0, 0.5, 0);
        const gp = g.attributes.position, fade = new Float32Array(gp.count * 4);
        for (let i = 0; i < gp.count; i++) fade.set([1, 1, 1, 1 - 0.92 * gp.getY(i)], i * 4);
        g.setAttribute("color", new T.BufferAttribute(fade, 4));
        b.beam = new T.Mesh(g, glow(UP, 0.4, { side: T.DoubleSide, vertexColors: true })); b.beam.position.set(b.x, b.height, b.z); scene.add(b.beam);
      }
      b.rise = REDUCED ? 1 : Math.min(1, b.rise + dt / 0.6);
      b.beam.visible = true; b.beam.material.color.setHex(b.dir > 0 ? UP : DOWN);
      b.beam.material.opacity = REDUCED ? 0.55 : 0.36 + 0.2 * wave;
      b.beam.scale.y = Math.max(0.01, b.rise * BEAM_H * (0.55 + 0.45 * b.energy));
    } else if (b.beam) { b.beam.visible = false; b.rise = 0; }
  }
  if (spin.vane) spin.vane.rotation.y += ((spin.vane.userData.goal || 0) - spin.vane.rotation.y) * (REDUCED ? 1 : Math.min(1, dt * 2));
  if (REDUCED) return false;
  spin.disc.rotation.y += dt * 0.6;
  const p = 1 + (B.pulse.lit ? 0.12 * wave : 0); spin.pulse.scale.set(p, 1, p);
  searchPivot.rotation.y += dt * Math.PI * 2 / 14;
  markers.forEach((m, i) => { m.position.y = 11.2 + Math.sin(t * 2 + i) * 0.2; });
  for (const k of tickers) k.t.offset.x = (t * 0.08) % 1;
  for (let i = fx.length - 1; i >= 0; i--) {
    const f = fx[i]; f.t += dt / f.life;
    const s = 1 + f.grow * f.t; f.m.scale.set(s, 1, s); f.m.material.opacity = Math.max(0, 1 - f.t);
    if (f.t >= 1) { scene.remove(f.m); f.m.geometry.dispose(); f.m.material.dispose(); fx.splice(i, 1); }
  }
  return true;
}

function resize() {
  const w = box.clientWidth, h = box.clientHeight;
  if (!w || !h) return;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, w < 700 ? 1.5 : 2));
  renderer.setSize(w, h, false);
  camera.aspect = w / h; camera.updateProjectionMatrix();
  for (const b of Object.values(B)) b.size = null;
  if (Math.abs(w - lastW) > 40 || Math.abs(h - lastH) > 40) { lastW = w; lastH = h; camera.fov = w < 700 ? 48 : 40; camera.updateProjectionMatrix(); resetView(); }
  else camera.setViewOffset(w, h, offX, offY, w, h);
  kick();
}
function mount(container, onPickFn) {
  if (!supported()) return false;
  box = container; if (onPickFn) onPick = onPickFn;
  LOW = (box.clientWidth || innerWidth) < 700;
  try { renderer = new T.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" }); } catch { return false; }
  renderer.shadowMap.enabled = !LOW;
  renderer.domElement.className = "city-canvas";
  if (!document.adoptedStyleSheets.some((s) => s.isCity)) {
    const sheet = new CSSStyleSheet(); sheet.replaceSync(CSS); sheet.isCity = true;
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  }
  layer = node("div", "city-layer"); toast = node("div", "city-toast"); toast.hidden = true; toast.setAttribute("role", "status");
  box.replaceChildren(renderer.domElement, layer, toast);
  box.classList.add("city-sky");
  if (getComputedStyle(box).position === "static") box.style.position = "relative";
  box.setAttribute("role", "group");
  camera = new T.PerspectiveCamera(40, 1, 0.5, 500);
  build();
  makeLabels();
  controls = new T.OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true; controls.dampingFactor = 0.08; controls.enablePan = false;
  controls.minPolarAngle = (LOW ? 30 : 25) * Math.PI / 180; controls.maxPolarAngle = (LOW ? 70 : 75) * Math.PI / 180;
  controls.autoRotateSpeed = 0.19;  // about 0.02 rad/s
  controls.addEventListener("start", () => { idleAt = performance.now() + 10000; flight = null; kick(); });
  controls.addEventListener("change", kick);
  let down = null, lastTap = 0;
  const canvas = renderer.domElement;
  canvas.addEventListener("pointerdown", (e) => { down = e.isPrimary ? [e.clientX, e.clientY] : null; kick(); });
  canvas.addEventListener("pointerup", (e) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 8) return;
    const id = rayId(e), now = performance.now();
    if (id) pick(id); else if (now - lastTap < 350) resetView();
    lastTap = now;
  });
  canvas.addEventListener("dblclick", (e) => { if (!rayId(e)) resetView(); });
  canvas.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse") return;
    const b = B[rayId(e)];
    canvas.style.cursor = b ? "pointer" : "grab";
    hoverBox.visible = !!b;
    if (b) { const s = b.foot * 1.6; hoverBox.position.set(b.x, 0, b.z); hoverBox.rotation.y = b.group.rotation.y; hoverBox.scale.set(s, b.height, s); }
    kick();
  });
  new ResizeObserver(resize).observe(box);
  new IntersectionObserver((es) => { visible = es[es.length - 1].isIntersecting; kick(); }).observe(box);
  document.addEventListener("visibilitychange", kick);
  resize();
  if (st) apply();
  return true;
}
function setBars() {}  // the city has no price chart

window.CITY3D = { mount, update, setBars, setExtras, resetView, supported };
