/* The Core: the team's shared decision drawn as a living particle vortex, built with three.js.
   Everything on screen is driven by the desk snapshot:
   - the vortex in the middle is Commander Aegis's decision forming; it tints green when the team
     leans buy, red when it leans sell, and spins faster in a jumpy market;
   - every other hero is a glowing node on the orbit; analysts fire streams of light into the core
     when they make a call (green buy, red sell), brighter and faster with conviction;
   - messages from the team pop up as cards next to whoever said them;
   - a win bursts gold out of the core, a loss sends a red ripple round the orbit;
   - teal sparks circle heroes whose Gemini research brain has reported.
   Drag to orbit, scroll or pinch to zoom, tap a hero to open their profile.
   Falls back to the 2D HQ when WebGL is missing; honours prefers-reduced-motion. */

import * as T from "./vendor/three.js";

const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const SMALL = matchMedia("(max-width: 700px)").matches;
const UP = 0x2fd15a, DOWN = 0xf05a5b, IDLE = 0x41557a, GOLD = 0xf2b33d, BRAIN = 0x19d3b0, BLUE = 0x4d8dff;
const N = REDUCED ? 2000 : SMALL ? 3500 : 7000;  // particles in the vortex
const H = 4.6;                                     // half height of the column
const ORBIT = SMALL ? { rx: 5.6, rz: 4.0, y: -1.9 } : { rx: 7.4, rz: 4.4, y: -1.9 };
const RING = ["forge", "mirror", "skybreaker", "blur", "pulse", "vane", "bulwark", "lantern", "arbiter", "longshot"];
const ANALYSTS = ["forge", "mirror", "skybreaker", "blur", "pulse"];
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
let running = false, visible = true;
let team = null, heroesById = {}, nodes = {}, streams = {}, pulses = [], orbs = [], bursts = [], ripples = [];
let vortex, filaments, sparks, seen = new Set(), first = true, cardQ = [], cardBusy = false;
const tint = new T.Color(BLUE), tintGoal = new T.Color(BLUE);
let spin = 1, spinGoal = 1, glowGoal = 0.8;
const ray = new T.Raycaster(), ndc = new T.Vector2(), tmp = new T.Vector3();
const CORE_IN = new T.Vector3(0, 0.2, 0);

function supported() {
  try { const c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); }
  catch { return false; }
}

// ---------- canvas textures ----------
function tex(c) { const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; return t; }
function canvas(w, h = w) { const c = document.createElement("canvas"); c.width = w; c.height = h; return c; }
function glowTexture() {
  const c = canvas(128), g = c.getContext("2d"), r = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  r.addColorStop(0, "rgba(255,255,255,1)"); r.addColorStop(0.25, "rgba(255,255,255,.45)"); r.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = r; g.fillRect(0, 0, 128, 128); return tex(c);
}
function emblemTexture(emblem, color) {
  const c = canvas(128), g = c.getContext("2d");
  g.fillStyle = "rgba(6,10,20,.92)"; g.beginPath(); g.arc(64, 64, 46, 0, 6.283); g.fill();
  g.lineWidth = 3; g.strokeStyle = color; g.beginPath(); g.arc(64, 64, 46, 0, 6.283); g.stroke();
  g.translate(64 - 30, 64 - 30); g.scale(2.5, 2.5);
  g.lineWidth = 1.7; g.lineJoin = g.lineCap = "round"; g.strokeStyle = "#ffffff";
  g.stroke(new Path2D(EMBLEMS[emblem] || EMBLEMS.core));
  return tex(c);
}
function ringTexture(color) {  // broken HUD ring that spins round each hero
  const c = canvas(256), g = c.getContext("2d");
  g.strokeStyle = color; g.lineCap = "round";
  g.lineWidth = 5; for (const [a, b] of [[0.1, 1.5], [1.9, 2.9], [3.3, 4.9], [5.3, 6.0]]) { g.beginPath(); g.arc(128, 128, 116, a, b); g.stroke(); }
  g.globalAlpha = 0.45; g.lineWidth = 2; g.beginPath(); g.arc(128, 128, 100, 0, 6.283); g.stroke();
  return tex(c);
}
function labelSprite(w = 512, h = 128) {
  const sp = new T.Sprite(new T.SpriteMaterial({ transparent: true, depthWrite: false }));
  sp.userData.canvas = canvas(w, h); return sp;
}
function drawLabel(sp, text, sub, color) {
  const c = sp.userData.canvas, g = c.getContext("2d"), w = c.width;
  g.clearRect(0, 0, w, c.height);
  g.textAlign = "center"; g.textBaseline = "middle";
  g.shadowColor = "rgba(0,0,0,.9)"; g.shadowBlur = 8;
  g.fillStyle = "#ffffff"; g.font = "700 40px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
  g.fillText(text.toUpperCase(), w / 2, 40);
  if (sub) { g.fillStyle = color || "#9fb3d1"; g.font = "28px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"; g.fillText(sub.toUpperCase(), w / 2, 90); }
  if (sp.material.map) sp.material.map.dispose();
  sp.material.map = tex(c); sp.material.needsUpdate = true;
}

// ---------- the vortex ----------
const VERT = `
  attribute float a; attribute float h; attribute float r; attribute float s; attribute float seed;
  uniform float uTime; uniform float uSpin; uniform float uSize;
  varying float vSeed; varying float vFade;
  void main() {
    float y = h + sin(uTime * 0.35 + seed * 6.2831) * 0.12;
    float t = y / ${H.toFixed(1)};
    float waist = 0.32 + 0.68 * pow(abs(cos(t * 1.25)), 1.6);       // narrow ends, fuller middle
    float twist = t * 2.4;                                          // strands lean as they rise
    float th = a + uTime * uSpin * s / (0.35 + r) + twist;
    float rr = r * waist * (1.0 + 0.08 * sin(uTime * 1.7 + seed * 40.0));
    vec3 p = vec3(cos(th) * rr, y, sin(th) * rr * 0.82);
    vec4 mv = modelViewMatrix * vec4(p, 1.0);
    gl_Position = projectionMatrix * mv;
    gl_PointSize = max(1.0, uSize * (0.5 + seed) * (24.0 / -mv.z));
    vSeed = seed; vFade = 1.0 - smoothstep(0.75, 1.0, abs(t));
  }`;
const FRAG = `
  uniform vec3 uTint; uniform float uGlow; varying float vSeed; varying float vFade;
  void main() {
    float d = length(gl_PointCoord - 0.5);
    float a = smoothstep(0.5, 0.0, d); a *= a;
    vec3 col = mix(uTint, vec3(1.0), 0.25 + 0.6 * vSeed * vSeed);
    gl_FragColor = vec4(col, a * vFade * uGlow * (0.22 + 0.6 * vSeed));
  }`;

function makeVortex() {
  const g = new T.BufferGeometry();
  const pos = new Float32Array(N * 3), A = new Float32Array(N), Hh = new Float32Array(N), R = new Float32Array(N),
    S = new Float32Array(N), seed = new Float32Array(N);
  const strands = 22;
  for (let i = 0; i < N; i++) {
    const k = i % strands, jitter = (Math.random() - 0.5) * 0.35;
    A[i] = (k / strands) * 6.2831 + jitter;                     // particles gather in strands
    Hh[i] = (Math.random() * 2 - 1) * H;
    R[i] = 0.25 + Math.pow(Math.random(), 1.8) * 2.1;
    S[i] = 0.25 + Math.random() * 0.6;
    seed[i] = Math.random();
  }
  g.setAttribute("position", new T.BufferAttribute(pos, 3));
  for (const [n, arr] of [["a", A], ["h", Hh], ["r", R], ["s", S], ["seed", seed]]) g.setAttribute(n, new T.BufferAttribute(arr, 1));
  const m = new T.ShaderMaterial({
    vertexShader: VERT, fragmentShader: FRAG, transparent: true, depthWrite: false, blending: T.AdditiveBlending,
    uniforms: { uTime: { value: 0 }, uSpin: { value: 1 }, uSize: { value: SMALL ? 3.4 : 3.0 },
      uTint: { value: tint }, uGlow: { value: 0.8 } },
  });
  const p = new T.Points(g, m);
  p.frustumCulled = false;  // positions are computed in the shader
  return p;
}
function makeFilaments() {  // white threads twisting through the column
  const grp = new T.Group();
  for (let i = 0; i < 26; i++) {
    const pts = [], ph = Math.random() * 6.283, rad = 0.3 + Math.random() * 1.5, turns = 0.6 + Math.random() * 1.4;
    for (let j = 0; j <= 80; j++) {
      const t = j / 80, y = (t * 2 - 1) * H * 0.95, w = 0.35 + 0.65 * Math.abs(Math.cos((y / H) * 1.25));
      pts.push(new T.Vector3(Math.cos(ph + t * turns * 6.283) * rad * w, y, Math.sin(ph + t * turns * 6.283) * rad * w * 0.82));
    }
    const line = new T.Line(new T.BufferGeometry().setFromPoints(pts),
      new T.LineBasicMaterial({ color: 0xcfe0ff, transparent: true, opacity: 0.06 + Math.random() * 0.12, blending: T.AdditiveBlending, depthWrite: false }));
    line.userData.speed = 0.08 + Math.random() * 0.2;
    grp.add(line);
  }
  return grp;
}
function makeSparks() {  // bright nodes inside the core that pulse
  const grp = new T.Group(), glow = glowTexture();
  for (let i = 0; i < 34; i++) {
    const sp = new T.Sprite(new T.SpriteMaterial({ map: glow, color: 0x9cc4ff, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
    const y = (Math.random() * 2 - 1) * H * 0.7, rr = Math.random() * 1.2;
    sp.userData = { y, rr, ph: Math.random() * 6.283, sp: 0.2 + Math.random() * 0.5, size: 0.25 + Math.random() * 0.45 };
    grp.add(sp);
  }
  return grp;
}

// ---------- scene ----------
function build() {
  scene = new T.Scene();
  scene.background = new T.Color(0x02040b);
  scene.fog = new T.Fog(0x02040b, 18, 52);
  const glow = glowTexture();

  vortex = makeVortex(); scene.add(vortex);
  filaments = makeFilaments(); scene.add(filaments);
  sparks = makeSparks(); scene.add(sparks);

  // a pool of light under the core
  const pool = new T.Mesh(new T.CircleGeometry(5.5, 64), new T.MeshBasicMaterial({ map: glow, color: 0x2250c8, transparent: true,
    opacity: 0.55, depthWrite: false, blending: T.AdditiveBlending }));
  pool.rotation.x = -Math.PI / 2; pool.position.y = ORBIT.y - 0.02; scene.add(pool);
  scene.userData.pool = pool;

  // the orbit the heroes sit on, plus a fainter outer ring
  for (const [k, op] of [[1, 0.5], [1.28, 0.14], [0.55, 0.1]]) {
    const pts = [];
    for (let j = 0; j <= 160; j++) { const th = (j / 160) * 6.2832; pts.push(new T.Vector3(Math.cos(th) * ORBIT.rx * k, ORBIT.y, Math.sin(th) * ORBIT.rz * k)); }
    scene.add(new T.Line(new T.BufferGeometry().setFromPoints(pts),
      new T.LineBasicMaterial({ color: 0x3b6fff, transparent: true, opacity: op, blending: T.AdditiveBlending, depthWrite: false })));
  }

  // star dust far away
  const n = 900, sp = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) {
    const r = 18 + Math.random() * 30, th = Math.random() * 6.283, ph = Math.acos(Math.random() * 2 - 1);
    sp.set([r * Math.sin(ph) * Math.cos(th), r * Math.cos(ph) * 0.6, r * Math.sin(ph) * Math.sin(th)], i * 3);
  }
  const dust = new T.Points(new T.BufferGeometry().setAttribute("position", new T.BufferAttribute(sp, 3)),
    new T.PointsMaterial({ color: 0x6f8fd6, size: 0.06, transparent: true, opacity: 0.6, depthWrite: false }));
  scene.add(dust); scene.userData.dust = dust;

}

function orbitPos(i, n) {
  const th = Math.PI / 2 + ((i + 0.5) / n) * 6.2832;  // keep the front of the orbit clear
  return new T.Vector3(Math.cos(th) * ORBIT.rx, ORBIT.y + 0.55, Math.sin(th) * ORBIT.rz);
}
function makeNode(h, i, n) {
  const g = new T.Group(), color = h.color || "#4d8dff";
  g.position.copy(orbitPos(i, n));
  const halo = new T.Sprite(new T.SpriteMaterial({ map: glowTexture(), color, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
  halo.scale.setScalar(2.4);
  const ring = new T.Sprite(new T.SpriteMaterial({ map: ringTexture(color), transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
  ring.scale.setScalar(1.75);
  const icon = new T.Sprite(new T.SpriteMaterial({ map: emblemTexture(h.emblem, color), transparent: true, depthWrite: false }));
  icon.scale.setScalar(1.15); icon.userData.id = h.id;
  const label = labelSprite(); label.position.y = -1.25; label.scale.set(2.8, 0.7, 1);
  drawLabel(label, h.name.replace(/^(Commander|The) /, ""), h.mood || "", color);
  // a short light post down to the orbit line
  const post = new T.Line(new T.BufferGeometry().setFromPoints([new T.Vector3(0, -0.55, 0), new T.Vector3(0, -0.05, 0)]),
    new T.LineBasicMaterial({ color, transparent: true, opacity: 0.5 }));
  g.add(halo, ring, icon, label, post);
  g.userData = { halo, ring, icon, label, color, energy: 0.2, mood: h.mood, spin: (i % 2 ? 1 : -1) * (0.3 + Math.random() * 0.3) };
  scene.add(g);
  return g;
}
function makeStream(id) {  // a curved path from a hero into the core
  const from = nodes[id].position.clone();
  const mid = from.clone().multiplyScalar(0.45); mid.y = 1.6;
  const curve = new T.QuadraticBezierCurve3(from, mid, CORE_IN);
  const line = new T.Line(new T.BufferGeometry().setFromPoints(curve.getPoints(48)),
    new T.LineBasicMaterial({ color: IDLE, transparent: true, opacity: 0.12, blending: T.AdditiveBlending, depthWrite: false }));
  scene.add(line);
  return { curve, line, color: IDLE, rate: 0.15, acc: Math.random() };
}
function spawnPulse(s, color, speed = 0.45) {
  const sp = new T.Sprite(new T.SpriteMaterial({ map: glowTexture(), color, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
  sp.scale.setScalar(0.42); scene.add(sp);
  pulses.push({ sp, s, t: 0, speed });
}

// ---------- data ----------
function setBars() {}  // kept for the 2D/3D switch: the header shows the symbol and its price

function update(st) {
  team = st.team;
  if (!team || !scene) return;
  heroesById = Object.fromEntries(team.heroes.map((h) => [h.id, h]));
  const ring = RING.filter((id) => heroesById[id]);
  ring.forEach((id, i) => { if (!nodes[id]) nodes[id] = makeNode(heroesById[id], i, ring.length); });
  for (const id of [...ANALYSTS, "vane"]) if (nodes[id] && !streams[id]) streams[id] = makeStream(id);

  for (const h of team.heroes) {
    const nd = nodes[h.id];
    if (nd) {
      nd.userData.energy = h.energy || 0.2;
      if (nd.userData.mood !== h.mood) { nd.userData.mood = h.mood; drawLabel(nd.userData.label, h.name.replace(/^(Commander|The) /, ""), h.mood || "", nd.userData.color); }
      const has = nd.userData.orb;
      if (h.brain && h.brain.linked && !has) {
        const orb = new T.Sprite(new T.SpriteMaterial({ map: glowTexture(), color: BRAIN, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
        orb.scale.setScalar(0.35); scene.add(orb); nd.userData.orb = orb; orbs.push({ orb, nd, p: Math.random() * 6.28 });
      } else if (has) has.visible = !!(h.brain && h.brain.linked);
    }
    const s = streams[h.id];
    if (s) {
      const col = h.id === "vane" ? 0x9a7cff : h.direction > 0 ? UP : h.direction < 0 ? DOWN : IDLE;
      s.color = col; s.line.material.color.setHex(col);
      s.line.material.opacity = h.direction ? 0.2 + 0.45 * (h.energy || 0) : 0.1;
      s.rate = h.direction ? 0.5 + 2.6 * (h.energy || 0) * Math.min(2, h.power || 1) : 0.12;
    }
  }
  const sc = team.scene;
  if (sc) {
    const lean = Math.max(-1, Math.min(1, sc.consensus * 2.2));
    tintGoal.setHex(BLUE).lerp(new T.Color(lean >= 0 ? UP : DOWN), Math.abs(lean) * 0.75);
    spinGoal = sc.regime === "volatile" ? 2.1 : sc.regime === "trending" ? 1.35 : sc.regime === "ranging" ? 0.75 : 1;
    glowGoal = 0.55 + 0.6 * (sc.agreement || 0);
  }
  const fresh = [];
  for (const c of st.comms || []) { const k = c.time + c.text; if (!seen.has(k)) { seen.add(k); fresh.push(c); } }
  if (!first) for (const c of fresh.slice(0, 3).reverse()) react(c);
  else if (st.comms && st.comms[0]) card(st.comms[0]);
  first = false;
  box.setAttribute("aria-label", describe());
  kick();
}
function describe() {
  const sc = team && team.scene;
  if (!sc) return "The decision core: waiting for the first market data";
  const bulls = team.heroes.filter((h) => h.direction > 0).map((h) => h.name);
  const bears = team.heroes.filter((h) => h.direction < 0).map((h) => h.name);
  return `The decision core, watching ${sc.symbol} in a ${sc.regime} market. Leaning buy: ${bulls.join(", ") || "none"}. Leaning sell: ${bears.join(", ") || "none"}.`;
}
function react(c) {
  card(c);
  if (REDUCED) return;
  if (c.kind === "win") burst();
  else if (c.kind === "loss") ripple(DOWN);
  else if (c.kind === "alert") ripple(0xf2a600);
  else for (const s of Object.values(streams)) for (let i = 0; i < 3; i++) setTimeout(() => spawnPulse(s, 0xffffff, 0.9), i * 110);
}
function burst() {
  const n = 220, pos = new Float32Array(n * 3), col = new Float32Array(n * 3), vel = [];
  const cols = [UP, GOLD, 0x9cc4ff, 0xffffff].map((c) => new T.Color(c));
  for (let i = 0; i < n; i++) {
    pos.set([0, (Math.random() * 2 - 1) * H * 0.6, 0], i * 3);
    const th = Math.random() * 6.283, sp = 2 + Math.random() * 5;
    vel.push([Math.cos(th) * sp, (Math.random() - 0.3) * 3, Math.sin(th) * sp]);
    const c = cols[i % cols.length]; col.set([c.r, c.g, c.b], i * 3);
  }
  const g = new T.BufferGeometry();
  g.setAttribute("position", new T.BufferAttribute(pos, 3)); g.setAttribute("color", new T.BufferAttribute(col, 3));
  const p = new T.Points(g, new T.PointsMaterial({ size: 0.16, vertexColors: true, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
  scene.add(p); bursts.push({ p, vel, life: 2.2 });
}
function ripple(color) {
  const m = new T.Mesh(new T.RingGeometry(0.96, 1, 96), new T.MeshBasicMaterial({ color, transparent: true, opacity: 0.9,
    side: T.DoubleSide, depthWrite: false, blending: T.AdditiveBlending }));
  m.rotation.x = -Math.PI / 2; m.position.y = ORBIT.y + 0.01; m.scale.set(1, ORBIT.rz / ORBIT.rx, 1);
  scene.add(m); ripples.push({ m, t: 0 });
}

// ---------- message cards (DOM, pinned to the hero who spoke) ----------
function card(c) { cardQ.push(c); if (cardQ.length > 4) cardQ.shift(); if (!cardBusy) nextCard(); }
function nextCard() {
  const c = cardQ.shift(); if (!c) { cardBusy = false; return; }
  cardBusy = true;
  const h = heroesById[c.hero], idx = RING.indexOf(c.hero);
  const el = document.createElement("div");
  el.className = "vx-card " + (c.kind || "info");
  const time = (c.time || "").slice(11, 19);
  el.innerHTML = `<div class="vx-k"><i></i>${String(idx + 1).padStart(2, "0")} · ${(h ? h.name : c.hero).replace(/^(Commander|The) /, "").toUpperCase()}<span>${time}</span></div><div class="vx-t"></div>`;
  el.dataset.hero = c.hero;
  overlay.appendChild(el);
  const t = el.querySelector(".vx-t"), text = c.text;
  if (REDUCED) t.textContent = text;
  else { let i = 0; const tick = () => { i += 2; t.textContent = text.slice(0, i); if (i < text.length) setTimeout(tick, 18); else t.classList.add("done"); }; tick(); }
  placeCards();
  setTimeout(() => { el.classList.add("out"); setTimeout(() => { el.remove(); nextCard(); }, 450); }, 4200);
}
function placeCards() {
  if (!overlay) return;
  const w = box.clientWidth, h = box.clientHeight;
  for (const el of overlay.querySelectorAll(".vx-card")) {
    const nd = nodes[el.dataset.hero];
    tmp.copy(nd ? nd.position : CORE_IN); tmp.y += 1.0; tmp.project(camera);
    let x = (tmp.x * 0.5 + 0.5) * w + 18, y = (-tmp.y * 0.5 + 0.5) * h - 60;
    x = Math.max(8, Math.min(w - el.offsetWidth - 8, x)); y = Math.max(8, Math.min(h - el.offsetHeight - 8, y));
    el.style.transform = `translate(${x}px, ${y}px)`;
  }
}

// ---------- loop ----------
function kick() { if (!running && renderer) { running = true; clock.last = performance.now(); requestAnimationFrame(loop); } }
function loop() {
  const go = visible && !document.hidden;
  if (!go) { running = false; return; }
  const dt = Math.min(0.05, clock.getDelta());
  animate(dt, clock.elapsedTime);
  controls.update();
  renderer.render(scene, camera);
  placeCards();
  if (REDUCED && !pulses.length && !bursts.length && !ripples.length) { running = false; return; }
  requestAnimationFrame(loop);
}
function animate(dt, t) {
  const u = vortex.material.uniforms;
  spin += (spinGoal - spin) * Math.min(1, dt * 0.8);
  tint.lerp(tintGoal, Math.min(1, dt * 1.5));
  u.uTime.value = REDUCED ? 3 : t; u.uSpin.value = spin; u.uTint.value = tint;
  u.uGlow.value += (glowGoal - u.uGlow.value) * Math.min(1, dt);
  if (!REDUCED) {
    filaments.rotation.y += dt * 0.12 * spin;
    filaments.children.forEach((l, i) => { l.rotation.y += dt * l.userData.speed * spin * (i % 2 ? 1 : -0.6); });
    scene.userData.dust.rotation.y += dt * 0.01;
  }
  for (const s of sparks.children) {
    const d = s.userData, a = d.ph + t * d.sp * spin;
    s.position.set(Math.cos(a) * d.rr, d.y + Math.sin(t * 0.7 + d.ph) * 0.2, Math.sin(a) * d.rr * 0.82);
    const f = 0.6 + 0.4 * Math.sin(t * 3 + d.ph * 5);
    s.scale.setScalar(d.size * (0.7 + f * 0.6)); s.material.color.copy(tint).lerp(new T.Color(0xffffff), 0.55);
  }
  for (const nd of Object.values(nodes)) {
    const d = nd.userData, e = d.energy;
    d.ring.material.rotation += dt * d.spin * (0.4 + e * 1.6);
    d.halo.material.opacity = 0.35 + 0.55 * e * (0.8 + 0.2 * Math.sin(t * 2.4 + nd.position.x));
    d.halo.scale.setScalar(2.1 + e * 0.9);
  }
  for (const s of Object.values(streams)) {
    s.acc += dt * s.rate;
    while (s.acc >= 1) { s.acc -= 1; spawnPulse(s, s.color); }
  }
  for (let i = pulses.length - 1; i >= 0; i--) {
    const p = pulses[i]; p.t += dt * p.speed;
    if (p.t >= 1) { scene.remove(p.sp); p.sp.material.dispose(); pulses.splice(i, 1); continue; }
    p.s.curve.getPoint(p.t, p.sp.position);
    p.sp.material.opacity = Math.sin(p.t * Math.PI);
  }
  for (const o of orbs) {
    o.p += dt * 2;
    o.orb.position.set(o.nd.position.x + Math.cos(o.p) * 0.95, o.nd.position.y + 0.3 + Math.sin(o.p * 2) * 0.15, o.nd.position.z + Math.sin(o.p) * 0.95);
  }
  for (let i = bursts.length - 1; i >= 0; i--) {
    const b = bursts[i]; b.life -= dt;
    const a = b.p.geometry.attributes.position;
    for (let k = 0; k < b.vel.length; k++) {
      const v = b.vel[k]; v[1] -= dt * 1.2;
      a.array[k * 3] += v[0] * dt; a.array[k * 3 + 1] += v[1] * dt; a.array[k * 3 + 2] += v[2] * dt;
    }
    a.needsUpdate = true; b.p.material.opacity = Math.max(0, b.life / 2.2);
    if (b.life <= 0) { scene.remove(b.p); b.p.geometry.dispose(); b.p.material.dispose(); bursts.splice(i, 1); }
  }
  for (let i = ripples.length - 1; i >= 0; i--) {
    const r = ripples[i]; r.t += dt * 0.6;
    const k = 0.4 + r.t * ORBIT.rx * 1.1;
    r.m.scale.set(k, k, 1); r.m.material.opacity = Math.max(0, 0.9 - r.t);
    if (r.t >= 0.9) { scene.remove(r.m); r.m.geometry.dispose(); r.m.material.dispose(); ripples.splice(i, 1); }
  }
  scene.userData.pool.material.opacity = 0.35 + 0.35 * u.uGlow.value;
  scene.userData.pool.material.color.copy(tint).multiplyScalar(0.55);
}

function resize() {
  const w = box.clientWidth || 300, h = box.clientHeight || 300;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.position.setLength(fitDistance());
  camera.updateProjectionMatrix();
  kick();
}
function pickAt(ev) {
  const r = renderer.domElement.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  const hit = ray.intersectObjects(Object.values(nodes).map((n) => n.userData.icon), false)[0];
  return hit ? hit.object.userData.id : null;
}
function mount(container, pick) {
  if (!supported()) return false;
  box = container; onPick = pick;
  try { renderer = new T.WebGLRenderer({ antialias: true, powerPreference: "high-performance" }); } catch { return false; }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
  renderer.domElement.className = "hq3d-canvas";
  overlay = document.createElement("div"); overlay.className = "hq-overlay vx-overlay";
  tip = document.createElement("div"); tip.className = "hq3d-tip"; tip.hidden = true;
  box.replaceChildren(renderer.domElement, overlay, tip);
  box.setAttribute("role", "img");
  clock = { last: performance.now(), elapsedTime: 0,
    getDelta() { const n = performance.now(), d = (n - this.last) / 1000; this.last = n; this.elapsedTime += d; return d; } };
  camera = new T.PerspectiveCamera(42, 1, 0.1, 200);
  build();
  controls = new T.OrbitControls(camera, renderer.domElement);
  resetView();
  controls.enableDamping = true; controls.dampingFactor = 0.08; controls.enablePan = false;
  controls.minDistance = 9; controls.maxDistance = 42; controls.maxPolarAngle = 1.55; controls.minPolarAngle = 0.35;
  controls.autoRotateSpeed = 0.28;
  controls.addEventListener("start", () => { controls.autoRotate = false; });
  let down = null;
  renderer.domElement.addEventListener("pointerdown", (e) => { down = [e.clientX, e.clientY]; kick(); });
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
  controls.addEventListener("change", kick);
  new ResizeObserver(resize).observe(box);
  new IntersectionObserver((es) => { visible = es[0].isIntersecting; kick(); }).observe(box);
  document.addEventListener("visibilitychange", kick);
  resize();
  return true;
}
// Far enough back that the whole orbit (and its labels) and the full column fit the view.
function fitDistance() {
  const t = Math.tan((camera.fov * Math.PI) / 360), aspect = camera.aspect || 1;
  return Math.max((H + 0.2) / t, (ORBIT.rx + (SMALL ? 0.7 : 1.3)) / (t * aspect));
}
function resetView() {
  const d = fitDistance();
  camera.position.set(0, d * 0.3, d); controls.target.set(0, 0.6, 0); controls.autoRotate = !REDUCED; kick();
}

window.HQ3D = { mount, update, setBars, resetView, supported };
