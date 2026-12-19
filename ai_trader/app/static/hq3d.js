/* Hero HQ in 3D: the trading floor where the hero team works, built with three.js.
   Everything on screen is driven by the desk snapshot and its real bars:
   - the holographic table shows live candlesticks of the symbol the team is watching;
   - beams carry each analyst's call (green buy, red sell, grey idle) to Commander Aegis,
     brighter and faster with conviction;
   - the chain Aegis -> Bulwark -> Longshot -> Vault lights up when a trade goes through;
   - the vault cheers (confetti) on wins and ripples red on losses;
   - teal orbs circle heroes whose Gemini research brain has reported;
   - the sky and particles follow the market regime.
   Drag to orbit, scroll or pinch to zoom, tap a hero to open their profile.
   Falls back to the 2D HQ when WebGL is missing; honours prefers-reduced-motion. */

import * as T from "./vendor/three.js";

const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const UP = 0x2fd15a, DOWN = 0xf05a5b, IDLE = 0x5d6b80, GOLD = 0xf2b33d, BRAIN = 0x19d3b0;
const SKY = { trending: [0x0b1a33, 0x1c4f9c], ranging: [0x150f2e, 0x4a3aa6], volatile: [0x240b16, 0x9c2a3e],
  mixed: [0x0f1720, 0x2f5f6e], quiet: [0x10141b, 0x3a4250] };
const LAYOUT = {   // x, z on the floor (camera looks from +z)
  forge: [-6.6, 2.2], mirror: [-4.0, 4.6], skybreaker: [-0.9, 5.6], blur: [2.3, 5.4], pulse: [5.0, 4.0],
  vane: [7.2, 1.2], aegis: [0, -3.4], bulwark: [-3.6, -5.6], lantern: [-7.0, -3.4], arbiter: [4.2, -6.4],
  longshot: [0.6, -7.6], vault: [6.8, -3.2],
};
const ANALYSTS = ["forge", "mirror", "skybreaker", "blur", "pulse"];
const CHAIN = [["aegis", "bulwark"], ["bulwark", "longshot"], ["longshot", "vault"]];
const EMBLEMS = {
  core: "M12 5a7 7 0 1 1 0 14a7 7 0 1 1 0-14Z M12 10a2 2 0 1 1 0 4a2 2 0 1 1 0-4Z",
  ring: "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16Z M5 12h14",
  bolt: "M13 3L6 13h5l-1 8l7-11h-5l1-7Z",
  chevrons: "M5 6l6 6l-6 6 M12 6l6 6l-6 6",
  wave: "M3 12h4l2-5l3 10l3-8l2 3h4",
  compass: "M12 3v3 M12 18v3 M3 12h3 M18 12h3 M12 8l3 4l-3 4l-3-4Z",
  star: "M12 3l2.6 5.6l6.1.7l-4.5 4.2l1.2 6l-5.4-3l-5.4 3l1.2-6l-4.5-4.2l6.1-.7Z",
  shield: "M12 3l7 3v5c0 5-3 8-7 10c-4-2-7-5-7-10V6Z",
  lantern: "M9 4h6 M8 7h8l-1 10H9Z M10 20h4 M12 10v4",
  scales: "M12 4v16 M8 20h8 M5 8h14 M5 8l-2 5h4Z M19 8l-2 5h4Z",
  target: "M12 4a8 8 0 1 1 0 16a8 8 0 1 1 0-16Z M12 8a4 4 0 1 1 0 8a4 4 0 1 1 0-8Z M12 11.5v1",
};

let box, renderer, scene, camera, controls, overlay, tip, clock, onPick = () => {};
let running = false, visible = true, dirty = true;
let team = null, heroesById = {}, figures = {}, beams = {}, chainBeams = [], pulses = [], orbs = [];
let ambient, ambientVel, confetti = null, ripples = [], vault, holo, holoLabel, holoKey = "";
let skyTop, skyBottom, keyLight, seen = new Set(), first = true, bubbleQ = [], talking = false;
const ray = new T.Raycaster(), ndc = new T.Vector2();

function supported() {
  try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); }
  catch { return false; }
}

// ---------- canvas textures (emblems, labels) ----------
function emblemTexture(emblem, color) {
  const c = document.createElement("canvas"); c.width = c.height = 128;
  const g = c.getContext("2d");
  g.fillStyle = "#0b0f16"; g.beginPath(); g.arc(64, 64, 60, 0, 6.283); g.fill();
  g.lineWidth = 5; g.strokeStyle = color; g.beginPath(); g.arc(64, 64, 57, 0, 6.283); g.stroke();
  g.translate(64 - 36, 64 - 36); g.scale(3, 3);
  g.lineWidth = 1.8; g.lineJoin = g.lineCap = "round"; g.strokeStyle = "#ffffff";
  g.stroke(new Path2D(EMBLEMS[emblem] || EMBLEMS.core));
  const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; return t;
}
function labelSprite(text, sub, color) {
  const c = document.createElement("canvas"); c.width = 512; c.height = 128;
  const sp = new T.Sprite(new T.SpriteMaterial({ transparent: true, depthWrite: false }));
  sp.userData.canvas = c;
  drawLabel(sp, text, sub, color);
  return sp;
}
function drawLabel(sp, text, sub, color) {
  const c = sp.userData.canvas, g = c.getContext("2d");
  g.clearRect(0, 0, c.width, c.height);
  g.fillStyle = "rgba(8,12,18,0.78)";
  g.beginPath(); g.roundRect(6, 10, 500, sub ? 108 : 70, 22); g.fill();
  g.strokeStyle = color; g.lineWidth = 4; g.stroke();
  g.fillStyle = "#ffffff"; g.font = "600 44px system-ui, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
  g.fillText(text, 256, 45);
  if (sub) { g.fillStyle = "#c9d1dc"; g.font = "32px system-ui, sans-serif"; g.fillText(sub, 256, 92); }
  if (sp.material.map) sp.material.map.dispose();
  sp.material.map = new T.CanvasTexture(c); sp.material.map.colorSpace = T.SRGBColorSpace; sp.material.needsUpdate = true;
}

// ---------- build the floor ----------
function build() {
  scene = new T.Scene();
  scene.fog = new T.Fog(0x0b1220, 22, 46);
  // gradient sky dome
  skyTop = new T.Color(0x1c4f9c); skyBottom = new T.Color(0x0b1a33);
  const sky = new T.Mesh(new T.SphereGeometry(60, 32, 16), new T.ShaderMaterial({
    side: T.BackSide, depthWrite: false, fog: false,
    uniforms: { top: { value: skyTop }, bottom: { value: skyBottom } },
    vertexShader: "varying float h; void main(){ h = normalize(position).y; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.0); }",
    fragmentShader: "uniform vec3 top; uniform vec3 bottom; varying float h; void main(){ gl_FragColor = vec4(mix(bottom, top, smoothstep(-0.1, 0.7, h)), 1.0); }",
  }));
  scene.add(sky);

  scene.add(new T.HemisphereLight(0xbcd3ff, 0x0b0f16, 0.9));
  keyLight = new T.DirectionalLight(0xffffff, 1.6); keyLight.position.set(6, 14, 8); scene.add(keyLight);

  // the floor: a dark disc with glowing rings and spokes
  const floor = new T.Mesh(new T.CircleGeometry(12, 96),
    new T.MeshStandardMaterial({ color: 0x0c1119, metalness: 0.6, roughness: 0.45 }));
  floor.rotation.x = -Math.PI / 2; scene.add(floor);
  const lines = [];
  for (const r of [3, 6, 9, 11.8]) {
    for (let i = 0; i < 128; i++) {
      const a = i / 128 * 6.283, b = (i + 1) / 128 * 6.283;
      lines.push(Math.cos(a) * r, 0.01, Math.sin(a) * r, Math.cos(b) * r, 0.01, Math.sin(b) * r);
    }
  }
  for (let i = 0; i < 24; i++) { const a = i / 24 * 6.283; lines.push(Math.cos(a) * 3, 0.01, Math.sin(a) * 3, Math.cos(a) * 11.8, 0.01, Math.sin(a) * 11.8); }
  const lg = new T.BufferGeometry(); lg.setAttribute("position", new T.Float32BufferAttribute(lines, 3));
  scene.add(new T.LineSegments(lg, new T.LineBasicMaterial({ color: 0x2a6fd6, transparent: true, opacity: 0.22 })));

  // the holo table
  const table = new T.Mesh(new T.CylinderGeometry(2.4, 2.7, 0.7, 48),
    new T.MeshStandardMaterial({ color: 0x141c28, metalness: 0.8, roughness: 0.3 }));
  table.position.y = 0.35; scene.add(table);
  const rim = new T.Mesh(new T.TorusGeometry(2.4, 0.05, 8, 64), new T.MeshBasicMaterial({ color: 0x3aa0ff }));
  rim.rotation.x = Math.PI / 2; rim.position.y = 0.71; scene.add(rim);
  holo = new T.Group(); holo.position.y = 1.0; scene.add(holo);
  holoLabel = labelSprite("Waiting for market data", "", "#3aa0ff");
  holoLabel.scale.set(3.4, 0.85, 1); holoLabel.position.set(0, 4.15, 0); scene.add(holoLabel);

  // the vault
  vault = new T.Group();
  const body = new T.Mesh(new T.CylinderGeometry(1.0, 1.1, 1.3, 32),
    new T.MeshStandardMaterial({ color: GOLD, metalness: 0.9, roughness: 0.25, emissive: GOLD, emissiveIntensity: 0.12 }));
  body.position.y = 0.65;
  const door = new T.Mesh(new T.TorusGeometry(0.45, 0.07, 10, 32), new T.MeshStandardMaterial({ color: 0xfff1c4, metalness: 1, roughness: 0.2 }));
  door.position.set(0, 0.7, 1.08);
  vault.add(body, door);
  vault.userData.body = body;
  const vl = labelSprite("Vault", "your account", "#f2b33d"); vl.scale.set(2.2, 0.55, 1); vl.position.y = 2.1; vault.add(vl);
  vault.userData.label = vl;
  vault.position.set(LAYOUT.vault[0], 0, LAYOUT.vault[1]); scene.add(vault);

  // ambient particles ("weather")
  const n = REDUCED ? 0 : 500;
  const pos = new Float32Array(n * 3); ambientVel = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) { pos[i * 3] = (Math.random() - 0.5) * 30; pos[i * 3 + 1] = Math.random() * 12; pos[i * 3 + 2] = (Math.random() - 0.5) * 30; }
  const ag = new T.BufferGeometry(); ag.setAttribute("position", new T.BufferAttribute(pos, 3));
  ambient = new T.Points(ag, new T.PointsMaterial({ color: 0x8fc3ff, size: 0.06, transparent: true, opacity: 0.7, depthWrite: false }));
  scene.add(ambient);
}

function makeFigure(h) {
  const col = new T.Color(h.color);
  const g = new T.Group();
  const base = new T.Mesh(new T.RingGeometry(0.62, 0.8, 40), new T.MeshBasicMaterial({ color: col, transparent: true, opacity: 0.8, side: T.DoubleSide }));
  base.rotation.x = -Math.PI / 2; base.position.y = 0.02;
  const mat = new T.MeshStandardMaterial({ color: col, metalness: 0.35, roughness: 0.4, emissive: col, emissiveIntensity: 0.25 });
  const torso = new T.Mesh(new T.CapsuleGeometry(0.42, 0.9, 6, 16), mat); torso.position.y = 1.0;
  const head = new T.Mesh(new T.SphereGeometry(0.32, 24, 16), new T.MeshStandardMaterial({ color: 0xe9edf2, metalness: 0.2, roughness: 0.5 }));
  head.position.y = 1.95;
  const visor = new T.Mesh(new T.BoxGeometry(0.42, 0.09, 0.2), new T.MeshBasicMaterial({ color: col })); visor.position.set(0, 1.98, 0.22);
  const cape = new T.Mesh(new T.PlaneGeometry(0.85, 1.25, 1, 4), new T.MeshStandardMaterial({ color: col, side: T.DoubleSide, metalness: 0.1, roughness: 0.8 }));
  cape.position.set(0, 1.05, -0.4); cape.rotation.x = 0.12;
  const emblem = new T.Sprite(new T.SpriteMaterial({ map: emblemTexture(h.emblem, h.color), depthWrite: false }));
  emblem.scale.set(0.62, 0.62, 1); emblem.position.y = 2.75;
  const cone = new T.Mesh(new T.ConeGeometry(0.16, 0.34, 16), new T.MeshBasicMaterial({ color: IDLE }));
  cone.position.y = 3.25; cone.visible = false;
  const label = labelSprite(h.name, "", h.color); label.scale.set(2.0, 0.5, 1); label.position.y = -0.05; label.center.set(0.5, 1);
  const body = new T.Group(); body.add(torso, head, visor, cape);
  g.add(base, body, emblem, cone, label);
  for (const m of [torso, head, visor, cape, base]) m.userData.hero = h.id;
  emblem.userData.hero = h.id;
  const [x, z] = LAYOUT[h.id] || [0, 0];
  g.position.set(x, 0, z);
  g.lookAt(0, 0, 0);
  g.userData = { id: h.id, body, mat, base, cone, emblem, phase: Math.random() * 6.28, energy: 0.3 };
  scene.add(g);
  return g;
}

function curve(a, b, lift = 2.2) {
  const pa = new T.Vector3(a.x, 2.2, a.z), pb = new T.Vector3(b.x, 2.2, b.z);
  const mid = pa.clone().add(pb).multiplyScalar(0.5); mid.y += lift;
  return new T.QuadraticBezierCurve3(pa, mid, pb);
}
function beam(fromId, toId, color, lift) {
  const a = fromId === "vault" ? vault.position : figures[fromId].position;
  const b = toId === "vault" ? vault.position : figures[toId].position;
  const c = curve(a, b, lift);
  const mesh = new T.Mesh(new T.TubeGeometry(c, 40, 0.035, 6, false),
    new T.MeshBasicMaterial({ color, transparent: true, opacity: 0.35, blending: T.AdditiveBlending, depthWrite: false }));
  scene.add(mesh);
  return { mesh, curve: c, rate: 0, color };
}
function spawnPulse(b, color, speed = 0.5) {
  const m = new T.Mesh(new T.SphereGeometry(0.09, 10, 8), new T.MeshBasicMaterial({ color, transparent: true, blending: T.AdditiveBlending, depthWrite: false }));
  scene.add(m);
  pulses.push({ m, curve: b.curve, t: 0, speed });
}

// ---------- holographic candlesticks ----------
function setBars(data) {
  if (!holo || !data || !data.bars || !data.bars.length) return;
  const bars = data.bars.slice(-48);
  const key = data.symbol + bars[bars.length - 1][0] + bars.length;
  if (key === holoKey) return;
  holoKey = key;
  holo.clear();
  let lo = Infinity, hi = -Infinity;
  for (const b of bars) { lo = Math.min(lo, b[3]); hi = Math.max(hi, b[2]); }
  const span = Math.max(hi - lo, 1e-9), W = 3.6, H = 2.4, step = W / bars.length;
  const y = (p) => (p - lo) / span * H;
  const bodyGeo = new T.BoxGeometry(step * 0.62, 1, 0.08), wickGeo = new T.BoxGeometry(step * 0.14, 1, 0.04);
  const upM = new T.MeshBasicMaterial({ color: UP, transparent: true, opacity: 0.9 });
  const dnM = new T.MeshBasicMaterial({ color: DOWN, transparent: true, opacity: 0.9 });
  bars.forEach((b, i) => {
    const [, o, h, l, c] = b, up = c >= o, m = up ? upM : dnM, x = -W / 2 + step * (i + 0.5);
    const bh = Math.max(Math.abs(y(c) - y(o)), 0.015);
    const body = new T.Mesh(bodyGeo, m); body.scale.y = bh; body.position.set(x, (y(c) + y(o)) / 2, 0);
    const wick = new T.Mesh(wickGeo, m); wick.scale.y = Math.max(y(h) - y(l), 0.01); wick.position.set(x, (y(h) + y(l)) / 2, 0);
    holo.add(body, wick);
  });
  // VWAP line
  const pts = bars.map((b, i) => b[6] == null ? null : new T.Vector3(-W / 2 + step * (i + 0.5), y(b[6]), 0.06)).filter(Boolean);
  if (pts.length > 1) holo.add(new T.Line(new T.BufferGeometry().setFromPoints(pts), new T.LineBasicMaterial({ color: 0xf2b33d })));
  const frame = new T.Mesh(new T.PlaneGeometry(W + 0.4, H + 0.5), new T.MeshBasicMaterial({ color: 0x2a6fd6, transparent: true, opacity: 0.08, side: T.DoubleSide, depthWrite: false }));
  frame.position.y = H / 2; holo.add(frame);
  const last = bars[bars.length - 1][4], first = bars[0][1], chg = (last / first - 1) * 100;
  drawLabel(holoLabel, `${data.symbol}  ${last.toFixed(2)}`, `${chg >= 0 ? "▲" : "▼"} ${Math.abs(chg).toFixed(2)}% · ${data.regime || ""} · VWAP gold`, chg >= 0 ? "#2fd15a" : "#f05a5b");
  dirty = true;
}

// ---------- data in ----------
function update(st) {
  team = st.team;
  if (!team) return;
  heroesById = Object.fromEntries(team.heroes.map((h) => [h.id, h]));
  for (const h of team.heroes) if (!figures[h.id] && LAYOUT[h.id]) figures[h.id] = makeFigure(h);
  if (!beams.forge && figures.aegis) {
    for (const id of ANALYSTS) if (figures[id]) beams[id] = beam(id, "aegis", IDLE, 2.4);
    if (figures.vane) beams.vane = beam("vane", "aegis", 0x9a7cff, 1.6);
    for (const [a, b] of CHAIN) if ((figures[a] || a === "vault") && (figures[b] || b === "vault")) chainBeams.push(beam(a, b, GOLD, 1.2));
  }
  for (const h of team.heroes) {
    const f = figures[h.id]; if (!f) continue;
    f.userData.energy = h.energy || 0.2;
    f.userData.mat.emissiveIntensity = 0.12 + 0.7 * (h.energy || 0);
    const isAnalyst = ANALYSTS.includes(h.id);
    f.userData.cone.visible = isAnalyst && !!h.direction;
    if (h.direction) {
      f.userData.cone.material.color.setHex(h.direction > 0 ? UP : DOWN);
      f.userData.cone.rotation.z = h.direction > 0 ? 0 : Math.PI;
    }
    const b = beams[h.id];
    if (b) {
      const col = h.direction > 0 ? UP : h.direction < 0 ? DOWN : IDLE;
      b.color = col; b.mesh.material.color.setHex(col);
      b.mesh.material.opacity = h.direction ? 0.25 + 0.5 * h.energy : 0.12;
      b.rate = h.direction ? 0.4 + 2.2 * h.energy * Math.min(2, h.power || 1) : 0.15;
    }
    // Gemini brain orbs
    const has = f.userData.orb;
    if (h.brain && h.brain.linked && !has) {
      const orb = new T.Mesh(new T.SphereGeometry(0.11, 12, 8), new T.MeshBasicMaterial({ color: BRAIN }));
      scene.add(orb); f.userData.orb = orb; orbs.push({ orb, f, p: Math.random() * 6.28 });
    } else if (has) has.visible = !!(h.brain && h.brain.linked);
  }
  const sc = team.scene, regime = sc ? sc.regime : "quiet";
  const [bottom, top] = SKY[regime] || SKY.mixed;
  skyBottom.setHex(bottom); skyTop.setHex(top); scene.fog.color.setHex(bottom);
  ambient.material.color.setHex(regime === "volatile" ? 0xff8f9a : regime === "trending" ? 0x8fc3ff : 0xb9a8ff);
  // vault label
  if (st.equity != null) {
    const dp = st.day_pnl || 0;
    drawLabel(vault.userData.label, "$" + st.equity.toLocaleString("en-US", { maximumFractionDigits: 2 }),
      `today ${dp >= 0 ? "+" : "−"}$${Math.abs(dp).toFixed(2)}`, dp >= 0 ? "#f2b33d" : "#f05a5b");
  }
  // radio chatter -> bubbles + effects
  const fresh = [];
  for (const c of st.comms || []) { const k = c.time + c.text; if (!seen.has(k)) { seen.add(k); fresh.push(c); } }
  if (!first) for (const c of fresh.slice(0, 3).reverse()) react(c);
  first = false;
  box.setAttribute("aria-label", describe());
  dirty = true; kick();
}
function describe() {
  const sc = team && team.scene;
  if (!sc) return "3D Hero HQ: waiting for the first market data";
  const bulls = team.heroes.filter((h) => h.direction > 0).map((h) => h.name);
  const bears = team.heroes.filter((h) => h.direction < 0).map((h) => h.name);
  return `3D Hero HQ watching ${sc.symbol} in ${sc.regime} weather. Bullish: ${bulls.join(", ") || "none"}. Bearish: ${bears.join(", ") || "none"}.`;
}
function react(c) {
  bubble(c.hero, c.text, c.kind);
  if (REDUCED) return;
  if (c.kind === "win") burst();
  else if (c.kind === "loss") ripple(DOWN);
  else if (c.kind === "alert") ripple(0xf2a600, figures[c.hero] ? figures[c.hero].position : vault.position);
  else for (const b of chainBeams) for (let i = 0; i < 4; i++) setTimeout(() => spawnPulse(b, 0xffffff, 0.9), i * 90);
}
function burst() {
  const n = 160, pos = new Float32Array(n * 3), col = new Float32Array(n * 3), vel = [];
  const cols = [UP, GOLD, 0x3aa0ff, 0xe24d8b].map((c) => new T.Color(c));
  for (let i = 0; i < n; i++) {
    pos.set([vault.position.x, 1.6, vault.position.z], i * 3);
    const c = cols[i % 4]; col.set([c.r, c.g, c.b], i * 3);
    const a = Math.random() * 6.28, s = 2 + Math.random() * 3;
    vel.push([Math.cos(a) * s * 0.4, 3 + Math.random() * 4, Math.sin(a) * s * 0.4]);
  }
  const g = new T.BufferGeometry(); g.setAttribute("position", new T.BufferAttribute(pos, 3)); g.setAttribute("color", new T.BufferAttribute(col, 3));
  if (confetti) scene.remove(confetti.points);
  confetti = { points: new T.Points(g, new T.PointsMaterial({ size: 0.13, vertexColors: true, transparent: true })), vel, life: 1 };
  scene.add(confetti.points);
  vault.userData.body.material.emissiveIntensity = 0.9;
}
function ripple(color, at) {
  const m = new T.Mesh(new T.RingGeometry(0.9, 1.0, 48), new T.MeshBasicMaterial({ color, transparent: true, opacity: 0.9, side: T.DoubleSide }));
  m.rotation.x = -Math.PI / 2; const p = at || vault.position; m.position.set(p.x, 0.04, p.z);
  scene.add(m); ripples.push({ m, life: 1 });
}

// one speech bubble at a time
function bubble(id, text, kind) {
  if (kind === "idle" && (talking || bubbleQ.length)) return;
  bubbleQ.push([id, text, kind]); bubbleQ = bubbleQ.slice(-4);
  if (!talking) nextBubble();
}
function nextBubble() {
  const item = bubbleQ.shift();
  if (!item) { talking = false; return; }
  talking = true; showBubble(...item); setTimeout(nextBubble, 3800);
}
function showBubble(id, text, kind) {
  const f = figures[id] || figures.aegis; if (!f) return;
  const h = heroesById[id];
  const b = document.createElement("div"); b.className = "hq-bubble above " + (kind || "");
  const n = document.createElement("b"); n.textContent = h ? h.name : id;
  const s = document.createElement("span"); s.textContent = text;
  b.append(n, s); overlay.append(b);
  b.userData = f;
  bubbleEls.push(b);
  setTimeout(() => b.classList.add("gone"), 3300);
  setTimeout(() => { b.remove(); bubbleEls = bubbleEls.filter((x) => x !== b); }, 3800);
}
let bubbleEls = [];
const tmp = new T.Vector3();
function placeOverlays() {
  const W = box.clientWidth, H = box.clientHeight;
  for (const b of bubbleEls) {
    tmp.copy(b.userData.position); tmp.y = 3.3; tmp.project(camera);
    const x = (tmp.x + 1) / 2 * W, y = (1 - tmp.y) / 2 * H, bw = Math.min(W * 0.6, 250);
    b.style.width = bw + "px";
    b.style.left = Math.max(6, Math.min(W - bw - 6, x - bw / 2)) + "px";
    b.style.top = Math.max(4, y - b.offsetHeight - 8) + "px";
  }
}

// ---------- loop ----------
function kick() {
  const want = visible && document.visibilityState === "visible" && team;
  if (want && !running) { running = true; clock.getDelta(); requestAnimationFrame(loop); }
  if (!want) running = false;
}
function loop() {
  if (!running) return;
  const dt = Math.min(0.05, clock.getDelta()), t = clock.elapsedTime;
  if (!REDUCED) animate(dt, t);
  const moved = controls.update();
  if (!REDUCED || moved || dirty) {
    renderer.render(scene, camera);
    placeOverlays();
    dirty = false;
  }
  requestAnimationFrame(loop);
}
function animate(dt, t) {
  for (const f of Object.values(figures)) {
    const u = f.userData, e = u.energy;
    u.body.position.y = Math.sin(t * (1.2 + 2.2 * e) + u.phase) * 0.05 * (0.5 + e);
    u.emblem.position.y = 2.75 + Math.sin(t * 1.5 + u.phase) * 0.06;
    u.base.material.opacity = 0.45 + 0.4 * (0.5 + 0.5 * Math.sin(t * (1 + 3 * e) + u.phase));
    if (u.cone.visible) u.cone.rotation.y += dt * 2.5;
  }
  for (const b of Object.values(beams)) if (Math.random() < b.rate * dt) spawnPulse(b, b.color, 0.35 + 0.5 * Math.random());
  for (const b of chainBeams) if (Math.random() < 0.08 * dt) spawnPulse(b, GOLD, 0.4);
  pulses = pulses.filter((p) => {
    p.t += p.speed * dt;
    if (p.t >= 1) { scene.remove(p.m); p.m.geometry.dispose(); return false; }
    p.m.position.copy(p.curve.getPoint(p.t)); return true;
  });
  for (const o of orbs) {
    o.p += dt * 2.2;
    o.orb.position.set(o.f.position.x + Math.cos(o.p) * 0.8, 2.3 + Math.sin(o.p * 1.7) * 0.25, o.f.position.z + Math.sin(o.p) * 0.8);
  }
  holo.rotation.y = Math.sin(t * 0.25) * 0.5;
  holo.lookAt(camera.position.x, holo.position.y, camera.position.z);
  const vb = vault.userData.body;
  vb.material.emissiveIntensity = Math.max(0.12, vb.material.emissiveIntensity * 0.985);
  vault.scale.setScalar(1 + 0.025 * Math.max(0, Math.sin(t * 2.4)) ** 8);
  if (confetti) {
    const p = confetti.points.geometry.attributes.position;
    confetti.vel.forEach((v, i) => { v[1] -= 6 * dt; p.array[i * 3] += v[0] * dt; p.array[i * 3 + 1] = Math.max(0.05, p.array[i * 3 + 1] + v[1] * dt); p.array[i * 3 + 2] += v[2] * dt; });
    p.needsUpdate = true; confetti.life -= dt * 0.4; confetti.points.material.opacity = Math.max(0, confetti.life);
    if (confetti.life <= 0) { scene.remove(confetti.points); confetti = null; }
  }
  ripples = ripples.filter((r) => { r.life -= dt * 0.6; r.m.scale.setScalar(1 + (1 - r.life) * 5); r.m.material.opacity = r.life; if (r.life <= 0) { scene.remove(r.m); return false; } return true; });
  const regime = team && team.scene ? team.scene.regime : "quiet", ap = ambient.geometry.attributes.position, a = ap.array;
  const sp = { trending: 1.2, ranging: 0.25, volatile: 2.4, mixed: 0.5, quiet: 0.2 }[regime] || 0.4;
  for (let i = 0; i < a.length; i += 3) {
    if (regime === "volatile") { a[i] += (Math.random() - 0.5) * sp * dt * 4; a[i + 1] -= sp * dt * 2; }
    else if (regime === "trending") { a[i + 1] += sp * dt * (team.scene.consensus >= 0 ? 1 : -1); a[i] += 0.2 * dt; }
    else { a[i] += Math.sin(t * 0.3 + i) * sp * dt; a[i + 1] += Math.cos(t * 0.2 + i) * sp * dt * 0.3; }
    if (a[i + 1] > 12) a[i + 1] = 0; if (a[i + 1] < 0) a[i + 1] = 12;
    if (a[i] > 15) a[i] = -15; if (a[i] < -15) a[i] = 15;
  }
  ap.needsUpdate = true;
  keyLight.intensity = regime === "volatile" && Math.random() < 0.004 ? 5 : 1.6 + (keyLight.intensity - 1.6) * 0.9;
}

// ---------- mount ----------
function resize() {
  const W = box.clientWidth, H = box.clientHeight;
  if (!W || !H) return;
  renderer.setSize(W, H, false);
  camera.aspect = W / H;
  camera.fov = W < 600 ? 58 : 45;
  camera.updateProjectionMatrix();
  dirty = true; if (!running && team) renderer.render(scene, camera);
}
function pickAt(ev) {
  const r = renderer.domElement.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  for (const hit of ray.intersectObjects(scene.children, true)) {
    let o = hit.object;
    while (o && !(o.userData && o.userData.hero)) o = o.parent;
    if (o) return o.userData.hero;
  }
  return null;
}
function mount(container, pick) {
  if (!supported()) return false;
  box = container; onPick = pick;
  try {
    renderer = new T.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  } catch { return false; }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
  renderer.toneMapping = T.ACESFilmicToneMapping;
  renderer.domElement.className = "hq3d-canvas";
  overlay = document.createElement("div"); overlay.className = "hq-overlay";
  tip = document.createElement("div"); tip.className = "hq3d-tip"; tip.hidden = true;
  box.replaceChildren(renderer.domElement, overlay, tip);
  box.setAttribute("role", "img");
  camera = new T.PerspectiveCamera(45, 1, 0.1, 200);
  camera.position.set(0, 9.5, 16.5);
  build();
  controls = new T.OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 1.6, -0.5);
  controls.enableDamping = true; controls.dampingFactor = 0.08; controls.enablePan = false;
  controls.minDistance = 7; controls.maxDistance = 30; controls.maxPolarAngle = 1.42;
  controls.autoRotate = !REDUCED; controls.autoRotateSpeed = 0.35;
  controls.addEventListener("start", () => { controls.autoRotate = false; });
  controls.update();
  // Tiny frame timer (THREE.Clock is deprecated).
  clock = { last: performance.now(), elapsedTime: 0,
    getDelta() { const n = performance.now(), d = (n - this.last) / 1000; this.last = n; this.elapsedTime += d; return d; } };
  let down = null;
  renderer.domElement.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; });
  renderer.domElement.addEventListener("pointerup", (e) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 6) return;
    const id = pickAt(e); if (id && heroesById[id]) onPick(heroesById[id]);
  });
  renderer.domElement.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse") return;
    const id = pickAt(e), h = id && heroesById[id];
    renderer.domElement.style.cursor = h ? "pointer" : "grab";
    tip.hidden = !h;
    if (h) { tip.textContent = `${h.name}: ${h.thought || h.mood}`; tip.style.left = (e.offsetX + 14) + "px"; tip.style.top = (e.offsetY + 10) + "px"; }
  });
  new ResizeObserver(resize).observe(box);
  new IntersectionObserver((es) => { visible = es[0].isIntersecting; kick(); }).observe(box);
  document.addEventListener("visibilitychange", kick);
  resize();
  return true;
}
function resetView() { camera.position.set(0, 9.5, 16.5); controls.target.set(0, 1.6, -0.5); controls.autoRotate = !REDUCED; dirty = true; }

window.HQ3D = { mount, update, setBars, resetView, supported };
window.dispatchEvent(new Event("hq3d-ready"));
