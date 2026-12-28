"use strict";
/* Trading terminal, Proving Ground, Consumer Pulse and Housing Watch views.
   Uses helpers from app.js (el, fill, $, api, money, pct, num, tone, arrow, when, lineChart).
   All server text goes in with textContent. */

const Desk = (() => {
  let selected = sessionStorage.getItem("desk-symbol") || null;
  let chart = null, barsBusy = false, lastBarsKey = "", ind = JSON.parse(localStorage.getItem("desk-ind") || '{"vwap":true,"ema_fast":true,"ema_slow":true,"volume":true}');
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

  // ---------------------------------------------------------------------------
  // Candlestick chart (canvas): candles + volume, VWAP/EMA overlays, trade markers,
  // entry/stop/target lines, crosshair readout, wheel/pinch zoom and drag pan.
  // ---------------------------------------------------------------------------
  class Candles {
    constructor(box, readout) {
      this.box = box; this.readout = readout;
      this.cv = document.createElement("canvas"); this.cv.className = "candles";
      this.cv.setAttribute("role", "img");
      box.replaceChildren(this.cv);
      this.ctx = this.cv.getContext("2d");
      this.data = null; this.count = 90; this.offset = 0; this.hover = null;
      new ResizeObserver(() => this.draw()).observe(box);
      const cv = this.cv;
      cv.addEventListener("wheel", (e) => { e.preventDefault(); this.zoom(e.deltaY > 0 ? 1.15 : 1 / 1.15); }, { passive: false });
      let drag = null, pinch = null; const pts = new Map();
      cv.addEventListener("pointerdown", (e) => { cv.setPointerCapture(e.pointerId); pts.set(e.pointerId, e.clientX); drag = { x: e.clientX, off: this.offset }; barsBusy = true; });
      cv.addEventListener("pointermove", (e) => {
        const r = cv.getBoundingClientRect();
        if (pts.has(e.pointerId)) pts.set(e.pointerId, e.clientX);
        if (pts.size === 2) {
          const [a, b] = [...pts.values()], d = Math.abs(a - b);
          if (pinch) this.zoom(pinch / Math.max(d, 1)); pinch = d; return;
        }
        if (drag && e.buttons) {
          const per = this.plotW() / this.count;
          this.offset = Math.max(0, Math.min(this.maxOffset(), drag.off + Math.round((e.clientX - drag.x) / per)));
        }
        this.hover = { x: e.clientX - r.left, y: e.clientY - r.top };
        this.draw();
      });
      const end = (e) => { pts.delete(e.pointerId); if (pts.size < 2) pinch = null; drag = null; barsBusy = false; if (e.pointerType === "mouse" && e.type === "pointerleave") { this.hover = null; this.draw(); } };
      for (const ev of ["pointerup", "pointercancel", "pointerleave"]) cv.addEventListener(ev, end);
      cv.addEventListener("dblclick", () => { this.count = 90; this.offset = 0; this.draw(); });
    }
    zoom(f) { const n = this.data ? this.data.bars.length : 400; this.count = Math.round(Math.max(25, Math.min(n, this.count * f))); this.offset = Math.min(this.offset, this.maxOffset()); this.draw(); }
    maxOffset() { return this.data ? Math.max(0, this.data.bars.length - this.count) : 0; }
    plotW() { return this.box.clientWidth - 64; }
    set(data) { this.data = data; this.offset = Math.min(this.offset, this.maxOffset()); this.draw(); }
    draw() {
      const W = this.box.clientWidth, H = this.box.clientHeight;
      if (!W || !H) return;
      const dpr = Math.min(2, devicePixelRatio || 1), cv = this.cv, g = this.ctx;
      if (cv.width !== W * dpr || cv.height !== H * dpr) { cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + "px"; cv.style.height = H + "px"; }
      g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
      const text = css("--text-secondary"), grid = css("--grid"), upC = css("--candle-up"), dnC = css("--candle-down");
      if (!this.data || !this.data.bars.length) { g.fillStyle = text; g.font = "14px system-ui"; g.fillText("Waiting for bars…", 16, 28); return; }
      const all = this.data.bars, end = all.length - this.offset, bars = all.slice(Math.max(0, end - this.count), end);
      const right = 64, top = 8, volH = ind.volume ? Math.round(H * 0.18) : 0, bottom = 22, PH = H - top - bottom - volH - (volH ? 6 : 0), PW = W - right;
      let lo = Infinity, hi = -Infinity, vmax = 0;
      for (const b of bars) { lo = Math.min(lo, b[3]); hi = Math.max(hi, b[2]); vmax = Math.max(vmax, b[5] || 0); for (const k of [6, 7, 8]) if (b[k] != null && this.on(k)) { lo = Math.min(lo, b[k]); hi = Math.max(hi, b[k]); } }
      const pos = this.data.position;
      if (pos) for (const v of [pos.stop, pos.target, pos.entry]) if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
      const pad = (hi - lo) * 0.06 || 0.5; lo -= pad; hi += pad;
      const y = (p) => top + (hi - p) / (hi - lo) * PH, step = PW / bars.length, cx = (i) => i * step + step / 2;
      // grid + price axis
      g.font = "11px system-ui"; g.textBaseline = "middle"; g.lineWidth = 1;
      for (const t of niceTicks(lo, hi, 6)) {
        const yy = Math.round(y(t)) + 0.5; g.strokeStyle = grid; g.beginPath(); g.moveTo(0, yy); g.lineTo(PW, yy); g.stroke();
        g.fillStyle = text; g.fillText(t.toFixed(2), PW + 6, yy);
      }
      // time axis: label session starts and every ~8 bars
      g.textBaseline = "top"; let lastLbl = -99;
      bars.forEach((b, i) => {
        const d = new Date(b[0].replace(" ", "T")), prev = bars[i - 1] && new Date(bars[i - 1][0].replace(" ", "T"));
        const newDay = !prev || prev.toDateString() !== d.toDateString();
        if (newDay && i > 0) { g.strokeStyle = grid; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(cx(i) - step / 2, top); g.lineTo(cx(i) - step / 2, top + PH + volH + 6); g.stroke(); g.setLineDash([]); }
        const gap = Math.max(8, Math.round(70 / step));
        if ((newDay ? i - lastLbl >= Math.ceil(gap / 2) : i - lastLbl >= gap) && cx(i) > 20 && cx(i) < PW - 20) {
          g.fillStyle = text; const s = newDay ? d.toLocaleDateString("en-US", { month: "short", day: "numeric" }) : d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
          g.fillText(s, cx(i) - g.measureText(s).width / 2, H - bottom + 5); lastLbl = i;
        }
      });
      // volume
      if (volH) {
        const vy = top + PH + 6;
        bars.forEach((b, i) => { const h = vmax ? (b[5] || 0) / vmax * volH : 0; g.fillStyle = (b[4] >= b[1] ? upC : dnC) + "66"; g.fillRect(cx(i) - Math.max(1, step * 0.35), vy + volH - h, Math.max(1, step * 0.7), h); });
      }
      // candles
      const bw = Math.max(1, Math.min(14, step * 0.66));
      bars.forEach((b, i) => {
        const [, o, h, l, c] = b, up = c >= o, x = Math.round(cx(i)) + 0.5;
        g.strokeStyle = g.fillStyle = up ? upC : dnC;
        g.beginPath(); g.moveTo(x, y(h)); g.lineTo(x, y(l)); g.stroke();
        const y0 = y(Math.max(o, c)), y1 = y(Math.min(o, c));
        g.fillRect(x - bw / 2, y0, bw, Math.max(1, y1 - y0));
      });
      // overlays
      const lines = [[6, css("--ind-vwap"), [5, 4], "vwap"], [7, css("--ind-fast"), [], "ema_fast"], [8, css("--ind-slow"), [], "ema_slow"]];
      for (const [k, col, dash, name] of lines) {
        if (!ind[name]) continue;
        g.strokeStyle = col; g.lineWidth = 2; g.setLineDash(dash); g.beginPath(); let st = false;
        bars.forEach((b, i) => { if (b[k] == null) { st = false; return; } const yy = y(b[k]); if (!st) { g.moveTo(cx(i), yy); st = true; } else g.lineTo(cx(i), yy); });
        g.stroke(); g.setLineDash([]);
      }
      g.lineWidth = 1;
      // position lines
      if (pos) {
        for (const [v, col, lbl, dash] of [[pos.entry, css("--series-1"), "Entry", []], [pos.stop, dnC, "Stop", [6, 4]], [pos.target, upC, "Target", [6, 4]]]) {
          if (v == null) continue; const yy = Math.round(y(v)) + 0.5;
          g.strokeStyle = col; g.setLineDash(dash); g.beginPath(); g.moveTo(0, yy); g.lineTo(PW, yy); g.stroke(); g.setLineDash([]);
          g.fillStyle = col; g.fillRect(PW, yy - 9, right, 18); g.fillStyle = "#fff"; g.textBaseline = "middle"; g.fillText(lbl + " " + v.toFixed(2), PW + 3, yy);
        }
      }
      // trade markers
      const idx = new Map(bars.map((b, i) => [b[0], i]));
      for (const m of this.data.markers || []) {
        const i = idx.get(m.time); if (i == null || m.price == null) continue;
        const x = cx(i), yy = y(m.price), entry = m.event.includes("ENTRY"), paper = m.event.includes("SHADOW");
        g.fillStyle = entry ? css("--series-1") : (m.pnl > 0 ? upC : dnC);
        g.globalAlpha = paper ? 0.55 : 1;
        g.beginPath();
        if (entry) { g.moveTo(x, yy + 4); g.lineTo(x - 6, yy + 14); g.lineTo(x + 6, yy + 14); }
        else { g.moveTo(x, yy - 4); g.lineTo(x - 6, yy - 14); g.lineTo(x + 6, yy - 14); }
        g.fill(); g.globalAlpha = 1;
      }
      // last price tag
      const last = bars[bars.length - 1], ly = Math.round(y(last[4])) + 0.5;
      g.fillStyle = last[4] >= last[1] ? upC : dnC; g.fillRect(PW, ly - 9, right, 18); g.fillStyle = "#fff"; g.textBaseline = "middle"; g.fillText(last[4].toFixed(2), PW + 6, ly);
      // crosshair + readout
      let rb = last;
      if (this.hover && this.hover.x < PW) {
        const i = Math.max(0, Math.min(bars.length - 1, Math.floor(this.hover.x / step))); rb = bars[i];
        g.strokeStyle = text; g.setLineDash([2, 3]); g.beginPath(); g.moveTo(cx(i), top); g.lineTo(cx(i), H - bottom); g.moveTo(0, this.hover.y); g.lineTo(PW, this.hover.y); g.stroke(); g.setLineDash([]);
        if (this.hover.y > top && this.hover.y < top + PH) { const p = hi - (this.hover.y - top) / PH * (hi - lo); g.fillStyle = css("--text-primary"); g.fillRect(PW, this.hover.y - 9, right, 18); g.fillStyle = css("--card"); g.fillText(p.toFixed(2), PW + 6, this.hover.y); }
      }
      const chg = rb[4] - rb[1];
      fill(this.readout,
        el("b", {}, this.data.symbol), " ", el("span", { class: "muted" }, when(rb[0], true)), " ",
        ...[["O", rb[1]], ["H", rb[2]], ["L", rb[3]], ["C", rb[4]]].map(([k, v]) => el("span", { class: "ohlc" }, el("span", { class: "muted" }, k + " "), num(v))),
        el("span", { class: "ohlc " + tone(chg) }, arrow(chg) + num(Math.abs(chg))),
        el("span", { class: "ohlc" }, el("span", { class: "muted" }, "Vol "), Math.round(rb[5] || 0).toLocaleString()));
      this.cv.setAttribute("aria-label", `${this.data.symbol} 5-minute candlestick chart, last ${last[4].toFixed(2)}`);
    }
    on(k) { return ind[{ 6: "vwap", 7: "ema_fast", 8: "ema_slow" }[k]]; }
  }

  // ---------------------------------------------------------------------------
  // Terminal tab
  // ---------------------------------------------------------------------------
  function sigIcon(d) { return d > 0 ? el("span", { class: "sig up" }, "▲ Buy") : d < 0 ? el("span", { class: "sig down" }, "▼ Sell") : el("span", { class: "sig muted" }, "— Wait"); }

  function renderTerminal(st) {
    const wl = st.watchlist || [];
    if (!selected || !wl.find((w) => w.symbol === selected)) selected = wl[0] && wl[0].symbol;
    // ticker strip
    fill($("ticker"), wl.map((w) => el("button", {
      class: "tick" + (w.symbol === selected ? " on" : ""), type: "button", "aria-pressed": w.symbol === selected ? "true" : "false",
      onclick: () => { selected = w.symbol; sessionStorage.setItem("desk-symbol", selected); lastBarsKey = ""; renderTerminal(st); loadBars(true); },
    }, el("b", {}, w.symbol), el("span", { class: "num" }, num(w.last)), el("span", { class: "num " + tone(w.chg_pct) }, arrow(w.chg_pct) + pct(w.chg_pct)))));

    // team call panel
    const w = wl.find((x) => x.symbol === selected);
    if (w) {
      const cons = w.consensus || 0;
      fill($("callbox"),
        el("div", { class: "call-head" }, el("div", {}, el("div", { class: "muted small" }, "What the team thinks of " + w.symbol), el("div", { class: "call-v " + tone(cons) }, (Math.abs(cons) >= 0.35 && (w.agreement || 0) >= 0.6 ? (cons > 0 ? "▲ Ready to buy" : "▼ Ready to sell") : cons > 0 ? "▲ Leaning buy" : cons < 0 ? "▼ Leaning sell" : "— No opinion"))),
          el("div", { class: "num call-n" }, num(cons))),
        el("div", { class: "gauge", role: "img", "aria-label": `consensus ${num(cons)} on a scale of minus one to plus one` },
          el("div", { class: "gauge-mid" }), el("div", { class: "gauge-dot " + tone(cons), style: `left:${50 + cons * 50}%` })),
        el("div", { class: "muted small" }, `${Math.round((w.agreement || 0) * 100)}% of the team agree · market mood: ${({ trending: "trending", ranging: "sideways", volatile: "jumpy", mixed: "mixed" })[w.regime] || "—"}. It trades only when the dot is well past the middle and at least 60% agree.`),
        el("table", { class: "grid-table compact" },
          el("thead", {}, el("tr", {}, el("th", {}, "Hero"), el("th", {}, "Vote"), el("th", { class: "r" }, "How sure"), el("th", {}, "Why"))),
          el("tbody", {}, Object.entries(w.signals || {}).map(([k, s]) => el("tr", {},
            el("td", {}, k.replace("_", " ").replace(/^./, (c) => c.toUpperCase())), el("td", {}, sigIcon(s.dir)), el("td", { class: "r num" }, Math.round((s.conf || 0) * 100) + "%"),
            el("td", { class: "muted small why" }, s.why || ""))))));
    }

    // account panel
    fill($("acctbox"),
      kv("Balance", money(st.equity)), kv("Today", el("span", { class: tone(st.day_pnl) }, arrow(st.day_pnl) + money(st.day_pnl) + " (" + pct(st.day_pnl_pct) + ")")),
      kv("Since start", el("span", { class: tone(st.total_return_pct) }, pct(st.total_return_pct))),
      kv("Dip from best", pct(-(st.drawdown_pct || 0))), kv("Trades today", `${st.trades_today} (${st.wins_today} won)`),
      kv("Money", st.status.capital === "live" ? (st.account === "live" ? "● Real" : "● Paper account") : "○ Shadow (writing down only)"));

    // watchlist table
    fill($("watch-table"), el("table", { class: "grid-table" },
      el("thead", {}, el("tr", {}, ...["Symbol", "Price", "Today", "High", "Low", "Volume", "Mood", "Team vote"].map((h, i) => el("th", { class: i && i < 6 ? "r" : "" }, h)))),
      el("tbody", {}, wl.map((x) => el("tr", { class: x.symbol === selected ? "sel" : "", onclick: () => { selected = x.symbol; lastBarsKey = ""; renderTerminal(st); loadBars(true); } },
        el("td", {}, el("b", {}, x.symbol)), el("td", { class: "r num" }, num(x.last)), el("td", { class: "r num " + tone(x.chg_pct) }, arrow(x.chg_pct) + pct(x.chg_pct)),
        el("td", { class: "r num" }, num(x.high)), el("td", { class: "r num" }, num(x.low)), el("td", { class: "r num" }, (x.volume || 0).toLocaleString()),
        el("td", {}, x.regime || "—"), el("td", {}, sigIcon(Math.sign(x.consensus || 0) * (Math.abs(x.consensus || 0) >= 0.35 ? 1 : 0))))))));

    // positions + blotter
    const pos = st.positions || [];
    fill($("pos-table"), pos.length ? el("table", { class: "grid-table" },
      el("thead", {}, el("tr", {}, ...["Symbol", "Bet", "Shares", "Bought at", "Now", "Stop", "Target", "Profit", "× risk", "Book"].map((h, i) => el("th", { class: i > 1 && i < 9 ? "r" : "" }, h)))),
      el("tbody", {}, pos.map((p) => el("tr", {},
        el("td", {}, el("b", {}, p.symbol)), el("td", {}, p.side === "long" ? "▲ Up (long)" : "▼ Down (short)"), el("td", { class: "r num" }, fmtQty(p.qty)),
        el("td", { class: "r num" }, num(p.entry)), el("td", { class: "r num" }, num(p.mark)), el("td", { class: "r num" }, num(p.stop)), el("td", { class: "r num" }, num(p.target)),
        el("td", { class: "r num " + tone(p.upnl) }, money(p.upnl)), el("td", { class: "r num" }, num(p.r)), el("td", {}, p.paper ? "Written down" : "Placed"))))) :
      el("p", { class: "muted empty" }, "Not holding anything right now."));
    const fills = (st.journal || []).filter((j) => /ENTRY|EXIT|VETO|OPERATOR/.test(j.event)).slice(0, 40);
    fill($("blotter"), fills.length ? el("table", { class: "grid-table" },
      el("thead", {}, el("tr", {}, ...["Time", "Symbol", "What", "Shares", "Price", "Profit", "Why"].map((h, i) => el("th", { class: i >= 3 && i <= 5 ? "r" : "" }, h)))),
      el("tbody", {}, fills.map((j) => el("tr", {},
        el("td", { class: "num muted" }, when(j.time, true)), el("td", {}, j.symbol), el("td", {}, eventLabel(j.event, j.qty)),
        el("td", { class: "r num" }, j.qty != null ? fmtQty(Math.abs(j.qty)) : ""), el("td", { class: "r num" }, j.price != null ? num(j.price) : ""),
        el("td", { class: "r num " + tone(j.net_pnl) }, j.net_pnl != null ? money(j.net_pnl) : ""),
        el("td", { class: "muted small why" }, j.reason ? plainExit(j.reason) : j.why ? plainWhy(j.why) : j.action || ""))))) :
      el("p", { class: "muted empty" }, "No orders yet today."));
    if (chart) chart.draw();
  }
  const fmtQty = (q) => Math.abs(q - Math.round(q)) < 1e-9 ? String(Math.round(q)) : q.toFixed(4);
  const eventLabel = (e, q) => ({ ENTRY: q < 0 ? "▼ Sell short" : "▲ Buy", EXIT: "○ Closed", "SHADOW ENTRY": "◌ Paper " + (q < 0 ? "short" : "buy"), "SHADOW EXIT": "◌ Paper exit", VETO: "✕ Vetoed", OPERATOR: "⚙ You" }[e] || e);
  function kv(k, v) { return el("div", { class: "kv" }, el("span", { class: "muted" }, k), el("span", { class: "num" }, v)); }

  async function loadBars(force) {
    if (!selected || (barsBusy && !force)) return;
    try {
      const d = await api("/api/bars?symbol=" + encodeURIComponent(selected) + "&n=400");
      const key = d.symbol + (d.bars.length && d.bars[d.bars.length - 1].join()) + (d.markers || []).length;
      if (!chart) chart = window.Chart3D && Chart3D.ok ? Chart3D.candles($("candles"), $("readout"), ind) : new Candles($("candles"), $("readout"));
      if (key !== lastBarsKey) { lastBarsKey = key; chart.set(d); renderBarTable(d); }
      if (window.HQ3D && window.HQ3D.setBars) window.HQ3D.setBars(d);
    } catch (e) { /* the state poll shows connection problems */ }
  }
  function renderBarTable(d) {
    const rows = d.bars.slice(-20).reverse();
    fill($("bars-table").querySelector("div"), el("table", { class: "grid-table" },
      el("thead", {}, el("tr", {}, ...["Time", "Open", "High", "Low", "Close", "Volume", "VWAP"].map((h, i) => el("th", { class: i ? "r" : "" }, h)))),
      el("tbody", {}, rows.map((b) => el("tr", {}, el("td", { class: "num" }, when(b[0], true)), ...[1, 2, 3, 4].map((k) => el("td", { class: "r num" }, num(b[k]))),
        el("td", { class: "r num" }, Math.round(b[5] || 0).toLocaleString()), el("td", { class: "r num" }, num(b[6])))))));
  }
  function setupIndicators() {
    for (const cb of document.querySelectorAll("#indicators input")) {
      cb.checked = !!ind[cb.name];
      cb.addEventListener("change", () => { ind[cb.name] = cb.checked; localStorage.setItem("desk-ind", JSON.stringify(ind)); if (chart) chart.draw(); });
    }
  }

  // ---------------------------------------------------------------------------
  // Sparkline (tiny inline SVG, single series)
  // ---------------------------------------------------------------------------
  function spark(vals, w = 96, h = 26, colorVar = "--series-1") {
    const v = (vals || []).filter((x) => x != null);
    const svg = s("svg", { width: w, height: h, viewBox: `0 0 ${w} ${h}`, class: "spark", "aria-hidden": "true" });
    if (v.length < 2) return svg;
    const lo = Math.min(...v), hi = Math.max(...v), sp = hi - lo || 1;
    const d = v.map((x, i) => `${i ? "L" : "M"}${(i / (v.length - 1) * (w - 2) + 1).toFixed(1)},${(h - 2 - (x - lo) / sp * (h - 4)).toFixed(1)}`).join("");
    svg.append(s("path", { d, fill: "none", stroke: `var(${colorVar})`, "stroke-width": 1.6, "stroke-linejoin": "round" }));
    return svg;
  }

  // ---------------------------------------------------------------------------
  // Proving Ground
  // ---------------------------------------------------------------------------
  let labState = null, fwdState = null, labAmount = localStorage.getItem("lab-amount") || "100";
  async function pollLab() {
    try {
      [labState, fwdState] = await Promise.all([api("/api/lab"), api("/api/forward")]);
      renderLab();
    } catch (e) { console.error("lab:", e); }
    try { renderNight(await api("/api/nightly")); } catch (e) { console.error("nightly:", e); }
    try { renderPos(await api("/api/position-test")); } catch (e) { console.error("position test:", e); }
  }

  function renderPos(p) {
    const box = $("pos2v5");
    if (!box) return;
    if (!p || p.status !== "running" || !p.days) {
      $("pos-when").textContent = "";
      return fill(box, el("p", { class: "muted small" }, (p && p.note) || "Starts the next time the market is closed."));
    }
    $("pos-when").textContent = `${p.days} trading days · since ${p.start}` + (p.updating ? " · updating…" : "");
    const rows = [...p.rows].sort((a, b) => a.positions - b.positions);
    fill(box,
      el("table", { class: "grid-table" },
        el("thead", {}, el("tr", {}, ...["Holds", "Each up to", "Account", "Return", "Trades", "Won", "Worst drop", "Trend"].map((h, i) => el("th", { class: i && i < 7 ? "r" : "" }, h)))),
        el("tbody", {}, rows.map((r) => el("tr", {},
          el("td", {}, el("b", {}, `${r.positions} positions`), r.positions === p.leader ? el("span", { class: "muted small" }, " · ahead") : null),
          el("td", { class: "r num" }, r.size_pct + "%"),
          el("td", { class: "r num" }, money(r.equity)),
          el("td", { class: "r num " + tone(r.ret) }, arrow(r.ret) + pct(r.ret)),
          el("td", { class: "r num" }, String(r.trades)),
          el("td", { class: "r num" }, r.win_rate == null ? "—" : r.win_rate + "%"),
          el("td", { class: "r num" }, "−" + r.max_drop + "%"),
          el("td", {}, r.curve.length > 1 ? spark(r.curve, 96, 26, r.positions === 2 ? "--series-1" : "--series-2") : "—"))))),
      el("p", { class: "muted small" }, p.note));
  }

  // Overnight testing report (written by `python -m ai_trader lab`, run by Task Scheduler).
  const VERDICT = { better: ["Better", "up"], worse: ["Worse", "down"], mixed: ["Mixed", "muted"] };
  function renderNight(n) {
    const when = n.finished || n.started;
    $("night-when").textContent = n.status === "running" ? "running now…" : when ? "last run " + when.replace("T", " ") : "";
    if (!n || n.status === "never") {
      return fill($("night"), el("p", { class: "muted small" }, "No overnight run yet. The first one starts tonight."));
    }
    fill($("night"), Object.entries(n.markets || {}).map(([market, m]) => {
      const head = el("h3", { class: "night-h" }, market === "crypto" ? "Crypto (24/7 desk)" : "Stocks (main desk)");
      if (m.status === "error") return el("div", {}, head, el("p", { class: "error small" }, m.error));
      if (m.status !== "done") return el("div", {}, head, el("p", { class: "muted small" },
        m.status === "testing" ? `Testing: ${m.done || 0} of ${m.total || "…"} done` : "Loading prices…"));
      const base = m.variants.find((v) => v.key === "baseline");
      const best = (m.best || []).map((k) => m.variants.find((v) => v.key === k));
      const summary = best.length
        ? el("p", { class: "night-sum" }, "✅ ", el("b", {}, best[0].desc), ` beat the current settings in both halves (${pct(best[0].gain_h1)} and ${pct(best[0].gain_h2)} points).`,
            best.length > 1 ? ` ${best.length - 1} more change${best.length > 2 ? "s" : ""} also did.` : "")
        : el("p", { class: "night-sum muted" }, "No change beat the current settings in both halves. The current settings stay.");
      const rows = m.variants.filter((v) => !v.error).slice().sort((a, b) => (a.key === "baseline" ? -1 : b.key === "baseline" ? 1 :
        Math.min(b.gain_h1 ?? -1e9, b.gain_h2 ?? -1e9) - Math.min(a.gain_h1 ?? -1e9, a.gain_h2 ?? -1e9)));
      return el("div", {}, head,
        el("p", { class: "muted small" }, `${m.symbols} ${market === "crypto" ? "pairs" : "stocks"} · ${m.from} to ${m.to} (halves split ${m.mid})${m.stopped_early ? " · stopped early: time limit" : ""}`),
        summary,
        el("div", { class: "table-wrap" }, el("table", { class: "grid-table night-table" },
          el("thead", {}, el("tr", {}, el("th", {}, "Change"), el("th", { class: "r" }, "Older half"), el("th", { class: "r" }, "Newer half"),
            el("th", { class: "r" }, "Trades"), el("th", {}, "Verdict"))),
          el("tbody", {}, rows.map((v) => el("tr", { class: v.key === "baseline" ? "night-base" : "" },
            el("td", {}, v.desc),
            el("td", { class: "r num " + tone(v.h1.return_pct) }, pct(v.h1.return_pct)),
            el("td", { class: "r num " + tone(v.h2.return_pct) }, pct(v.h2.return_pct)),
            el("td", { class: "r num" }, String(v.h1.trades + v.h2.trades)),
            el("td", {}, v.key === "baseline" ? el("span", { class: "muted" }, "what the desk uses now")
              : el("span", { class: VERDICT[v.verdict][1] }, VERDICT[v.verdict][0]))))))));
    }));
  }
  async function startLab() {
    try { labState = await api("/api/lab", { method: "POST", body: "{}" }); renderLab(); } catch (e) { alert(e.message); }
  }
  function methodName(id) { const m = labState && labState.result && labState.result.methods.find((x) => x.id === id); return m ? m.name : (fwdNames[id] || id); }
  const fwdNames = {};
  function amountTabs(container, current, onPick) {
    fill(container, ["100", "250", "500", "750", "1000"].map((a) => el("button", {
      type: "button", class: "seg" + (a === current ? " on" : ""), "aria-pressed": a === current ? "true" : "false", onclick: () => onPick(a),
    }, "$" + Number(a).toLocaleString())));
  }
  function renderLab() {
    amountTabs($("lab-amounts"), labAmount, (a) => { labAmount = a; localStorage.setItem("lab-amount", a); renderLab(); });
    // forward tournament
    const f = fwdState;
    if (f && f.status === "running" && f.days) {
      const A = (f.amounts || {})[labAmount];
      (A ? A.rows : []).forEach((r) => { fwdNames[r.method] = r.name; });
      const pctDone = Math.min(100, Math.round(f.day / f.days * 100));
      fill($("fwd"),
        el("div", { class: "fwd-head" },
          el("div", {}, el("div", { class: "muted small" }, `Live 90-day test · ${f.source} · ${(f.symbols || []).length} stocks` + (f.updating ? " · updating today…" : "")),
            el("div", { class: "fwd-day" }, `Day ${f.day} of ${f.days}`), el("div", { class: "muted small" }, `${f.start} → ${f.end} · ${f.sessions} trading sessions · cuts at day 30 and 60`)),
          el("div", { class: "progress", role: "progressbar", "aria-valuenow": pctDone, "aria-valuemin": 0, "aria-valuemax": 100 }, el("div", { style: `width:${pctDone}%` }))),
        A ? el("table", { class: "grid-table" },
          el("thead", {}, el("tr", {}, ...["#", "Method", "Champion", "Account", "Return", "Trades", "Won", "Trend", "Status"].map((h, i) => el("th", { class: i >= 3 && i <= 6 ? "r" : "" }, h)))),
          el("tbody", {}, A.rows.map((r, i) => el("tr", { class: r.alive ? "" : "out" },
            el("td", { class: "num muted" }, i + 1), el("td", {}, el("b", {}, r.name)), el("td", { class: "muted" }, r.hero),
            el("td", { class: "r num" }, money(r.equity)), el("td", { class: "r num " + tone(r.ret) }, arrow(r.ret) + pct(r.ret)),
            el("td", { class: "r num" }, r.trades), el("td", { class: "r num" }, r.trades ? Math.round(100 * r.wins / r.trades) + "%" : "—"),
            el("td", {}, spark(r.curve, 90, 22)), el("td", {}, r.alive ? (i === 0 ? "★ Leading" : "In the running") : "✕ Out " + (r.out || "")))),
            el("tr", { class: "bench" }, el("td", {}), el("td", {}, "Buy and hold"), el("td", { class: "muted" }, "benchmark"), el("td", { class: "r num" }, money(A.buy_hold)),
              el("td", { class: "r num " + tone(A.buy_hold - Number(labAmount)) }, pct(100 * (A.buy_hold / Number(labAmount) - 1))), el("td", {}), el("td", {}), el("td", {}, spark(A.buy_hold_curve, 90, 22)), el("td", {})))) : null,
        f.events && f.events.length ? el("ul", { class: "events" }, f.events.map((e) => el("li", {}, el("span", { class: "muted num" }, e.day + " "), e.text))) : null);
    } else fill($("fwd"), el("p", { class: "muted" }, (f && f.note) || "Starting…"));

    // simulated tournament
    const L = labState || { status: "idle" };
    $("lab-run").disabled = L.status === "running";
    $("lab-run").textContent = L.status === "running" ? "Running…" : L.status === "done" ? "Run again on new markets" : "Run the 90-day tournament";
    if (L.status === "running") {
      const p = L.total ? Math.round(L.done / L.total * 100) : 0;
      fill($("lab-status"), el("div", { class: "muted small" }, `${L.round} · ${L.done} of ${L.total} test runs`),
        el("div", { class: "progress" }, el("div", { style: `width:${p}%` })));
    } else if (L.status === "error") fill($("lab-status"), el("p", { class: "error" }, L.error));
    else if (L.status === "done") fill($("lab-status"), el("p", { class: "muted small" }, `Finished ${L.total} test runs in ${Math.round(L.elapsed)} s.`));
    else fill($("lab-status"), el("p", { class: "muted small" }, "Not run yet. It takes a few minutes and runs in the background."));
    if (L.status !== "done") { fill($("lab-result")); return; }
    const R = L.result.amounts[labAmount]; if (!R) return fill($("lab-result"));
    const c = R.champion, bh = R.benchmarks.buy_hold, cash = R.benchmarks.cash;
    const verdict = !c.beat_cash ? "No method beat simply holding cash on these markets. The honest answer is: don't trade this yet."
      : !c.beat_buy_hold ? "The champion beat holding cash but not buying and holding. Trading added risk without adding return."
      : "The champion beat both benchmarks on markets it had never seen.";
    const scen = Object.keys(c.per_scenario);
    fill($("lab-result"),
      el("div", { class: "champ" },
        el("div", {}, el("div", { class: "muted small" }, `Champion for $${Number(labAmount).toLocaleString()}`), el("div", { class: "champ-name" }, "★ " + methodName(c.method)),
          el("div", { class: "muted small" }, (L.result.methods.find((m) => m.id === c.method) || {}).blurb || "")),
        el("div", { class: "champ-kpis" },
          el("div", { class: "kpi" }, el("div", { class: "s" }, "Typical result after 90 days"), el("div", { class: "v " + tone(c.median_end - Number(labAmount)) }, money(c.median_end))),
          el("div", { class: "kpi" }, el("div", { class: "s" }, "Median return"), el("div", { class: "v " + tone(c.median_ret) }, pct(c.median_ret))),
          el("div", { class: "kpi" }, el("div", { class: "s" }, "Average worst dip"), el("div", { class: "v" }, pct(-c.avg_dd))),
          el("div", { class: "kpi" }, el("div", { class: "s" }, "Buy and hold (median)"), el("div", { class: "v " + tone(bh && bh.median_ret) }, pct(bh && bh.median_ret))))),
      el("p", { class: "verdict" }, verdict),
      el("h3", {}, "Champion in each held-out market"),
      el("table", { class: "grid-table" }, el("thead", {}, el("tr", {}, el("th", {}, "Market"), el("th", { class: "r" }, "Return"), el("th", { class: "r" }, "Ends with"), el("th", { class: "r" }, "Buy & hold"), el("th", {}, "Path"))),
        el("tbody", {}, scen.map((k) => el("tr", {}, el("td", {}, k), el("td", { class: "r num " + tone(c.per_scenario[k]) }, arrow(c.per_scenario[k]) + pct(c.per_scenario[k])),
          el("td", { class: "r num" }, money(c.end[k])), el("td", { class: "r num " + tone(bh && bh.curves[k] && bh.curves[k].slice(-1)[0] - Number(labAmount)) }, bh && bh.curves[k] ? money(bh.curves[k].slice(-1)[0]) : "—"),
          el("td", {}, spark(c.curves[k], 110, 24)))))),
      el("h3", {}, "How the field was narrowed"),
      ...R.rounds.map((rd) => el("details", { class: "round", open: rd.round.startsWith("Final") },
        el("summary", {}, rd.round, el("span", { class: "muted small" }, ` · ${rd.rows.filter((r) => !r.benchmark && r.survived).length} advanced`)),
        el("table", { class: "grid-table" },
          el("thead", {}, el("tr", {}, el("th", {}, "#"), el("th", {}, "Method"), el("th", { class: "r" }, "Score"), el("th", { class: "r" }, "Median return"), el("th", { class: "r" }, "Avg dip"), el("th", { class: "r" }, "Trades"), el("th", {}, "Result"))),
          el("tbody", {}, rd.rows.map((r, i) => el("tr", { class: r.benchmark ? "bench" : r.survived ? "" : "out" },
            el("td", { class: "num muted" }, i + 1), el("td", {}, methodName(r.method)), el("td", { class: "r num" }, num(r.score)),
            el("td", { class: "r num " + tone(r.median_ret) }, pct(r.median_ret)), el("td", { class: "r num" }, pct(-r.avg_dd)), el("td", { class: "r num" }, r.trades),
            el("td", {}, r.benchmark ? "benchmark" : r.survived ? (rd.round.startsWith("Final") ? (i === 0 || r.method === c.method ? "★ champion" : "finalist") : "✓ advanced") : "✕ eliminated"))))))));
  }

  // ---------------------------------------------------------------------------
  // Consumer Pulse + Housing Watch
  // ---------------------------------------------------------------------------
  let intel = null;
  async function pollIntel(force) {
    if (!intel) { renderConsumer(); renderHousing(); }
    try { intel = await api("/api/intel", force ? { method: "POST", body: "{}" } : {}); renderConsumer(); renderHousing(); }
    catch (e) { console.error("intel:", e); }
  }
  function sourceNote(box, extra) {
    if (!intel) return;
    const t = intel.updated ? new Date(intel.updated * 1000).toLocaleString() : "not yet";
    fill(box, `Updated ${t}. `, intel.status === "loading" ? "Refreshing… " : "", extra || "");
  }
  function renderConsumer() {
    if (!intel || !intel.consumer) { fill($("cons-body"), el("p", { class: "muted" }, intel && intel.status === "loading" ? "Gathering free data…" : "Loading…")); return; }
    const c = intel.consumer;
    sourceNote($("cons-note"), c.offline ? "Couldn't reach the free data sources from this computer." : "Sources: Yahoo Finance prices, Wikipedia page views" + (c.official_data ? ", FRED." : ". Add a free FRED_API_KEY for official spending data."));
    const brief = c.ai_brief;
    fill($("cons-body"),
      el("div", { class: "card headline" }, el("h2", {}, "In plain English"), el("ul", {}, c.headline.map((l) => el("li", {}, l)))),
      brief ? el("div", { class: "card" }, el("h2", {}, "Gemini's read on shoppers" + (brief.grounded ? " (with live search)" : "")), el("p", { class: "pre" }, brief.text)) : null,
      el("div", { class: "card" }, el("h2", {}, "Where the money is going"),
        el("p", { class: "muted small" }, "How the companies people buy from have done versus the whole stock market. Positive means investors see spending shifting toward that theme."),
        c.themes.length ? el("table", { class: "grid-table" },
          el("thead", {}, el("tr", {}, el("th", {}, "Spending theme"), el("th", { class: "r" }, "vs market, 1 mo"), el("th", { class: "r" }, "3 mo"), el("th", {}, "Direction"), el("th", {}, "Companies"))),
          el("tbody", {}, c.themes.map((t) => el("tr", {}, el("td", {}, el("b", {}, t.theme)),
            el("td", { class: "r num " + tone(t.rel_1m) }, bar(t.rel_1m, 12), " ", pct(t.rel_1m, 1)), el("td", { class: "r num " + tone(t.rel_3m) }, pct(t.rel_3m, 1)),
            el("td", {}, t.trend === "heating up" ? "▲ Heating up" : t.trend === "cooling" ? "▼ Cooling" : "— Steady"),
            el("td", { class: "muted small" }, t.members.map((m) => m.symbol).join(", ")))))) : el("p", { class: "muted" }, "No price data available.")),
      el("div", { class: "card" }, el("h2", {}, "What people are paying attention to"),
        el("p", { class: "muted small" }, "Daily Wikipedia readers, last 7 days versus the 4 weeks before. Interest often rises before or with a buying craze."),
        c.attention.length ? el("table", { class: "grid-table" },
          el("thead", {}, el("tr", {}, el("th", {}, "Topic"), el("th", { class: "r" }, "Readers / day"), el("th", { class: "r" }, "Change"), el("th", {}, "6 weeks"), el("th", {}, "Stock"))),
          el("tbody", {}, c.attention.map((a) => el("tr", {}, el("td", {}, el("b", {}, a.topic)), el("td", { class: "r num" }, a.daily_readers.toLocaleString()),
            el("td", { class: "r num " + tone(a.surge_pct) }, arrow(a.surge_pct) + pct(a.surge_pct, 0)), el("td", {}, spark(a.spark, 110, 24)), el("td", { class: "muted" }, a.ticker || "private"))))) :
          el("p", { class: "muted" }, "No attention data available.")),
      c.official && c.official.length ? el("div", { class: "card" }, el("h2", {}, "Official spending data (FRED)"),
        el("table", { class: "grid-table" }, el("tbody", {}, c.official.map((o) => el("tr", {}, el("td", {}, o.label), el("td", { class: "r num" }, num(o.value, 1) + (o.unit ? " " + o.unit : "")),
          el("td", { class: "r num muted" }, (o.change > 0 ? "▲ " : o.change < 0 ? "▼ " : "") + num(Math.abs(o.change), 2)), el("td", {}, spark(o.spark, 110, 24)), el("td", { class: "muted small" }, o.date)))))) : null);
  }
  function bar(v, maxAbs) {
    const w = Math.min(1, Math.abs(v || 0) / maxAbs) * 40;
    return el("span", { class: "hbar" }, el("span", { class: v >= 0 ? "pos" : "neg", style: `width:${w}px` }));
  }
  function analystCard(a) {
    if (!a || !a.read) return null;
    const r = a.read, list = (title, items) => items && items.length ? el("div", {}, el("h3", {}, title), el("ul", { class: "ks-list" }, items.map((t) => el("li", {}, t)))) : null;
    const tone = { calm: "good", watch: "warning", warning: "serious", crash_risk: "critical" }[r.risk_level] || "warning";
    const who = a.source === "claude"
      ? `Claude Haiku analyst · ${new Date(a.time * 1000).toLocaleString()} · this read cost $${(a.usage && a.usage.cost_usd || 0).toFixed(4)} (total $${(a.spend_total_usd || 0).toFixed(3)})`
      : "Rules-based analyst (free)";
    return el("div", { class: "card analyst-card" },
      el("div", { class: "label" }, "Your housing analyst · " + who),
      el("h2", {}, r.headline), el("div", { class: "status " + tone }, (r.risk_level || "").replace("_", " ")),
      el("p", {}, r.summary),
      el("div", { class: "analyst-cols" },
        list("Warning signs", r.warning_signs), list("Reassuring signs", r.reassuring_signs),
        list("How to prepare", r.prepare_steps), list("Watch next", r.watch_next)),
      r.bet_against_ideas && r.bet_against_ideas.length ? el("div", {}, el("h3", {}, "If you want to bet against housing"),
        el("ul", { class: "ks-list" }, r.bet_against_ideas.map((b) => el("li", {}, el("b", {}, b.idea), ` · when: ${b.when} · risk: ${b.risk}`)))) : null,
      a.kalshi && a.kalshi.length ? el("div", {}, el("h3", {}, "Housing bets open on Kalshi"),
        el("ul", { class: "ks-list" }, a.kalshi.slice(0, 6).map((m) => el("li", {}, `${m.title}: market says ${Math.round(100 * m.yes)}% yes`)))) : null,
      a.note ? el("p", { class: "muted small" }, a.note) : null,
      el("p", { class: "muted small" }, "Numbers come from the data; the analyst explains them. Not financial advice, and crashes are hard to time."));
  }

  function renderHousing() {
    if (!intel || !intel.housing) { fill($("house-body"), el("p", { class: "muted" }, "Loading…")); return; }
    const h = intel.housing, rp = h.replay || {};
    sourceNote($("house-note"), h.sample ? "Showing SAMPLE data: the price source couldn't be reached." : "Sources: Yahoo Finance prices" + (h.official_data ? " + FRED official housing data." : ". Add a free FRED_API_KEY to include mortgage rates, starts, permits, supply and delinquencies."));
    const levelIcon = { good: "●", warning: "▲", serious: "▲", critical: "⬣" }[h.tone] || "●";
    fill($("house-body"), analystCard(h.analyst),
      el("div", { class: "house-top" },
        el("div", { class: "card gauge-card" }, el("div", { class: "muted small" }, "Housing stress gauge" + (h.as_of ? " · " + h.as_of : "")),
          el("div", { class: "stress-v" }, h.index == null ? "—" : Math.round(h.index), el("span", { class: "muted small" }, " / 100")),
          el("div", { class: "status " + h.tone }, levelIcon + " " + h.level),
          el("div", { class: "stress-scale" }, (h.levels || []).map((l, i, a) => el("div", { class: "seg " + l.tone, style: `flex:${(a[i + 1] ? a[i + 1].from : 100) - l.from}` }, el("span", {}, l.name)))),
          el("div", { class: "stress-pin", style: `left:${h.index || 0}%` }),
          el("p", { class: "muted small" }, `Past week ${h.week_change >= 0 ? "▲ +" : "▼ "}${num(Math.abs(h.week_change), 1)}. The paper bet against housing opens after 5 days at ${h.enter_at}+ and closes below ${h.exit_at}.`)),
        el("div", { class: "card" }, el("h2", {}, "What's driving it"),
          el("table", { class: "grid-table" }, el("tbody", {}, h.drivers.map((d) => el("tr", {}, el("td", {}, d.label, d.official ? el("span", { class: "muted small" }, " · official") : null),
            el("td", { class: "r num" }, Math.round(d.score)), el("td", { class: "meter-cell" }, el("div", { class: "meter" }, el("div", { class: "fill", style: `width:${d.score}%` }))))))),
          el("p", { class: "muted small" }, "Each signal is scored 0–100 by how extreme today is compared with its own history up to that day."))),
      el("div", { class: "card" }, el("h2", {}, "Stress gauge history"), el("div", { class: "chart", id: "house-hist" }),
        el("p", { class: "muted small" }, "Weekly. Calm below 45, Watch 45–60, Warning 60–75, Crash risk above 75.")),
      el("div", { class: "card" }, el("h2", {}, "Practice: betting against housing (paper only)"),
        el("p", { class: "muted small" }, "Replays the rules over every day of history available, $1,000 each way. Decisions use the close and act the next day, so it never sees the future."),
        el("div", { class: "kpi-grid" }, ["short_builders", "inverse_etf"].filter((k) => rp[k]).map((k) => el("div", { class: "kpi" },
          el("div", { class: "s" }, rp[k].label), el("div", { class: "v " + tone(rp[k].return_pct) }, pct(rp[k].return_pct, 1)),
          el("div", { class: "s" }, `${rp[k].n_trades} bets · ${rp[k].win_rate == null ? "—" : rp[k].win_rate + "% won"}` + (rp[k].open ? ` · OPEN since ${rp[k].open.since} (${pct(rp[k].open.return_pct)})` : " · no bet open now"))))),
        (() => {
          const legs = ["short_builders", "inverse_etf"].filter((k) => rp[k]);
          if (!legs.length) return null;
          const lost = legs.every((k) => rp[k].return_pct < 0);
          return el("p", { class: "verdict" }, lost
            ? "What the practice shows so far: on this history, betting against housing lost money. Crashes are hard to time; sharp rallies inside a falling market keep hitting the stop-loss, and housing stocks rose for most of these years. Treat a high gauge as a reason to cut risk and avoid housing stocks, not as a sure bet."
            : "What the practice shows so far: on this history the rules made money, but most of it came from one or two crashes. A few big wins and many small losses is normal for this kind of bet.");
        })(),
        el("div", { class: "chart", id: "house-replay" }),
        el("div", { class: "legend-row" }, legendKey("--series-1", "Short home builders"), legendKey("--series-2", "Inverse real-estate ETF"), legendKey("--text-secondary", "Buy & hold home builders")),
        rp.short_builders && rp.short_builders.episodes.length ? el("table", { class: "grid-table" },
          el("thead", {}, el("tr", {}, el("th", {}, "Past crash"), ...["short_builders", "inverse_etf"].filter((k) => rp[k]).map((k) => el("th", { class: "r" }, rp[k].label)))),
          el("tbody", {}, rp.short_builders.episodes.map((e, i) => el("tr", {}, el("td", {}, e.name), ...["short_builders", "inverse_etf"].filter((k) => rp[k]).map((k) => {
            const x = rp[k].episodes.find((q) => q.name === e.name); return el("td", { class: "r num " + tone(x && x.return_pct) }, x ? pct(x.return_pct, 1) : "—"); }))))) : null,
        el("details", {}, el("summary", {}, "Recent paper bets"), el("table", { class: "grid-table" },
          el("thead", {}, el("tr", {}, ...["Strategy", "Opened", "Closed", "Return", "Why closed"].map((x, i) => el("th", { class: i === 3 ? "r" : "" }, x)))),
          el("tbody", {}, ["short_builders", "inverse_etf"].filter((k) => rp[k]).flatMap((k) => rp[k].trades.slice().reverse().map((t) => el("tr", {},
            el("td", {}, rp[k].label), el("td", { class: "num" }, t.entry), el("td", { class: "num" }, t.exit), el("td", { class: "r num " + tone(t.return_pct) }, pct(t.return_pct)), el("td", {}, t.reason)))))))),
      el("div", { class: "card" }, el("h2", {}, "How people make money if housing crashes"),
        el("table", { class: "grid-table" }, el("thead", {}, el("tr", {}, el("th", {}, "Way"), el("th", {}, "Account needed"), el("th", {}, "The catch"))),
          el("tbody", {}, h.playbook.map((p) => el("tr", {}, el("td", {}, el("b", {}, p.how)), el("td", {}, p.account), el("td", { class: "muted small" }, p.risk))))),
        el("p", { class: "muted small" }, "Paper practice only. Your $100–$1,000 test accounts are cash accounts: they can use inverse ETFs, not shorting.")),
      el("div", { class: "card" }, el("h2", {}, "Housing market prices"),
        el("table", { class: "grid-table" }, el("thead", {}, el("tr", {}, el("th", {}, "What"), el("th", {}, "Symbol"), el("th", { class: "r" }, "Last"), el("th", { class: "r" }, "1 month"), el("th", { class: "r" }, "1 year"), el("th", {}, "6 months"))),
          el("tbody", {}, Object.entries(h.market).map(([k, m]) => el("tr", {}, el("td", {}, m.name), el("td", { class: "muted" }, k), el("td", { class: "r num" }, num(m.last)),
            el("td", { class: "r num " + tone(m.chg_1m) }, pct(m.chg_1m, 1)), el("td", { class: "r num " + tone(m.chg_1y) }, pct(m.chg_1y, 1)), el("td", {}, spark(m.spark, 110, 24))))))));
    if (h.history && h.history.length) lineChart($("house-hist"), h.history, { fmt: (v) => v.toFixed(0), xfmt: (d) => new Date(d + "T12:00:00").toLocaleDateString("en-US", { month: "short", year: "numeric" }), label: "Stress", baseline: 60, baselineLabel: "Warning (60)" });
    if (rp.short_builders) {
      const series = [["--series-1", rp.short_builders.curve], ["--series-2", rp.inverse_etf && rp.inverse_etf.curve], ["--text-secondary", rp.buy_hold_builders && rp.buy_hold_builders.curve]].filter((x) => x[1]);
      multiLine($("house-replay"), series);
    }
  }
  function legendKey(v, label) { return el("span", { class: "lkey" }, el("i", { style: `background:var(${v})` }), label); }
  function multiLine(box, series) {
    if (window.Chart3D && Chart3D.ok) {
      box.classList.add("chart");
      return Chart3D.line(box, series.map(([v, c]) => ({ pts: c, color: v, name: v === "--series-1" ? "Short builders" : v === "--series-2" ? "SRS" : "Builders (buy & hold)" })),
        { log: true, label: "Paper bet-against-housing equity", xfmt: (d) => new Date(d).getFullYear() });
    }
    // log-scale multi-series chart for long backtests, with a hover readout
    const W = Math.max(320, box.clientWidth || 1000), H = 260, P = { l: 52, r: 10, t: 10, b: 22 };
    const all = series.flatMap(([, c]) => c.map((p) => p[1])).filter((v) => v > 0);
    const lo = Math.log(Math.min(...all)), hi = Math.log(Math.max(...all));
    const t0 = new Date(series[0][1][0][0]).getTime(), t1 = new Date(series[0][1].slice(-1)[0][0]).getTime();
    const x = (d) => P.l + (new Date(d).getTime() - t0) / (t1 - t0 || 1) * (W - P.l - P.r), y = (v) => P.t + (hi - Math.log(v)) / (hi - lo || 1) * (H - P.t - P.b);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", height: H, role: "img", "aria-label": "Paper bet-against-housing equity over time, log scale" });
    let lastY = Infinity;
    for (const v of [100, 250, 500, 1000, 2000, 4000, 8000, 16000, 32000]) if (Math.log(v) >= lo && Math.log(v) <= hi && lastY - y(v) >= 22) {
      lastY = y(v);
      svg.append(s("line", { x1: P.l, x2: W - P.r, y1: y(v), y2: y(v), stroke: "var(--grid)" }));
      const t = s("text", { x: P.l - 6, y: y(v) + 4, "text-anchor": "end", class: "axis" }); t.textContent = "$" + v.toLocaleString(); svg.append(t);
    }
    for (let yr = new Date(t0).getFullYear() + 1; yr <= new Date(t1).getFullYear(); yr += 2) {
      const xx = x(`${yr}-01-01`); const t = s("text", { x: xx, y: H - 6, "text-anchor": "middle", class: "axis" }); t.textContent = yr; svg.append(t);
    }
    for (const [v, c] of series) svg.append(s("path", { d: c.filter((p) => p[1] > 0).map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(""), fill: "none", stroke: `var(${v})`, "stroke-width": 2 }));
    box.replaceChildren(svg);
  }

  addEventListener("chart3d-ready", () => { chart = null; lastBarsKey = ""; loadBars(true); });
  return { renderTerminal, loadBars, setupIndicators, pollLab, startLab, renderLab, pollIntel, spark };
})();
