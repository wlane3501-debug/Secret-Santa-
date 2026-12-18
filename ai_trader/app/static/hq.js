"use strict";
/* The living HQ: an animated scene of the hero team at work.
   Driven entirely by the desk snapshot; nothing here invents data.
   Respects prefers-reduced-motion and pauses when off-screen or hidden. */

(function () {
  const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Hero colours stepped for the dark stage (same hues as the reference palette).
  const DARK = { "#257de0": "#338ced", "#f47230": "#e76624", "#00b894": "#00a888", "#f2a600": "#d28e05",
    "#ee7fac": "#e24d8b", "#008a17": "#0aac23", "#6a4ce2": "#9887ef", "#ec4647": "#eb6263" };
  const UP = "#0aac23", DOWN = "#eb6263", NEUTRAL = "#8a8f98", BRAIN = "#00a888";
  const STAGE = "#0d1117";

  // 24x24 stroke emblems, shared with the HTML avatars.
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
    vault: "M5 5h14v14H5Z M12 9a3 3 0 1 1 0 6a3 3 0 1 1 0-6Z",
  };
  const SHORT = { forge: "Forge", mirror: "Mirror", skybreaker: "Sky", blur: "Blur", pulse: "Pulse", vane: "Vane",
    aegis: "Aegis", bulwark: "Bulwark", lantern: "Lantern", arbiter: "Arbiter", longshot: "Longshot" };
  // Layout in unit coordinates: analysts on top, the chain of command flowing down to the vault.
  const POS = { forge: [0.09, 0.17], mirror: [0.255, 0.17], skybreaker: [0.42, 0.17], blur: [0.58, 0.17],
    pulse: [0.745, 0.17], vane: [0.91, 0.17], aegis: [0.5, 0.42], bulwark: [0.34, 0.64], lantern: [0.7, 0.64],
    arbiter: [0.14, 0.86], longshot: [0.5, 0.86], vault: [0.84, 0.86] };
  const ANALYSTS = ["forge", "mirror", "skybreaker", "blur", "pulse"];

  let canvas, ctx, box, overlay, W = 0, H = 0, dpr = 1, running = false, visible = true;
  let team = null, snap = null, heroesById = {}, onPick = () => {};
  let particles = [], ambient = [], flashes = [], seenComms = new Set(), firstLoad = true;
  let vaultGlow = { color: UP, a: 0 }, lightning = 0, lastIdle = 0, idleIdx = 0;
  const paths = {};

  const color = (h) => DARK[h.color] || h.color;
  const R = () => Math.max(15, Math.min(26, W / 22));
  const xy = (id) => [POS[id][0] * W, POS[id][1] * H];

  function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }

  // ---------- setup ----------
  function mount(container, pick) {
    box = container; onPick = pick;
    canvas = el("canvas", "hq-canvas");
    canvas.setAttribute("role", "img");
    overlay = el("div", "hq-overlay");
    box.replaceChildren(canvas, overlay);
    ctx = canvas.getContext("2d");
    for (const [k, d] of Object.entries(EMBLEMS)) paths[k] = new Path2D(d);
    new ResizeObserver(resize).observe(box);
    new IntersectionObserver((es) => { visible = es[0].isIntersecting; kick(); }).observe(box);
    document.addEventListener("visibilitychange", kick);
    canvas.addEventListener("click", (e) => {
      const r = canvas.getBoundingClientRect();
      const x = e.clientX - r.left, y = e.clientY - r.top;
      let best = null, bd = 1e9;
      for (const id of Object.keys(POS)) {
        if (id === "vault") continue;
        const [hx, hy] = xy(id), d = Math.hypot(x - hx, y - hy);
        if (d < bd) { bd = d; best = id; }
      }
      if (best && bd < R() * 1.9 && heroesById[best]) onPick(heroesById[best]);
    });
    resize();
  }

  function resize() {
    if (!box) return;
    dpr = Math.min(2, window.devicePixelRatio || 1);
    W = box.clientWidth; H = box.clientHeight;
    canvas.width = W * dpr; canvas.height = H * dpr;
    canvas.style.width = W + "px"; canvas.style.height = H + "px";
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const n = REDUCED ? 0 : Math.round(Math.min(90, W * H / 5000));
    ambient = Array.from({ length: n }, () => ({ x: Math.random() * W, y: Math.random() * H, s: 0.5 + Math.random() * 1.5, p: Math.random() * 6.28 }));
    draw(performance.now());
  }

  function kick() {
    const want = !REDUCED && visible && document.visibilityState === "visible" && team;
    if (want && !running) { running = true; requestAnimationFrame(loop); }
    if (!want) { running = false; draw(performance.now()); }
  }

  // ---------- data in ----------
  function update(state) {
    snap = state; team = state.team;
    heroesById = Object.fromEntries(team.heroes.map((h) => [h.id, h]));
    canvas.setAttribute("aria-label", describe());
    // React to new radio chatter with bubbles and effects.
    const fresh = [];
    for (const c of state.comms) {
      const key = c.time + c.text;
      if (!seenComms.has(key)) { seenComms.add(key); fresh.push(c); }
    }
    if (!firstLoad) for (const c of fresh.slice(0, 3).reverse()) react(c);
    firstLoad = false;
    kick();
    if (!running) draw(performance.now());
  }

  function describe() {
    const sc = team.scene;
    if (!sc) return "Hero HQ: waiting for the first market data";
    const bulls = team.heroes.filter((h) => h.direction > 0).map((h) => h.name);
    const bears = team.heroes.filter((h) => h.direction < 0).map((h) => h.name);
    return `Hero HQ watching ${sc.symbol} in ${sc.regime} weather. Bullish: ${bulls.join(", ") || "none"}. Bearish: ${bears.join(", ") || "none"}.`;
  }

  function react(c) {
    bubble(c.hero, c.text, c.kind);
    if (REDUCED) return;
    if (c.kind === "win") {
      vaultGlow = { color: UP, a: 1 };
      const [vx, vy] = xy("vault");
      for (let i = 0; i < 36; i++) {
        const a = Math.random() * 6.28, sp = 1 + Math.random() * 3;
        particles.push({ kind: "confetti", x: vx, y: vy, vx: Math.cos(a) * sp, vy: Math.sin(a) * sp - 2, life: 1,
          c: [UP, "#f2a600", "#338ced", "#e24d8b"][i % 4] });
      }
    } else if (c.kind === "loss") {
      vaultGlow = { color: DOWN, a: 1 };
      flashes.push({ id: "bulwark", r: 0, c: DOWN });
    } else if (c.kind === "alert") {
      flashes.push({ id: c.hero in POS ? c.hero : "bulwark", r: 0, c: "#f2a600" });
    } else {
      for (const [a, b] of [["aegis", "bulwark"], ["bulwark", "longshot"], ["longshot", "vault"]])
        for (let i = 0; i < 6; i++) particles.push({ kind: "burst", from: a, to: b, t: -i * 0.08, c: "#ffffff", sp: 0.025 });
    }
  }

  // Heroes take turns talking: one bubble at a time, short queue.
  let queue = [], talking = false;
  function bubble(heroId, text, kind) {
    if (kind === "idle" && (talking || queue.length)) return;
    queue.push([heroId, text, kind]);
    queue = queue.slice(-4);
    if (!talking) nextBubble();
  }
  function nextBubble() {
    const item = queue.shift();
    if (!item) { talking = false; return; }
    talking = true;
    showBubble(...item);
    setTimeout(nextBubble, 3600);
  }
  function showBubble(heroId, text, kind) {
    const id = heroId in POS ? heroId : "aegis";
    const [x, y] = xy(id);
    const h = heroesById[heroId];
    const b = el("div", "hq-bubble " + (kind || ""));
    b.append(el("b", "", h ? h.name : heroId), el("span", "", text));
    overlay.append(b);
    const bw = Math.min(W * 0.62, 240);
    b.style.width = bw + "px";
    b.style.left = Math.max(6, Math.min(W - bw - 6, x - bw / 2)) + "px";
    const below = y < H * 0.3;
    b.style.top = (below ? y + R() + 16 : y - R() - 10) + "px";
    b.classList.add(below ? "below" : "above");
    setTimeout(() => b.classList.add("gone"), 3100);
    setTimeout(() => b.remove(), 3600);
  }

  // ---------- drawing ----------
  function loop(now) {
    if (!running) return;
    step(now);
    draw(now);
    requestAnimationFrame(loop);
  }

  function step(now) {
    const sc = team && team.scene, regime = sc ? sc.regime : "mixed", bias = sc ? Math.sign(sc.consensus) : 0;
    const speed = { trending: 0.9, ranging: 0.25, volatile: 1.6, mixed: 0.5 }[regime];
    for (const p of ambient) {
      if (regime === "trending") { p.x += speed * p.s; p.y -= bias * 0.35 * p.s; }
      else if (regime === "volatile") { p.x += (Math.random() - 0.5) * 3 * p.s; p.y += (Math.random() - 0.5) * 3 * p.s; }
      else { p.p += 0.01 * p.s; p.x += Math.cos(p.p) * speed; p.y += Math.sin(p.p) * speed * 0.5; }
      if (p.x > W) p.x -= W; if (p.x < 0) p.x += W; if (p.y > H) p.y -= H; if (p.y < 0) p.y += H;
    }
    if (regime === "volatile" && Math.random() < 0.004) lightning = 1;
    lightning *= 0.9;
    vaultGlow.a *= 0.985;
    // Signal beams: analysts -> commander, rate ∝ energy × learned power.
    if (team) {
      for (const id of ANALYSTS) {
        const h = heroesById[id];
        if (!h) continue;
        const rate = h.direction ? 0.03 + 0.25 * h.energy * Math.min(2, h.power || 1) : 0.015;
        if (Math.random() < rate) particles.push({ kind: "beam", from: id, to: "aegis", t: 0, c: h.direction > 0 ? UP : h.direction < 0 ? DOWN : NEUTRAL, sp: 0.008 + 0.012 * h.energy });
      }
      const ae = heroesById.aegis;
      if (ae && ae.direction && Math.random() < 0.12) particles.push({ kind: "beam", from: "aegis", to: "bulwark", t: 0, c: ae.direction > 0 ? UP : DOWN, sp: 0.015 });
      if (snap && snap.positions.length && Math.random() < 0.08) {
        const up = snap.positions.reduce((s, p) => s + p.upnl, 0) >= 0;
        particles.push({ kind: "beam", from: "longshot", to: "vault", t: 0, c: up ? UP : DOWN, sp: 0.012 });
      }
      if (now - lastIdle > 6500) { idleChatter(); lastIdle = now; }
    }
    for (const p of particles) {
      if (p.kind === "confetti") { p.x += p.vx; p.y += p.vy; p.vy += 0.08; p.life -= 0.012; }
      else p.t += p.sp;
    }
    particles = particles.filter((p) => (p.kind === "confetti" ? p.life > 0 : p.t < 1)).slice(-260);
    for (const f of flashes) f.r += 2;
    flashes = flashes.filter((f) => f.r < 70);
  }

  function idleChatter() {
    if (!team || talking) return;
    const talkers = team.heroes.filter((h) => h.thought && h.energy > 0.1);
    if (!talkers.length) return;
    const h = talkers[idleIdx++ % talkers.length];
    bubble(h.id, h.brain && h.brain.insight && Math.random() < 0.5 ? "🛰 " + h.brain.insight : h.thought, "idle");
  }

  function curve(a, b) {
    const [x1, y1] = xy(a), [x2, y2] = xy(b);
    return [x1, y1, (x1 + x2) / 2 + (y2 - y1) * 0.12, (y1 + y2) / 2 - Math.abs(x2 - x1) * 0.08, x2, y2];
  }
  function at(c, t) {
    const [x1, y1, cx, cy, x2, y2] = c, u = 1 - t;
    return [u * u * x1 + 2 * u * t * cx + t * t * x2, u * u * y1 + 2 * u * t * cy + t * t * y2];
  }

  function draw(now) {
    if (!ctx || !W) return;
    const r = R();
    ctx.clearRect(0, 0, W, H);
    // Stage + weather.
    const g = ctx.createLinearGradient(0, 0, 0, H);
    g.addColorStop(0, STAGE); g.addColorStop(1, "#131a24");
    ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = "rgba(180,200,230,0.35)";
    for (const p of ambient) { ctx.beginPath(); ctx.arc(p.x, p.y, p.s * 0.8, 0, 6.28); ctx.fill(); }
    if (lightning > 0.02) { ctx.fillStyle = `rgba(220,230,255,${lightning * 0.18})`; ctx.fillRect(0, 0, W, H); }
    if (!team) return;

    // Links (the chain of command).
    ctx.lineWidth = 1.5;
    const links = [...ANALYSTS.map((a) => [a, "aegis"]), ["vane", "aegis"], ["aegis", "bulwark"], ["bulwark", "longshot"],
      ["lantern", "bulwark"], ["longshot", "vault"], ["arbiter", "longshot"]];
    for (const [a, b] of links) {
      const c = curve(a, b);
      ctx.strokeStyle = "rgba(140,160,190,0.18)";
      ctx.setLineDash(a === "lantern" || a === "arbiter" || a === "vane" ? [3, 5] : []);
      ctx.beginPath(); ctx.moveTo(c[0], c[1]); ctx.quadraticCurveTo(c[2], c[3], c[4], c[5]); ctx.stroke();
    }
    ctx.setLineDash([]);

    // Moving energy.
    for (const p of particles) {
      if (p.kind === "confetti") {
        ctx.fillStyle = p.c; ctx.globalAlpha = Math.max(0, p.life);
        ctx.fillRect(p.x - 2, p.y - 2, 4, 4); ctx.globalAlpha = 1;
      } else if (p.t >= 0) {
        const [x, y] = at(curve(p.from, p.to), p.t);
        ctx.fillStyle = p.c; ctx.globalAlpha = 0.9;
        ctx.beginPath(); ctx.arc(x, y, p.kind === "burst" ? 3 : 2.2, 0, 6.28); ctx.fill(); ctx.globalAlpha = 1;
      }
    }

    // Vault (account equity) with heartbeat.
    const [vx, vy] = xy("vault");
    const beat = REDUCED ? 0 : Math.pow(Math.max(0, Math.sin(now / (snap && snap.positions.length ? 260 : 520))), 12);
    const vr = r * 1.15 * (1 + beat * 0.08);
    if (vaultGlow.a > 0.02) { glow(vx, vy, vr * 2.4, vaultGlow.color, vaultGlow.a * 0.6); }
    glow(vx, vy, vr * 1.8, "#f2a600", 0.25 + beat * 0.2);
    disc(vx, vy, vr, "#d28e05", "vault");
    label(vx, vy + vr + 13, snap ? compact(snap.equity) : "", "#f2f2f2", 11, true);

    // Heroes.
    for (const h of team.heroes) {
      if (!POS[h.id]) continue;
      const [x, y] = xy(h.id), c = color(h);
      const benched = h.mood === "benched" || h.mood === "asleep";
      const pulse = REDUCED ? 0.5 : 0.5 + 0.5 * Math.sin(now / (900 - 600 * h.energy) + x);
      const auraR = r * (1.35 + 0.9 * h.energy * (0.7 + 0.3 * pulse)) * (h.power ? Math.min(1.35, 0.75 + h.power / 4) : 1);
      glow(x, y, auraR, c, benched ? 0.08 : 0.18 + 0.32 * h.energy);
      ctx.globalAlpha = benched ? 0.55 : 1;
      disc(x, y, r, c, h.emblem);
      ctx.globalAlpha = 1;
      if (h.direction) arrow(x + r * 0.78, y - r * 0.78, h.direction);
      // Second brain: Gemini research orb orbiting the hero.
      if (h.brain && h.brain.status !== "not needed") {
        const a = REDUCED ? -0.8 : now / 1400 + x;
        const ox = x + Math.cos(a) * (r + 7), oy = y + Math.sin(a) * (r + 7);
        ctx.beginPath(); ctx.arc(ox, oy, 3.2, 0, 6.28);
        ctx.fillStyle = h.brain.linked ? BRAIN : "rgba(140,160,190,0.35)"; ctx.fill();
        if (h.brain.linked) glow(ox, oy, 9, BRAIN, 0.35);
      }
      label(x, y + r + 13, SHORT[h.id] || h.name, benched ? "#7d8590" : "#e6edf3", 11, true);
    }
    for (const f of flashes) {
      const [x, y] = xy(f.id);
      ctx.strokeStyle = f.c; ctx.globalAlpha = Math.max(0, 1 - f.r / 70); ctx.lineWidth = 2;
      ctx.beginPath(); ctx.arc(x, y, r + f.r, 0, 6.28); ctx.stroke(); ctx.globalAlpha = 1;
    }
  }

  function glow(x, y, rad, c, a) {
    const gr = ctx.createRadialGradient(x, y, 0, x, y, rad);
    gr.addColorStop(0, hexA(c, a)); gr.addColorStop(1, hexA(c, 0));
    ctx.fillStyle = gr; ctx.beginPath(); ctx.arc(x, y, rad, 0, 6.28); ctx.fill();
  }
  function disc(x, y, r, c, emblem) {
    ctx.beginPath(); ctx.arc(x, y, r, 0, 6.28); ctx.fillStyle = "#161b22"; ctx.fill();
    ctx.lineWidth = 2.5; ctx.strokeStyle = c; ctx.stroke();
    const k = (r * 1.15) / 24;
    ctx.save(); ctx.translate(x - 12 * k, y - 12 * k); ctx.scale(k, k);
    ctx.lineWidth = 2 / k * 0.9; ctx.lineJoin = "round"; ctx.lineCap = "round"; ctx.strokeStyle = c;
    ctx.stroke(paths[emblem] || paths.core); ctx.restore();
  }
  function arrow(x, y, d) {
    ctx.beginPath(); ctx.arc(x, y, 7, 0, 6.28); ctx.fillStyle = "#0d1117"; ctx.fill();
    ctx.fillStyle = d > 0 ? UP : DOWN; ctx.beginPath();
    if (d > 0) { ctx.moveTo(x, y - 4.5); ctx.lineTo(x + 4.5, y + 3); ctx.lineTo(x - 4.5, y + 3); }
    else { ctx.moveTo(x, y + 4.5); ctx.lineTo(x + 4.5, y - 3); ctx.lineTo(x - 4.5, y - 3); }
    ctx.fill();
  }
  function label(x, y, t, c, size, bold) {
    ctx.font = `${bold ? 600 : 400} ${size}px system-ui, -apple-system, sans-serif`;
    ctx.textAlign = "center"; ctx.fillStyle = c; ctx.fillText(t, x, y);
  }
  function hexA(hex, a) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
  }
  const compact = (v) => v == null ? "" : "$" + (Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(2) + "M" : (v / 1e3).toFixed(1) + "k");

  // Small HTML avatar used by cards, chatter and the profile sheet.
  function avatar(h, size) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("width", size); svg.setAttribute("height", size);
    svg.setAttribute("class", "avatar"); svg.setAttribute("aria-hidden", "true");
    svg.style.setProperty("--hero", color(h));
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", EMBLEMS[h.emblem] || EMBLEMS.core);
    svg.append(p);
    return svg;
  }

  window.HQ = { mount, update, avatar, heroColor: color };
})();
